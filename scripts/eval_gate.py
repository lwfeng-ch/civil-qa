"""评测回归门禁：fake 模式跑评测集，与基线比较完成率。

只做结构回归——真实模型指标受额度与网络影响，不能进 CI。

基线生成用 `min(1.0, rate + 2 * TOLERANCE)` 而不是 `rate`：评测集只有 12 条，
单条状态从 passed 变 give_up 就会掉 0.0833，若基线取当前 rate，
容差 0.05 永远碰不到阈值，门禁等于没装。抬高 2 倍容差后，
「掉 2 条以上」才会失败——这正是结构回归想抓的量级。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 门禁必须离线、不写观测库：直接赋值而不是 setdefault，
# 避免外部环境残留 CIVIL_QA_OBS=1 时把评测 trace 写进真实观测库。
os.environ["CIVIL_QA_OFFLINE"] = "1"
os.environ["CIVIL_QA_OBS"] = "0"

from app.config import load_config  # noqa: E402
from app.eval import run_eval  # noqa: E402

BASELINE = ROOT / "data" / "eval" / "baseline.json"
TOLERANCE = 0.05


def main() -> int:
    summary = run_eval(load_config(), mode="normal")["summary"]
    rate = float(summary.get("completion_rate", 0.0))

    if not BASELINE.exists():
        base = min(1.0, rate + 2 * TOLERANCE)
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(
            json.dumps(
                {
                    "completion_rate": base,
                    "n": summary.get("n"),
                    "citation_recall": summary.get("citation_recall"),
                    "refusal_accuracy": summary.get("refusal_accuracy"),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(
            f"已生成基线 completion_rate={base:.4f}（当前 {rate:.4f} + 容差 {2 * TOLERANCE:.2f}），"
            f"请提交 {BASELINE}"
        )
        return 0

    info = json.loads(BASELINE.read_text(encoding="utf-8"))
    base = float(info.get("completion_rate", 0.0))
    # 容差按「允许掉几条」算，不用固定浮点差：评测集只有 12 条时，
    # 基线被 min(1.0, ...) 截断会让 0.05 的名义容差失效。
    n = int(info.get("n") or summary.get("n") or 0)
    allowed_drop = (2 / n) if n else TOLERANCE
    if rate < base - allowed_drop:
        print(
            f"回归失败：completion_rate {rate:.4f} < 基线 {base:.4f} - 允许掉 {allowed_drop:.4f}"
            f"（{n} 题中允许掉 2 条）"
        )
        return 1
    print(f"通过：completion_rate {rate:.4f}（基线 {base:.4f}，允许掉 {allowed_drop:.4f}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
