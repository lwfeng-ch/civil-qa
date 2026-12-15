"""C3（场景词降权）开关的契约守卫。

为什么要守它
----------
`docs/specs/优化方案与优先级-2026-11-24.md` 的 P3「法域跑偏」指出：T02 被
「保险公司」带向保险法、T34 被「录音制品」带向著作权法、T22 好意同乘召回
消保法/个保法。机制在 `app/retrieval/understanding.py` 的 `DOMAIN_KEYWORDS` /
`CHAPTER_HINTS` 里混着场景词，而 `hybrid._prior()` 只做「命中就加分」。

本文件只守**契约**：
  1. 开关默认关，关闭时 `analyze()` 输出与改动前逐位一致；
  2. 开关打开后，场景词不再抬升编/章先验；
  3. 词法召回不受影响（本模块不碰 BM25，断言只为钉住"只改先验"这一边界）。

**不测量收益**——R@10/MRR 是否改善必须由 `scripts/ablation_retrieval.py`
在健康态跑出前后数字证明，测试替代不了跑批。
"""
from __future__ import annotations

from app.retrieval.understanding import (
    SCENE_DOWNWEIGHT_ENV,
    SCENE_WORDS,
    analyze,
    scene_downweight_on,
)


def test_switch_defaults_off(monkeypatch):
    monkeypatch.delenv(SCENE_DOWNWEIGHT_ENV, raising=False)
    assert scene_downweight_on() is False


def test_switch_truthy_values(monkeypatch):
    for v in ("1", "true", "YES", "on"):
        monkeypatch.setenv(SCENE_DOWNWEIGHT_ENV, v)
        assert scene_downweight_on() is True, v


def test_switch_falsey_values(monkeypatch):
    for v in ("0", "false", "no", "off", ""):
        monkeypatch.setenv(SCENE_DOWNWEIGHT_ENV, v)
        assert scene_downweight_on() is False, v


def test_off_keeps_legacy_behavior(monkeypatch):
    """关闭态必须与改动前逐位一致（这两条是实测基线，不许被无声改动）。"""
    monkeypatch.delenv(SCENE_DOWNWEIGHT_ENV, raising=False)
    it = analyze("保险公司拒赔怎么办")
    assert it.top_domain == "侵权责任编"  # 基线：被「保险」带到侵权责任编
    it2 = analyze("录音制品被侵权")
    assert it2.top_domain == "人格权编"  # 基线：被「录音」带进人格权编
    assert "肖\u2002像\u2002权" in it2.chapters


def test_on_drops_scene_words_from_domain_prior(monkeypatch):
    monkeypatch.setenv(SCENE_DOWNWEIGHT_ENV, "1")
    it = analyze("保险公司拒赔怎么办")
    # 「保险」「保险公司」都是场景词，剔除后题面再无编线索
    assert "侵权责任编" not in [d for d, _ in it.domains]
    assert it.top_domain is None


def test_on_drops_scene_words_from_chapter_prior(monkeypatch):
    monkeypatch.setenv(SCENE_DOWNWEIGHT_ENV, "1")
    it = analyze("录音制品被侵权")
    # 「录音」不再带动肖像权章；「侵权」仍在侵权责任编，属于正确的法域线索
    assert "肖\u2002像\u2002权" not in it.chapters
    assert it.top_domain == "侵权责任编"


def test_scene_words_are_subset_of_known_vocab():
    """词表纪律：SCENE_WORDS 里的词必须真的出现在先验词表中，否则是无效声明。"""
    from app.retrieval.understanding import CHAPTER_HINTS, DOMAIN_KEYWORDS

    vocab = {w for words in DOMAIN_KEYWORDS.values() for w in words}
    vocab |= {w for _, words in CHAPTER_HINTS for w in words}
    stray = sorted(SCENE_WORDS - vocab)
    assert not stray, f"这些词并不参与先验，不该写进 SCENE_WORDS: {stray}"
