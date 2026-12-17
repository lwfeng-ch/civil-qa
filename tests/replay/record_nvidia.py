#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""重新录制 `tests/fixtures/nvidia_responses.json`（**唯一需要出网的脚本**）。

为什么需要录制这一个文件
------------------------
`VectorIndex` / `NvidiaReranker` 的正确性有一半与网络无关（维度校验、后端切换拦截、
未打分候选处理、越界 index 丢弃），但剩下的一半——**真实模型返回什么形状、真实语义
排序对不对**——离线测不了。只测假替身的话，测试全绿也不代表接口能通。

所以这里的做法是：**出网一次，录下真实响应；此后所有测试读这个文件回放**。
好处是 CI 与本地都不出网（本仓验证纪律：不实际出网），
但断言跑的是真实模型的真实输出——包括真实 logit 量纲与真实余弦分。

用法（需要 `.env` 里有可用的 NVIDIA_API_KEY）
--------------------------------------------
    # 只在需要更新录制时跑；日常测试不要跑它
    PYTHONIOENCODING=utf-8 PYTHONUTF8=1 \
      python tests/replay/record_nvidia.py

设计约束
--------
- **不打印任何密钥**。只读 `.env` 注入进程环境，输出里只出现模型名与维度。
- **只录少量样本**（3 问 + 4 条文）。fixture 进版本库，体积要可控
  （当前约 220 KB，主要是 7 条 2048 维向量的 JSON 文本）。
- **录制是幂等的**：同一批 query / passage 重跑会得到等价语义结果
  （embedding 是确定性的；rerank logit 有极小抖动，不影响排序断言）。
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OUT = ROOT / "tests" / "fixtures" / "nvidia_responses.json"

#: 录制用的查询。选三条覆盖三种检索形态：
#:   精确数值（定金 20% 上限）、口语同义（押金 → 出租人 / 租赁物）、跨编相邻关系（漏水）
QUERIES = [
    "定金最多能约定多少？",
    "房东不退押金怎么办？",
    "楼上装修漏水把我家墙泡了",
]

#: 录制用的候选条文。四条分别对应上面三个问题的正解，外加一条无关条文作对照
#: （第 4 条违约责任是通用条款，用来检查模型不会把泛化条文排到具体条文前面）。
PASSAGES = [
    {"text": "定金的数额由当事人约定；但是，不得超过主合同标的额的百分之二十，超过部分不产生定金的效力。"},
    {"text": "出租人应当按照约定将租赁物交付承租人，并在租赁期限内保持租赁物符合约定的用途。"},
    {"text": "不动产的相邻权利人应当按照有利生产、方便生活、团结互助、公平合理的原则，正确处理相邻关系。"},
    {"text": "当事人一方不履行合同义务或者履行合同义务不符合约定的，应当承担继续履行、采取补救措施或者赔偿损失等违约责任。"},
]


def _load_dotenv() -> None:
    """把 `.env` 读进进程环境。与 `app/config.py::_load_dotenv` 同语义：
    只接受 KEY=VALUE，已存在的环境变量优先，不覆盖。"""
    p = ROOT / ".env"
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and value and key not in os.environ:
            os.environ[key] = value


def main() -> int:
    _load_dotenv()
    if not os.getenv("NVIDIA_API_KEY"):
        print("[x] 缺少 NVIDIA_API_KEY（应在 .env 中，不要写进命令行）", file=sys.stderr)
        return 2

    from app.config import load_config
    from app.nvidia import NvidiaClient

    cfg = load_config()
    client = NvidiaClient(cfg.nvidia)
    if not client.available:
        print("[x] 客户端不可用：检查 NVIDIA_API_KEY 是否为空", file=sys.stderr)
        return 2

    record: dict = {
        "_comment": (
            "真实 NVIDIA 接口的一次性录制，用于离线回放。"
            "重新录制：python tests/replay/record_nvidia.py（需 NVIDIA_API_KEY）。"
            "embedding 是确定性的；rerank logit 有极小抖动，不回放具体数值的相等性，只回放排序。"
        ),
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "embed_model": cfg.nvidia.embed_model,
        "rerank_model": cfg.nvidia.rerank_model,
        "embeddings": {},
        "reranks": {},
    }

    print(f"[1/2] 录制 embedding（{cfg.nvidia.embed_model}）")
    for i, text in enumerate([p["text"] for p in PASSAGES] + QUERIES, start=1):
        vec = client.embed([text], input_type=cfg.nvidia.input_type_query)[0]
        record["embeddings"][text] = {
            "dim": len(vec),
            "vector": [round(float(x), 6) for x in vec],
        }
        print(f"  {i}/{len(PASSAGES) + len(QUERIES)} dim={len(vec)}")

    print(f"[2/2] 录制 rerank（{cfg.nvidia.rerank_model}）")
    for query in QUERIES:
        ranked = client.rerank(query, PASSAGES)
        record["reranks"][query] = [[int(idx), round(float(score), 6)] for idx, score in ranked]
        top = [(idx, round(score, 3)) for idx, score in ranked[:3]]
        print(f"  {query[:14]}… -> {top}")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n[ok] {OUT.relative_to(ROOT)} ({OUT.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
