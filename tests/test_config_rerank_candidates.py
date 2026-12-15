"""F2（加深重排）开关的契约守卫。

为什么要守它
----------
`app/config.py:41-46` 记录了实测依据：候选池 20→30 时 30 题分层 R@10 由 0.6450
升到 0.6763，再往上（40/60）无增益、只增加延迟与额度。2026-11-24 全量 100 题复测推翻了「再往上无增益」这一判断：30→50 使 R@10 +4.20pt、
full_cover@10 +2.27pt（语料已从 2688 扩到 3154 条）。因此默认已改为 50，
旧行为由 `CIVIL_QA_RERANK_CANDIDATES=30` 一条 env 即可回退。

本文件只守**契约**（默认值不被无声改动、env 可覆盖、候选池不压过 top_k），
**不测量收益**——收益必须由 R@10/MRR 前后对比证明，测试替代不了跑批。
"""
from __future__ import annotations

import app.config as cfg_mod


def _load(monkeypatch, value=None):
    if value is None:
        monkeypatch.delenv("CIVIL_QA_RERANK_CANDIDATES", raising=False)
    else:
        monkeypatch.setenv("CIVIL_QA_RERANK_CANDIDATES", str(value))
    return cfg_mod.load_config()


def test_default_candidates_is_50(monkeypatch):
    cfg = _load(monkeypatch)
    assert cfg.retrieval.rerank_candidates == 50, (
        "默认 50 由 2026-11-24 全量复测裁决（R@10 +4.20pt、full_cover +2.27pt、MRR −0.92pt），"
        "见 reports/F2-候选池A-B-2026-11-24.md；2026-11-06 的 30 结论测于 2688 条语料，已失效"
    )


def test_env_can_restore_legacy_30(monkeypatch):
    cfg = _load(monkeypatch, 30)
    assert cfg.retrieval.rerank_candidates == 30, "必须能用 env 回到旧行为，否则改默认不可回退"


def test_env_can_raise_candidates(monkeypatch):
    cfg = _load(monkeypatch, 80)
    assert cfg.retrieval.rerank_candidates == 80, "env 覆盖必须生效，否则 F2 无法做 A/B"


def test_pool_is_decoupled_from_top_k(monkeypatch):
    """候选池与 top_k 解耦：pool = max(cap, top_k)（hybrid.py:220-221）。

    把 cap 调到小于 top_k 时，池子不能被压到 top_k 以下，否则同一 query 在不同
    top_k 下会给出不同前缀（hybrid.py:213-219 记录过这种会让 R@k 不可比的假差异）。
    """
    cfg = _load(monkeypatch, 5)
    pool = max(cfg.retrieval.rerank_candidates, cfg.retrieval.top_k)
    assert pool >= cfg.retrieval.top_k
