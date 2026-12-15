# -*- coding: utf-8 -*-
"""结论一致性 judge 的实测脚本：在真实跑批答案上跑 P0-1，产出可复核的判定表。

用途
----
1. **冒烟**：确认 judge 在本项目成本量级下可跑通（约 4s / 550 token / 题）。
2. **后验核对**：在人工质检已判定的题上，看 judge 是否与人工一致
   （注意：这是**后验挑选**样本，只能证明「有效」，不能当召回率）。
3. **产出论文可引用的判定明细**：每题的 verdict/rule/reason 落盘。

刻意不做的事
------------
- 不做 κ：后验样本不能算 κ（缺陷题被人为放大会虚高）。κ 校准须用**随机分层 30 题**，
  见方案文档 P0-1 的 S1–S7 流程。
- 不改任何生产配置：开关经环境变量注入，跑完即失效。

用法
----
    # 需要真实调用（消耗少量额度）
    PYTHONIOENCODING=utf-8 PYTHONUTF8=1 \
      D:/ProgramData/anaconda3/envs/civil-qa/python.exe scripts/run_conclusion_judge.py \
        --eval reports/eval-v5-default-full-2026-11-24.json \
        --ids T06,T46,T47,T34,T15,T24,T01,T04,T09,T12,T17,T45 \
        --out reports/conclusion-judge-2026-11-24.json

    # 只看 prompt，不调用模型
    ... --dry-run
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 必须在 import app.config 之前打开开关（配置在首次 load 时读环境）
from app import eval_conclusion as ec  # noqa: E402


def _load_env(path: Path) -> None:
    """读 .env（不覆盖已有环境变量）。"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


def _make_chat_fn(model: str, timeout: float = 120.0, retries: int = 4, pause: float = 0.4):
    """构造 judge 调用函数。

    **judge 模型应尽量与被测模型不同族**（JudgeBench：单一 judge 不可信；
    MT-Bench：同族有 self-enhancement bias）。本函数的 model 参数就是为此留的。

    为什么必须在这里做重试：实测全量 100 题跑到末尾连续 16 题 429
    （`Too Many Requests`），被记成 UNPARSED。UNPARSED 会从分母剔除，
    于是**分母悄悄变小、比率悄悄变好看**——这是最难发现的一类失效。
    重试与退避是必要的，且必须与 `app/net.py` 的口径一致（读 retry-after）。
    """
    import httpx

    from app import net

    net.sanitize_proxy_env()
    net.ensure_direct_hosts()

    base = os.environ.get("CIVIL_QA_BASE_URL", "https://integrate.api.nvidia.com/v1").rstrip("/")
    key = os.environ.get("NVIDIA_API_KEY", "")
    if not key:
        raise SystemExit("[x] 缺少 NVIDIA_API_KEY（.env 未加载或为空）")

    def _retry_after(resp) -> float | None:
        try:
            return float(resp.headers.get("retry-after"))
        except (TypeError, ValueError):
            return None

    def chat(prompt: str) -> str:
        body = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": 200,
        }
        last: Exception | None = None
        for attempt in range(retries + 1):
            try:
                # 每次调用前主动让出，避免把端点打到批次级 429（实测 100 题
                # 无间隔时后段成片限流，13/31 失败，单题重试 4 次仍失败）
                if pause > 0:
                    time.sleep(pause)
                with httpx.Client(timeout=timeout) as c:
                    r = c.post(
                        f"{base}/chat/completions",
                        headers={"Authorization": f"Bearer {key}"},
                        json=body,
                    )
                if r.status_code in (429, 500, 502, 503, 504):
                    wait = _retry_after(r) or min(pause * (2 ** (attempt + 1)), 30.0)
                    time.sleep(min(max(wait, 1.0), 30.0))
                    last = RuntimeError(f"HTTP {r.status_code}")
                    continue
                r.raise_for_status()
                return r.json()["choices"][0]["message"]["content"]
            except Exception as exc:  # 网络抖动同样重试
                last = exc
                if attempt >= retries:
                    break
                time.sleep(min(pause * (2 ** (attempt + 1)), 15.0))
        raise last if last else RuntimeError("judge call failed")

    return chat


#: fail_kind → exclusion_tag 归一（spec 5.1 分母排除顺序固定：
#: non_substantive → multi_turn → unavailable）
_EXCLUSION_TAG = {
    "skipped_non_substantive": "skipped_non_substantive",
    "skipped_multi_turn": "skipped_multi_turn",
    "skipped_no_gold": "skipped_no_gold",
}


def _exclusion_tag(fail_kind: str | None) -> str | None:
    """fail_kind → 分母排除标签（row 落盘用，与既有 fail_kind 字段并列）。

    error:* / judge_none → judge_unavailable（不可达留痕，不阻塞主链路）。
    """
    if fail_kind is None:
        return None
    if fail_kind in _EXCLUSION_TAG:
        return _EXCLUSION_TAG[fail_kind]
    return "judge_unavailable"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", default="reports/eval-v5-default-full-2026-11-24.json")
    ap.add_argument("--testset", default="data/eval/case_testset_v1.1.jsonl")
    ap.add_argument("--ids", default="", help="逗号分隔题号；缺省=全部")
    ap.add_argument("--out", default="reports/conclusion-judge-2026-11-24.json")
    ap.add_argument("--model", default=os.environ.get("CIVIL_QA_JUDGE_MODEL", ""),
                    help="主 judge 模型（兼容别名；与 --judge-a 等价）")
    ap.add_argument("--judge-a", default="",
                    help="主 judge 模型（A 臂）。缺省回退 --model/CIVIL_QA_MODEL")
    ap.add_argument("--judge-b", default="",
                    help="异源交叉 judge 模型（B 臂，可选）。给出后双臂并跑并算跨模型一致率")
    ap.add_argument("--out-b", default="",
                    help="B 臂产物路径（可选；缺省 = <out 去后缀>_b.json）")
    ap.add_argument("--swap", action="store_true",
                    help="双位互换判定（CIVIL_QA_JUDGE_SWAP=1 同效）：两序各判一次，综合取保守档")
    ap.add_argument("--generator-model", default=os.environ.get("CIVIL_QA_MODEL", ""),
                    help="生成模型名（算 self-enhancement 风险用）")
    ap.add_argument("--dry-run", action="store_true", help="只打印 prompt，不调用模型")
    ap.add_argument("--pause", type=float, default=0.8, help="每次调用前的间隔秒数（防批次 429）")
    ap.add_argument("--retries", type=int, default=3, help="单题重试次数")
    ap.add_argument("--resume", action="store_true", help="复用 --out 里已有判定，只补跑缺失题")
    ap.add_argument(
        "--multi-mode",
        choices=("skip", "include"),
        default="skip",
        help=(
            "多轮题（category=multi，2 轮）如何处理。默认 skip：**必须默认排除**。"
            "原因：跑批 json 的 row.question 记的是首轮问题，而 row.answer 是末轮答案，"
            "两者错配；且 multi 题的 gold conclusion 是两轮合并标注。用首轮问题判末轮答案"
            "会系统性制造假 contradict（实测 T59/T60 均因此误判）。"
        ),
    )
    args = ap.parse_args()

    _load_env(ROOT / ".env")

    eval_path = ROOT / args.eval
    testset_path = ROOT / args.testset
    if not eval_path.exists():
        print(f"[x] 评估结果不存在：{eval_path}")
        return 2
    if not testset_path.exists():
        print(f"[x] 题集不存在：{testset_path}")
        return 2

    ev = json.loads(eval_path.read_text(encoding="utf-8"))
    rows = {r.get("id"): r for r in ev.get("rows", [])}
    gold = {t["id"]: t for t in
            (json.loads(l) for l in testset_path.read_text(encoding="utf-8").splitlines() if l.strip())}

    # 默认只判「本次评估文件里实际跑过的题」，而不是整个题集。
    # 为什么：A/B 对照跑的是 30 题分层样本，若默认遍历 100 题题集，
    # 会有 70 题在 `rows` 里查不到而被逐个跳过（实测日志刷出几十行 `[!] ... 跳过`），
    # 既拖慢又让人误以为「题集缺题」。
    # 显式传 `--ids` 时以传入为准（供补跑单题用）。
    ids = [x.strip() for x in args.ids.split(",") if x.strip()] or list(rows)
    judge_model = args.judge_a or args.model or os.environ.get("CIVIL_QA_MODEL", "nvidia/nemotron-3.5-bolt-e4b")
    swap_enabled = args.swap or os.environ.get("CIVIL_QA_JUDGE_SWAP", "").strip().lower() in ("1", "true", "yes", "on")
    # P-7（2026-12-13）：生成模型必须在**跑批开始前**确定并最终落盘。
    #
    # 历史 22 份 judge 产物的 `meta.generator_model` 全部缺失（0/22），因为原实现
    # 只在 B 臂分支里临时取一次 `generator`，**从不写回 meta**——于是
    # 「judge 是否与生成模型同源」这件直接决定 self-enhancement 风险的事，事后无法核查。
    # 这里提前求值，`meta` 与 `cross_validate` 共用同一个值，杜绝两处口径漂移。
    generator_model = args.generator_model or os.environ.get("CIVIL_QA_MODEL", "")

    if args.dry_run:
        for tid in ids[:3]:
            t, r = gold.get(tid), rows.get(tid)
            if not t or not r:
                continue
            prompt = ec.build_prompt(
                t["question"],
                t.get("conclusion", ""),
                ec.extract_conclusion(r.get("answer", "")),
                ec.extract_basis(r.get("answer", "")),
            )
            print("=" * 70)
            print(f"[{tid}] prompt ({len(prompt)} 字符)")
            print(prompt)
        return 0

    # 断点续跑：复用已落盘的判定，只补跑缺失/失败题（避免重复消耗额度）
    prior: dict[str, dict] = {}
    out_path_early = ROOT / args.out
    if args.resume and out_path_early.exists():
        try:
            old = json.loads(out_path_early.read_text(encoding="utf-8"))
            for r in old.get("rows") or []:
                if r.get("verdict"):          # 只复用成功的判定
                    prior[r["id"]] = r
            print(f"[i] 续跑：复用 {len(prior)} 条已有判定")
        except Exception as exc:
            print(f"[!] 续跑读取失败，将全量重跑：{exc}")

    # 打开开关（本进程内有效）
    os.environ[ec.SWITCH_ENV] = "1"
    if swap_enabled:
        os.environ[ec.SWAP_ENV] = "1"
    chat = _make_chat_fn(judge_model, pause=args.pause, retries=args.retries)


    out_rows = []
    t0 = time.time()
    for tid in ids:
        t, r = gold.get(tid), rows.get(tid)
        if not t or not r:
            print(f"[!] {tid}: 跑批结果或题集缺该题，跳过")
            continue
        if tid in prior:
            out_rows.append(prior[tid])
            print(f"{tid:5s} {prior[tid]['verdict']:11s} (resumed)")
            continue

        # 多轮题排除（口径缺陷，见 --multi-mode 说明）：
        # row.question=首轮问题、row.answer=末轮答案、gold.conclusion=两轮合并，
        # 三者不同源，判出来必然有假 contradict。宁可少判，不可错判。
        if args.multi_mode == "skip" and str(t.get("category")) == "multi":
            out_rows.append({
                "id": tid,
                "status": r.get("status"),
                "verdict": None,
                "rule": None,
                "reason": None,
                "fail_kind": "skipped_multi_turn",
                "exclusion_tag": "skipped_multi_turn",
                "judge_model": judge_model,
                "conclusion_extracted": ec.extract_conclusion(r.get("answer") or "")[:200],
                "gold_conclusion": t.get("conclusion") or "",
                "elapsed_s": 0.0,
                "existing": {"precision": r.get("precision"),
                             "recall": r.get("recall"),
                             "citations": len(r.get("citations") or [])},
            })
            print(f"{tid:5s} skipped_multi_turn")
            continue
        answer = r.get("answer") or ""
        gcon = t.get("conclusion") or ""
        started = time.time()
        fail_kind = None
        v = None
        order_a = order_b = None
        try:
            if swap_enabled:
                # 双位互换：两序各判一次，综合取保守档（order_a/order_b 落盘可审计）
                bidir = ec.judge_bidirectional(
                    t["question"], gcon, answer, chat_fn=chat, status=r.get("status")
                )
                if bidir is not None:
                    v = bidir.final
                    order_a = bidir.order_a.to_dict()
                    order_b = bidir.order_b.to_dict()
            else:
                v = ec.judge_conclusion(
                    t["question"], gcon, answer, chat_fn=chat, status=r.get("status")
                )
            if v is None:
                # 区分「按设计跳过」与「该判却没判出」，后者绝不能静默算作无关
                if not ec.is_substantive_answer(answer, r.get("status")):
                    fail_kind = "skipped_non_substantive"
                elif not gcon.strip():
                    fail_kind = "skipped_no_gold"
                else:
                    fail_kind = "judge_none"
        except Exception as exc:  # 单题失败不中断整轮
            fail_kind = f"error:{type(exc).__name__}"
            print(f"[!] {tid} 调用失败：{type(exc).__name__}: {exc}")
        elapsed = round(time.time() - started, 2)
        item = {
            "id": tid,
            "status": r.get("status"),
            "key_point_rate": r.get("key_point_rate"),
            "verdict": v.verdict if v else None,
            "rule": v.rule if v else None,
            "reason": v.reason if v else None,
            # M1 扩展字段（与既有字段并列，不覆盖 correctness 语义）
            "order_a": order_a,
            "order_b": order_b,
            "judge_model": judge_model,
            "exclusion_tag": _exclusion_tag(fail_kind),
            "fail_kind": fail_kind,
            "conclusion_extracted": ec.extract_conclusion(answer)[:200],
            "gold_conclusion": gcon,
            "elapsed_s": elapsed,
            # 既有指标并列，便于对照「指标高但结论错」的形态
            "existing": {
                "precision": r.get("precision"),
                "recall": r.get("recall"),
                "citations": len(r.get("citations") or []),
            },
        }
        out_rows.append(item)
        mark = item["verdict"] or (fail_kind or "UNPARSED")
        print(f"{tid:5s} {mark:24s} rule={item['rule'] or '-':4s} kp={r.get('key_point_rate')} "
              f"prec={r.get('precision')} cites={item['existing']['citations']} {elapsed}s")

    summary = ec.summarize_verdicts([{"id": r["id"], "conclusion_verdict": r["verdict"]} for r in out_rows])
    # 失败分类统计：**judge 调用失败必须显式暴露**，不能只体现在「未判定数」里——
    # 分母变小会让比率悄悄变好看，这是最难发现的失效（实测曾连续 16 题 429）。
    fail_counts: dict[str, int] = {}
    for r in out_rows:
        if r.get("fail_kind"):
            fail_counts[r["fail_kind"]] = fail_counts.get(r["fail_kind"], 0) + 1
    unexplained = [r["id"] for r in out_rows if r.get("fail_kind") in ("judge_none",)
                   or str(r.get("fail_kind") or "").startswith("error:")]

    # 续跑时 `--ids` 只跑子集，若直接落盘会**丢掉其余题的已有判定**（实测发生过：
    # 补跑 5 题后文件只剩 5 行）。这里把 prior 里不在本次 out_rows 的条目并回来，
    # 保证「续跑 = 增量补齐」而不是「覆盖」。
    if args.resume and prior:
        seen = {r["id"] for r in out_rows}
        merged = list(out_rows) + [r for k, r in prior.items() if k not in seen]
        order_idx = {tid: i for i, tid in enumerate(ids)}
        merged.sort(key=lambda r: order_idx.get(r["id"], 10 ** 6))
        as_dicts = [{"id": r["id"], "conclusion_verdict": r.get("verdict")} for r in merged]
        summary = ec.summarize_verdicts(as_dicts)
        fail_counts = {}
        for r in merged:
            if r.get("fail_kind"):
                fail_counts[r["fail_kind"]] = fail_counts.get(r["fail_kind"], 0) + 1
        unexplained = [r["id"] for r in merged if r.get("fail_kind") in ("judge_none",)
                       or str(r.get("fail_kind") or "").startswith("error:")]
        out_rows = merged

    # ---- B 臂（异源交叉，可选）：同输入跑异源 judge，算跨模型一致率 ----
    # 降级路径（JudgeBench/预注册已含）：B 臂端点不可达 → 报告标注
    # 「交叉验证未完成」+ self-enhancement 声明，不阻塞主链路。
    cross_report_dict = None
    if args.judge_b:
        out_b_path = ROOT / (args.out_b or args.out.rsplit(".", 1)[0] + "_b.json")
        prior_b: dict[str, dict] = {}
        if args.resume and out_b_path.exists():
            try:
                old_b = json.loads(out_b_path.read_text(encoding="utf-8"))
                for r in old_b.get("rows") or []:
                    if r.get("verdict"):
                        prior_b[r["id"]] = r
            except Exception as exc:  # noqa: BLE001
                print(f"[!] B 臂续跑读取失败：{exc}")
        try:
            chat_b = _make_chat_fn(args.judge_b, pause=args.pause, retries=args.retries)
        except SystemExit as exc:  # 缺 API key 等：B 臂降级，主链路继续
            print(f"[!] B 臂不可用（{exc}）：交叉验证未完成，主产物照常落盘")
            chat_b = None

        rows_b = []
        if chat_b is not None:
            os.environ.setdefault(ec.CROSS_ENV, "1")
            for tid in ids:
                t, r = gold.get(tid), rows.get(tid)
                if not t or not r:
                    continue
                if tid in prior_b:
                    rows_b.append(prior_b[tid])
                    continue
                if args.multi_mode == "skip" and str(t.get("category")) == "multi":
                    continue  # B 臂同口径排除 multi
                try:
                    vb = ec.judge_conclusion(
                        t["question"], t.get("conclusion") or "",
                        r.get("answer") or "", chat_fn=chat_b, status=r.get("status")
                    )
                except Exception as exc:  # noqa: BLE001 B 臂失败不阻塞主链路
                    print(f"[!] B 臂 {tid} 调用失败：{type(exc).__name__}")
                    vb = None
                rows_b.append({
                    "id": tid,
                    "verdict": vb.verdict if vb else None,
                    "rule": vb.rule if vb else None,
                    "reason": vb.reason if vb else None,
                    "judge_model": args.judge_b,
                })
            payload_b = {
                "meta": {
                    "judge_model": args.judge_b,
                    "judge_role": "cross_arm_b",
                    "eval_file": str(args.eval),
                    "testset": str(args.testset),
                    "n": len(rows_b),
                    "note": "B 臂（异源交叉）产物：仅 verdict/rule/reason，供 cross_validate 消费。",
                },
                "rows": rows_b,
            }
            out_b_path.parent.mkdir(parents=True, exist_ok=True)
            out_b_path.write_text(json.dumps(payload_b, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[i] B 臂产物已写入 {out_b_path}")

        if rows_b:
            cross = ec.cross_validate(
                out_rows, rows_b,
                judge_model=args.judge_b, generator_model=generator_model,
            )
            cross_report_dict = cross.to_dict()
            print(f"[i] 跨模型一致率：{cross.agreement_rate}（n={cross.n_compared}）"
                  f" 分歧 {cross.disagreement_ids}")
        else:
            cross_report_dict = {
                "cross_agreement_rate": None,
                "cross_n_compared": 0,
                "cross_disagreement_ids": [],
                "cross_self_enhancement_risk": False,
                "cross_note": "B 臂不可达或无判定：交叉验证未完成。",
            }

    payload = {
        "meta": {
            "judge_model": judge_model,
            "judge_a_model": judge_model,
            "judge_b_model": args.judge_b or None,
            "swap": swap_enabled,
            # P-7：三元元数据之一，缺它则本产物按纪律不可用于裁决。
            "generator_model": generator_model or None,
            # 与生成模型同源则 self-enhancement 风险为真——同源与否必须能在产物里直接读出，
            # 不能靠事后比对命令行。
            "judge_same_as_generator": bool(
                generator_model and judge_model and generator_model == judge_model
            ),
            "eval_file": str(args.eval),
            "testset": str(args.testset),
            "n": len(out_rows),
            "elapsed_s": round(time.time() - t0, 1),
            "fail_kind_counts": fail_counts,
            "unexplained_missing_ids": unexplained,
            "multi_mode": args.multi_mode,
            "note": (
                "**后验挑选样本**（若 --ids 指定了缺陷题）：本表用于验证 judge 有效性，"
                "不能当召回率，也不应据此算 κ。κ 校准必须用随机分层 30 题（见方案文档 P0-1 的 S1–S7）。"
                "分母只含实质作答且判定成功的题；`skipped_non_substantive` 是 give_up/degraded，"
                "按设计排除；`skipped_multi_turn` 是多轮题（问题/答案/gold 三者不同源，"
                "见 --multi-mode 说明）；`error:*` 与 `judge_none` 属执行故障，必须单独报告并重跑。"
            ),
        },
        "summary": summary,
        "cross_validation": cross_report_dict,
        "rows": out_rows,
    }
    out_path = ROOT / args.out
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n" + "=" * 60)
    print(f"判定分布：{summary['conclusion_verdict_counts']}")
    print(f"conclusion_consistency_rate（严格）= {summary['conclusion_consistency_rate']}")
    print(f"conclusion_not_wrong_rate（宽松） = {summary['conclusion_not_wrong_rate']}")
    print(f"已判定 {summary['conclusion_n_judged']} / 未判定 {summary['conclusion_n_unjudged']}")
    print(f"未判定分类：{fail_counts}")
    if unexplained:
        print(f"** 执行故障题（须重跑）：{unexplained}")
    print(f"contradict: {summary['conclusion_contradict_ids']}")
    print(f"partial   : {summary['conclusion_partial_ids']}")
    print(f"产物：{out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
