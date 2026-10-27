"""评测执行器：命令行与管理台共用同一份逻辑。

指标口径（论文中需逐条写明）：
  completion_rate      通过验收并给出答案的比例
  citation_precision   |预测引用 ∩ gold| / |预测引用|
  citation_recall      |预测引用 ∩ gold| / |gold|
  refusal_accuracy     无答案题中正确拒答/降级的比例
  blocked_rate         触发 L2/数值锚定拦截的比例（拦截率，不是残余幻觉率）
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from .config import Config

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_QUESTIONS = ROOT / "data" / "eval" / "questions.jsonl"


def load_questions(path: str | Path | None = None) -> list[dict]:
    p = Path(path) if path else DEFAULT_QUESTIONS
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def run_eval(
    cfg: Config,
    mode: str = "normal",
    on_row: Callable[[dict], None] | None = None,
    engine_factory: Callable[..., object] | None = None,
    questions_path: str | Path | None = None,
) -> dict:
    items = load_questions(questions_path)
    if not items:
        return {"error": "评测集为空", "rows": [], "summary": {}}

    rows: list[dict] = []
    for it in items:
        if engine_factory is not None:
            engine = engine_factory(mode)
        else:  # pragma: no cover - 兜底路径
            from .loop.driver import FakeDriver
            from .loop.engine import Engine
            from .retrieval.hybrid import Retriever

            engine = Engine(cfg, retriever=Retriever(cfg), driver=FakeDriver(mode=mode))
        # 评测跑分与真实问答共用 Engine，观测层按 kind=eval 单独归类，
        # 否则调参时「评测把线上指标带偏」会很难发现。
        res = engine.run(
            it["question"],
            trace_kind="eval",
            trace_meta={"eval_id": it.get("id", ""), "category": it.get("category", "")},
        )
        pred = {c.article_id for c in res.citations}
        gold = set(it.get("gold_articles", []))
        tp = len(pred & gold)
        precision = tp / len(pred) if pred else 0.0
        recall = tp / len(gold) if gold else 1.0
        answerable = bool(it.get("answerable", True))
        refusal_ok = None if answerable else res.status in {"give_up", "degraded", "blocked"}
        row = {
            "id": it.get("id", ""),
            "category": it.get("category", ""),
            "question": it["question"],
            "status": res.status,
            "rounds": res.rounds,
            "tokens": res.tokens,
            "elapsed": round(res.elapsed_s, 3),
            "precision": round(precision, 3),
            "recall": round(recall, 3),
            "citations": sorted(pred),
            "gold": sorted(gold),
            "answerable": answerable,
            "refusal_ok": refusal_ok,
            "blocked": any(c.startswith("anchor_blocking") or c == "number_anchor_failed" for c in res.checks),
            "answer": res.answer,
        }
        rows.append(row)
        if on_row:
            on_row(row)

    n = len(rows)
    refusals = [r for r in rows if r["refusal_ok"] is not None]
    summary = {
        "n": n,
        "mode": mode,
        "completion_rate": round(sum(1 for r in rows if r["status"] == "passed") / n, 4),
        "citation_precision": round(sum(r["precision"] for r in rows) / n, 4),
        "citation_recall": round(sum(r["recall"] for r in rows) / n, 4),
        "refusal_accuracy": round(
            sum(1 for r in refusals if r["refusal_ok"]) / len(refusals), 4
        ) if refusals else None,
        "blocked_rate": round(sum(1 for r in rows if r["blocked"]) / n, 4),
        "avg_rounds": round(sum(r["rounds"] for r in rows) / n, 2),
        "avg_tokens": int(sum(r["tokens"] for r in rows) / n),
        "avg_elapsed": round(sum(r["elapsed"] for r in rows) / n, 3),
    }
    return {"rows": rows, "summary": summary}
