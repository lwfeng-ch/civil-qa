"""S1/S2 支撑判据的契约守卫。

为什么需要这些断言
------------------
`chain._support()` 只查引用**存在性**（`chain.py:411-419`），因此「引池内无关条文」
与「引正确条文」同结论；空泛元话术又因 `split_claims()` 抽不出论断而直接 `chain:ok`。
本文件钉住新判据的三件事：

1. **开关默认关**，关闭态 `flagged` 恒为 False（行为逐位不变）；
2. **能抓住该抓的**：论断与被引条文对不上 -> flagged；带引用却无任何论断 -> flagged；
3. **不误伤该放的**：论断与被引条文高度重合 -> 不 flagged；取不到正文 -> 不 flagged。

**不测量收益**——真实答案上的误杀率由 `reports/` 下的标定记录给出，测试替代不了统计。
本文件用内置的两条语料正文做确定性断言，**不依赖索引**，因此能在任何环境跑绿。
"""
from __future__ import annotations

from types import SimpleNamespace

from app.verify.support import (
    DEFAULT_MIN_COVER,
    REASON_LOW_COVERAGE,
    REASON_NO_CLAIM,
    SWITCH_ENV,
    THRESHOLD_ENV,
    evaluate_support,
    min_coverage,
    switch_on,
)

# 两条真实条文正文（截取，足够做二元组覆盖率判定）。
ARTICLES = {
    "《民法典》#第586条": SimpleNamespace(
        id="《民法典》#第586条",
        text=(
            "当事人可以约定一方向对方给付定金作为债权的担保。定金合同自实际交付定金时成立。"
            "定金的数额由当事人约定；但是，不得超过主合同标的额的百分之二十，超过部分不产生定金的效力。"
        ),
    ),
    "《民法典》#第11条": SimpleNamespace(
        id="《民法典》#第11条",
        text="其他法律对民事关系有特别规定的，依照其规定。",
    ),
}


def _lookup(article_id: str):
    return ARTICLES.get(article_id)


GOOD = (
    "当事人在合同中可以约定一方向对方给付定金作为债权的担保"
    '<ref id="《民法典》#第586条"/>'
)
BAD = (
    "定金数额不得超过主合同标的额的百分之二十，超过部分不产生定金效力"
    '<ref id="《民法典》#第11条"/>'
)
META_ONLY = '您可依据以下条文判断，请结合具体事实对照条文适用。<ref id="《民法典》#第11条"/>'


# ---------------- 1. 开关与阈值 ----------------


def test_switch_defaults_off(monkeypatch):
    monkeypatch.delenv(SWITCH_ENV, raising=False)
    assert switch_on() is False


def test_switch_truthy(monkeypatch):
    for v in ("1", "true", "YES", "on"):
        monkeypatch.setenv(SWITCH_ENV, v)
        assert switch_on() is True, v


def test_threshold_default_and_override(monkeypatch):
    monkeypatch.delenv(THRESHOLD_ENV, raising=False)
    assert min_coverage() == DEFAULT_MIN_COVER
    monkeypatch.setenv(THRESHOLD_ENV, "0.25")
    assert min_coverage() == 0.25


def test_threshold_rejects_invalid(monkeypatch):
    """越界/非数值必须退回默认：否则 `0` 会让判据静默失效。"""
    for bad in ("0", "-1", "2", "abc", ""):
        monkeypatch.setenv(THRESHOLD_ENV, bad)
        assert min_coverage() == DEFAULT_MIN_COVER, bad


# ---------------- 2. 关闭态不产生任何判定 ----------------


def test_off_means_no_findings(monkeypatch):
    monkeypatch.delenv(SWITCH_ENV, raising=False)
    for ans in (GOOD, BAD, META_ONLY):
        rep = evaluate_support(ans, _lookup)
        assert rep.enabled is False
        assert rep.flagged is False
        assert rep.findings == []


# ---------------- 3. 打开后该抓的抓得住 ----------------


def test_on_flags_mismatched_citation(monkeypatch):
    """论断讲定金上限，却引第 11 条（与其他法律优先适用有关）——必须 flagged。"""
    monkeypatch.setenv(SWITCH_ENV, "1")
    rep = evaluate_support(BAD, _lookup)
    assert rep.flagged is True
    assert rep.findings[0].reason == REASON_LOW_COVERAGE
    assert rep.findings[0].coverage < rep.threshold
    assert "《民法典》#第11条" in rep.findings[0].citations


def test_on_flags_meta_speech_only(monkeypatch):
    """带引用却抽不出任何论断 = 空泛答案——探针 B 的形态。"""
    monkeypatch.setenv(SWITCH_ENV, "1")
    rep = evaluate_support(META_ONLY, _lookup)
    assert rep.empty_claims is True
    assert rep.flagged is True
    assert rep.findings[0].reason == REASON_NO_CLAIM


# ---------------- 4. 打开后不该误伤的放得过 ----------------


def test_on_passes_well_supported_claim(monkeypatch):
    monkeypatch.setenv(SWITCH_ENV, "1")
    rep = evaluate_support(GOOD, _lookup)
    assert rep.findings == []
    assert rep.flagged is False
    assert rep.claims_total >= 1


def test_on_skips_unknown_article(monkeypatch):
    """取不到正文时不判「无支撑」：那是存在性核验的职责，本模块不越界。"""
    monkeypatch.setenv(SWITCH_ENV, "1")
    rep = evaluate_support(
        '定金数额不得超过主合同标的额的百分之二十<ref id="《民法典》#第9999条"/>',
        _lookup,
    )
    assert rep.findings == []
    assert rep.flagged is False


def test_threshold_env_controls_strictness(monkeypatch):
    """阈值可调：把阈值抬到 1.0 时，连高度重合的论断也会被判不足。"""
    monkeypatch.setenv(SWITCH_ENV, "1")
    monkeypatch.setenv(THRESHOLD_ENV, "1.0")
    rep = evaluate_support(GOOD, _lookup)
    assert rep.findings, "阈值 1.0 下不存在覆盖率恰为 1 的论断"
