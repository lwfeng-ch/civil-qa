"""评测执行器：命令行与管理台共用同一份逻辑。

判定口径集中在 `app/judge.py`，本模块只负责「跑」和「汇总」。
指标含义（论文中需逐条写明）：

  completion_rate      通过验收并给出答案的比例（status == passed）
  overall_ok_rate      验收通过 且 未触碰 must_not 且 无内部话语泄漏的比例
  citation_precision   |预测引用 ∩ gold| / |预测引用|
  citation_recall      |预测引用 ∩ gold| / |gold|
  key_point_rate       要点覆盖率的均值（按要点二分字共现判定）
  must_not_hits        负例命中总条数——**此项为 0 时先怀疑判定没生效**
  refusal_accuracy     应拒答题中正确拒答/降级的比例
  blocked_rate         触发 L2/数值锚定拦截的比例（拦截率，不是残余幻觉率）

支持两种测试集 schema（字段自动识别，无需调用方分支）：
  data/eval/questions.jsonl         12 题，answerable 判拒答
  data/eval/case_testset_v1.jsonl  100 题，answerable + key_points + 自然语言 must_not
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable

from .config import Config
from .judge import JudgeResult, judge, must_not_kind, summarize
from .security.pii import mask
from .verify.verdict import strip_ref_tags

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_QUESTIONS = ROOT / "data" / "eval" / "questions.jsonl"


def load_questions(path: str | Path | None = None) -> list[dict]:
    p = Path(path) if path else DEFAULT_QUESTIONS
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def _build_engine(cfg: Config, mode: str, engine_factory=None):
    """按评测模式构造编排器。

    双模式对照的核心：两种模式共用同一个 Retriever，只换编排结构。
    若各自建 Retriever（或一边开向量一边关），测出来的就是检索差异，不是编排差异。

    `mode` 取值：
      normal / <场景名>   Agent Loop；normal 走真实驱动，其余走脚本化 FakeDriver
      pipeline           固定流水线（单次检索 + 单次生成）
      loop + fake_driver  见 `force_fake`
    """
    from .loop.driver import FakeDriver, build_driver
    from .loop.engine import Engine
    from .loop.pipeline import FixedPipeline
    from .retrieval.hybrid import Retriever

    if engine_factory is not None:
        return engine_factory(mode)

    retriever = Retriever(cfg)
    # 驱动选择的对称性：`pipeline` 不是脚本场景名，不能让它拿到 FakeDriver，
    # 而 loop 拿到真实驱动——那会让对照差异全部来自模型而不是编排。
    # 因此只有「确实是脚本场景名」时才用 FakeDriver。
    fake_scenarios = {"normal_fake", "loop", "fabricate", "dangling", "repealed", "no_answer", "smalltalk", "protocol_error"}
    if mode in fake_scenarios or mode == "fake":
        driver = FakeDriver(mode="normal" if mode == "fake" else mode)
    else:
        driver = build_driver(cfg)
    if mode == "pipeline":
        return FixedPipeline(cfg, retriever=retriever, driver=driver)
    return Engine(cfg, retriever=retriever, driver=driver)


def run_eval(
    cfg: Config,
    mode: str = "normal",
    on_row: Callable[[dict], None] | None = None,
    engine_factory: Callable[..., object] | None = None,
    questions_path: str | Path | None = None,
    trace_dir: str | Path = "logs",
    stop_on_error: bool = False,
    items: list[dict] | None = None,
) -> dict:
    """跑评测。

    `items` 优先于 `questions_path`：调用方已经筛过题（--limit / --ids / 断点续跑）时
    直接传进来，避免「筛完又被内部重新读全量」——这个坑会让 --limit 静默失效。

    `mode` 除 FakeDriver 的异常场景外，还接受 `pipeline`：
    走固定流水线（单次检索 + 单次生成），用于与 Agent Loop 做同一题集对照。
    """
    if items is None:
        items = load_questions(questions_path)
    if not items:
        return {"error": "评测集为空", "rows": [], "summary": {}}

    # 按整个集合定一次 must_not 语义：单条可能是空列表，逐条判断会自相矛盾
    kind = must_not_kind(items)

    results: list[JudgeResult] = []
    rows: list[dict] = []
    for it in items:
        if engine_factory is not None:
            engine = engine_factory(mode)
        else:  # pragma: no cover - 兜底路径
            engine = _build_engine(cfg, mode)
        row, jr = evaluate_item(it, engine, kind, trace_dir, stop_on_error)
        results.append(jr)
        rows.append(row)
        if on_row:
            on_row(row)

    summary = summarize(results)
    add_costs(summary, rows, mode, kind)
    return {"rows": rows, "summary": summary}


EXPERIMENT_OPTIONS = (
    "CIVIL_QA_TURN_EVIDENCE", "CIVIL_QA_BASIS_RETRY", "CIVIL_QA_ANSWER_SHAPE",
    "CIVIL_QA_RANKED_BRIEF", "CIVIL_QA_MONEY_FORMAT", "CIVIL_QA_MONEY_CONFLICT",
    "CIVIL_QA_ISSUE_GUIDE", "CIVIL_QA_ISSUE_CHECK", "CIVIL_QA_ISSUE_PARAGRAPH",
    "CIVIL_QA_ISSUE_MIXED",
)


def experiment_flags() -> dict[str, bool]:
    """Share the exact opt-in settings between the run fingerprint and its records."""
    from .loop.protocol import fair_prompt_enabled

    names = (*EXPERIMENT_OPTIONS, "CIVIL_QA_FOCUSED", "CIVIL_QA_GROUNDED", "CIVIL_QA_EVENT_YEARS")
    flags = {key: os.getenv(key) == "1" for key in names}
    flags["CIVIL_QA_FAIR"] = fair_prompt_enabled()
    return flags


def evaluate_item(it, engine, kind, trace_dir, stop_on_error):
    """共用逐题执行与判定。禁止项口径由完整题集决定。"""
    flags = experiment_flags()
    archive = flags["CIVIL_QA_TURN_EVIDENCE"]
    deliveries = []

    def run_turn(question, **kwargs):
        # 只存实际交付，不用未验收的 decision 草稿填补缺失。历史回填与判分仍使用原文。
        if not archive:
            return engine.run(question, **kwargs)
        turn = dict(question=mask(question)[0], answer=None, status="error", citations=[])
        deliveries.append(turn)
        result = engine.run(question, **kwargs)
        turn.update(answer=mask(result.answer or "")[0], status=result.status,
                    citations=[c.article_id for c in result.citations])
        return result

    try:
        # 多轮题必须真跑多轮。
        #
        # 历史缺陷（2026-11-07 实测）：旧实现用
        #   `it.get("question") or (it.get("turns") or [""])[-1]`
        # 而 100 题集**全部都有 `question` 字段**，所以 `turns` 分支永不执行 ——
        # 20 道 multi 题全只跑了第 1 轮，却拿「两轮合并」的 gold_articles 与 key_points 判分。
        # 后果：multi 类 gold_cover 系统性为 0，而这不是模型答错，是**评测口径与标注错配**。
        # 这是结构性缺陷，重跑网络也不会变，必须改代码。
        #
        # 修法：`turns` 非空时逐轮执行，把上一轮问答追加进 history（真实多轮会话的形态），
        # 最终判定用**最后一轮**的答案与**累计引用**合并体。
        # 判定口径仍走同一套 judge()，不改判据——只把「跑了几轮」与被判的对象对齐。
        turns = [str(t).strip() for t in (it.get("turns") or []) if str(t).strip()]
        if turns:
            history: list[dict] = []
            res = None
            all_cites: list[str] = []
            total_rounds = total_tokens = 0
            total_elapsed = 0.0
            last_status = ""
            last_answer = ""
            last_checks: list[str] = []
            for turn_q in turns:
                res = run_turn(
                    turn_q,
                    history=history,
                    trace_kind="eval",
                    trace_dir=trace_dir,
                    trace_meta={
                        "eval_id": it.get("id", ""),
                        "category": it.get("category", ""),
                        "turn": len(history) // 2 + 1,
                    },
                    trace_source="eval",
                )
                # 多轮投影：只保留最近一轮的问答对，与线上会话库的 history_pairs 语义一致。
                # assistant 回填前剥离 <ref/> 标签（P0-2）：取证见
                # reports/diagnose-multi-turns-2026-11-07.md §四——标签进入后续轮
                # 上下文会诱发非法 JSON（multi 5/5 第 2 轮全 degraded）；
                # 论证正文保留，前端引用列表来自结构化 citations，不受影响。
                history.append({"role": "user", "content": turn_q})
                history.append({"role": "assistant", "content": strip_ref_tags(res.answer or "")})
                all_cites.extend(c.article_id for c in res.citations)
                total_rounds += res.rounds
                total_tokens += res.tokens
                total_elapsed += res.elapsed_s
                last_status, last_answer = res.status, res.answer or ""
                last_checks = list(res.checks or [])
            # 多轮题的引用是**累计**的：第 2 轮会沿用第 1 轮检索到的条文，
            # 只取最后一轮的引用会漏掉前轮依据，与「两轮合并」的标注必然对不上。
            citations = sorted(set(all_cites))
            status, answer = last_status, last_answer
            rounds, tokens, elapsed, checks = (
                total_rounds,
                total_tokens,
                total_elapsed,
                last_checks,
            )
        else:
            # 评测跑分与真实问答共用 Engine，观测层按 kind=eval 单独归类，
            # 否则调参时「评测把线上指标带偏」会很难发现。
            res = run_turn(
                it.get("question") or "",
                trace_kind="eval",
                trace_dir=trace_dir,
                trace_meta={"eval_id": it.get("id", ""), "category": it.get("category", "")},
                trace_source="eval",
            )
            status, answer = res.status, res.answer or ""
            citations = [c.article_id for c in res.citations]
            rounds, tokens, elapsed, checks = res.rounds, res.tokens, res.elapsed_s, res.checks
    except Exception as e:  # noqa: BLE001
        # 单题崩溃不能中断整轮评测：100 题的跑批可能在最后一题才暴露出问题，
        # 若整轮丢弃，前面 99 题的成本就白花了。记成 error 继续。
        if stop_on_error:
            raise
        status, answer, citations = "error", "", []
        rounds, tokens, elapsed, checks = 0, 0, 0.0, [f"runner_error: {type(e).__name__}"]

    # `checks` 只用于派生 `failure_types`（执行失败 vs 法律答案错误的分离依据），
    # 不参与任何既有判据；旧调用方不传该参数时派生为空列表。
    jr = judge(
        it,
        status=status,
        answer=answer,
        citations=citations,
        must_not_kind_override=kind,
        checks=checks,
    )

    row = {
        "id": jr.id,
        "category": jr.category,
        "question": it.get("question") or (it.get("turns") or [""])[-1],
        "status": status,
        "rounds": rounds,
        "tokens": tokens,
        "elapsed": round(elapsed, 3),
        "precision": jr.citation_precision,
        "recall": jr.citation_recall,
        "citations": jr.citations,
        "gold": jr.gold,
        "answerable": not jr.refusal_expected,
        "refusal_ok": jr.refusal_ok,
        "must_not_hit": jr.must_not_hit,
        "key_point_rate": jr.key_point_rate,
        "key_points_missing": jr.key_points_missing,
        "meta_speech": jr.meta_speech,
        "ok": jr.ok,
        # ---- P0-1 派生字段（增量透传，旧键一个不改）----
        "execution_status": jr.execution_status,
        "answer_status": jr.answer_status,
        "correctness": jr.correctness,
        "refusal_correctness": jr.refusal_correctness,
        "citation_correctness": jr.citation_correctness,
        "applicability_correctness": jr.applicability_correctness,
        "question_coverage": jr.question_coverage,
        "failure_types": jr.failure_types,
        "review_required": jr.review_required,
        "partial_answer": jr.partial_answer,
        "substantive_answer": jr.substantive_answer,
        "execution_failure": jr.execution_failure,
        "stripped_count": jr.stripped_count,
        "blocked": any(c.startswith("anchor_blocking") or c == "number_anchor_failed" for c in checks),
        "checks": list(checks),
        "answer": answer,
    }
    if archive:
        row["question"] = mask(row["question"])[0]
        row["answer"] = mask(answer)[0]
        row["turn_details"] = deliveries
        row["all_turns_passed"] = status == "passed" and all(d["status"] == "passed" for d in deliveries)
        row["experiment_flags"] = flags
    return row, jr


def add_costs(summary, rows, mode, kind):
    """对非空结果按原精度补齐运行指标。"""
    summary["mode"] = mode
    summary["must_not_kind"] = kind
    summary["blocked_rate"] = round(sum(1 for r in rows if r["blocked"]) / len(rows), 4)
    summary["avg_rounds"] = round(sum(r["rounds"] for r in rows) / len(rows), 2)
    summary["avg_tokens"] = int(sum(r["tokens"] for r in rows) / len(rows))
    summary["avg_elapsed"] = round(sum(r["elapsed"] for r in rows) / len(rows), 3)
    summary["errors"] = sum(1 for r in rows if r["status"] == "error")
