"""二跳关联扩展（app/retrieval/expand.py）的边界、可逆性、前缀一致性与多法不串法测试。

四组用例对应任务卡与 Lead 追加的验收线：
  - 边界（C）：没有关系时必须为空；文本相似单种子自证必须丢弃；总量有硬上限。
  - 可逆（B）：开关关闭时不构建关系索引、不调用 expand_once，结果逐位不变。
  - 前缀一致性（i)+(ii)：关掉开关逐位回到原结果；**打开开关**后
    `search(q,10) == search(q,30)[:10]` 仍成立。
  - 多法同号：`by_no` 二元主键不串法，民法典单键兼容视图仍是民法典那条。
"""
from __future__ import annotations

from app.config import Config
from app.corpus.parser import Article
from app.retrieval.expand import (
    ExpandSettings,
    RelationIndex,
    expand_once,
    settings_from_cfg,
)

MINFA = "民法典"
LABOR = "劳动合同法"


class _Seed:
    """最小种子：expand_once 只要求 .article 与 .score，不依赖 hybrid.SearchHit。"""

    def __init__(self, article: Article, score: float = 0.03) -> None:
        self.article = article
        self.score = score


def _art(
    no: int,
    text: str,
    chapter: str = "第八章  违约责任",
    part: str = "合同编",
    law_abbr: str = MINFA,
) -> Article:
    return Article(
        law=("中华人民共和国民法典" if law_abbr == MINFA else "中华人民共和国劳动合同法"),
        law_abbr=law_abbr,
        article_no=no,
        article_no_cn=str(no),
        text=text,
        part=part,
        chapter=chapter,
    )


def _no_lexical(_text: str, _k: int):
    return []


# ---------------- 开关：cfg 安全回退 + 环境变量 ----------------


def test_settings_default_off_via_cfg_getattr(monkeypatch):
    """RetrievalConfig 里没有 expand_* 字段，取默认值时必须安全回退到「关」。"""
    monkeypatch.delenv("CIVIL_QA_EXPAND", raising=False)
    monkeypatch.delenv("CIVIL_QA_EXPAND_MAX", raising=False)
    s = settings_from_cfg(Config())
    assert s.enabled is False
    assert s.max_extra >= 1 and s.seeds >= 1
    assert s.default_law == "民法典"


def test_settings_env_switch_overrides(monkeypatch):
    """环境变量做真实对照开关（不写 config.yaml、不 monkeypatch 检索器实例）。"""
    cfg = Config()
    monkeypatch.setenv("CIVIL_QA_EXPAND", "1")
    assert settings_from_cfg(cfg).enabled is True
    monkeypatch.setenv("CIVIL_QA_EXPAND", "off")
    assert settings_from_cfg(cfg).enabled is False
    monkeypatch.setenv("CIVIL_QA_EXPAND", "true")
    monkeypatch.setenv("CIVIL_QA_EXPAND_MAX", "2")
    s = settings_from_cfg(cfg)
    assert s.enabled is True and s.max_extra == 2


# ---------------- 关系索引 ----------------


def test_relation_index_xref_is_bidirectional():
    arts = [
        _art(1, "当事人一方不履行合同义务的，依照第3条承担违约责任。"),
        _art(2, "本法自2021年1月1日起施行。", chapter="附则", part="附则"),
        _art(3, "当事人可以约定违约金。"),
    ]
    idx = RelationIndex(arts)
    assert idx.out_refs[(MINFA, 1)] == {(MINFA, 3)}
    assert idx.in_refs[(MINFA, 3)] == {(MINFA, 1)}
    # 第2条正文没有点任何条：不能凭空造出互引
    assert (MINFA, 2) not in idx.out_refs


def test_relation_index_neighbors_only_within_chapter():
    """相邻关系只在同章成立：跨章条号连续不是法律关联。"""
    arts = [
        _art(10, "甲。", chapter="第八章  违约责任"),
        _art(11, "乙。", chapter="第八章  违约责任"),
        _art(12, "丙。", chapter="第九章  买卖合同"),
    ]
    idx = RelationIndex(arts)
    assert idx.neighbors[(MINFA, 10)] == [(MINFA, 11)]
    assert idx.neighbors[(MINFA, 11)] == [(MINFA, 10)]
    assert (MINFA, 12) not in idx.neighbors[(MINFA, 11)]
    assert idx.neighbors.get((MINFA, 12), []) == []


def test_relation_index_never_crosses_laws():
    """多法同号：互引/相邻/回查都必须留在本法内，不许串法（Lead 追加缺陷的守卫）。"""
    arts = [
        _art(1, "依照第2条处理。", chapter="第一章  总则", part="总则编"),
        _art(2, "民法典第二条。", chapter="第一章  总则", part="总则编"),
        _art(1, "依照第2条处理。", chapter="第一章  总则", part="第一章", law_abbr=LABOR),
        _art(2, "单行法第二条。", chapter="第一章  总则", part="第一章", law_abbr=LABOR),
    ]
    idx = RelationIndex(arts)
    assert idx.out_refs[(MINFA, 1)] == {(MINFA, 2)}
    assert idx.out_refs[(LABOR, 1)] == {(LABOR, 2)}
    assert (LABOR, 2) not in idx.neighbors.get((MINFA, 1), [])
    assert idx.resolve(LABOR, 2).law_abbr == LABOR
    assert idx.resolve(MINFA, 2).law_abbr == MINFA
    # 单键视图只保留主法那条
    assert idx.by_no[2].law_abbr == MINFA
    assert idx.stats()["n_laws"] == 2


# ---------------- 扩展生成的边界（验收线 C） ----------------


def test_expand_empty_when_no_relation_at_all():
    """无互引、无相邻、文本二跳无命中 → 必须为空，不能凭「有种子」就塞东西。"""
    seed_art = _art(1, "本法自2021年1月1日起施行。")
    idx = RelationIndex([seed_art])
    s = ExpandSettings(enabled=True)
    assert expand_once([_Seed(seed_art)], idx, _no_lexical, {}, s) == []


def test_expand_disabled_returns_empty_even_with_relations():
    arts = [_art(1, "甲。"), _art(2, "乙。")]
    idx = RelationIndex(arts)
    assert expand_once([_Seed(arts[0])], idx, _no_lexical, {}, ExpandSettings(enabled=False)) == []


def test_lexical_only_candidate_needs_two_seed_consensus():
    """文本相似单种子自证是噪声（任何条文全文都能 BM25 出一批「有点像」的条）。"""
    # 三条必须分处不同章：否则「同章相邻」规则会让 50 额外拿到 adjacent 证据，
    # 这条用例就分不清到底是「文本共识」还是「相邻」在起作用。
    a1 = _art(1, "甲甲甲。", chapter="第一章  一般规定")
    a2 = _art(9, "乙乙乙。", chapter="第二章  另一规定")
    cand = _art(50, "庚庚庚。", chapter="第三章  第三规定")
    idx = RelationIndex([a1, a2, cand])
    s = ExpandSettings(enabled=True, min_lexical_support=2)
    by_id = {cand.id: cand}

    def only_candidate(_text: str, _k: int):
        return [(cand.id, 1.0)]

    one = expand_once([_Seed(a1)], idx, only_candidate, by_id, s)
    assert one == []

    two = expand_once([_Seed(a1), _Seed(a2)], idx, only_candidate, by_id, s)
    assert [e.article.article_no for e in two] == [50]
    assert two[0].reasons == ("lexical",)
    assert two[0].from_seeds == (1, 9)


def test_expand_respects_max_extra_and_exclude():
    """硬上限 + 一跳已进池的条不再重复投喂。"""
    # 用互引用而不是相邻造多候选：相邻每种子只有 ±1 条，到不了 max_extra=2 这个上限，
    # 就测不出「硬上限真的在生效」。
    seeds = [_art(100, "依照第101条、第102条、第103条、第104条处理。", chapter="第一章  甲章")]
    refs = [_art(100 + i, "乙。", chapter="第一章  甲章") for i in (1, 2, 3, 4)]
    idx = RelationIndex(seeds + refs)
    s = ExpandSettings(enabled=True, max_extra=2, per_seed=0, seeds=1)
    out = expand_once([_Seed(seeds[0])], idx, _no_lexical, {}, s)
    assert len(out) == 2
    assert {e.article.article_no for e in out} == {101, 102}

    # exclude 支持 int（视为主法条号）与 (法, 条号) 两种写法
    out2 = expand_once([_Seed(seeds[0])], idx, _no_lexical, {}, s, exclude={101})
    assert {e.article.article_no for e in out2} == {102, 103}
    out3 = expand_once([_Seed(seeds[0])], idx, _no_lexical, {}, s, exclude={(MINFA, 101)})
    assert {e.article.article_no for e in out3} == {102, 103}


def test_xref_wins_over_lexical_weight():
    """互引是强信号，同一候选同时被互引与文本命中时，互引的贡献必须更大。"""
    # 两条必须分处不同章：「同章相邻」规则会让第7条额外拿到 adjacent 证据，
    # 这条用例就分不清互引与相邻各贡献了多少。
    a1 = _art(1, "依照第7条处理。", chapter="第一章  一般规定")
    a2 = _art(7, "庚。", chapter="第二章  另一规定")
    idx = RelationIndex([a1, a2])
    by_id = {a2.id: a2}

    def hits_seven(_text: str, _k: int):
        return [(a2.id, 1.0)]

    s = ExpandSettings(enabled=True, min_lexical_support=1)
    out = expand_once([_Seed(a1)], idx, hits_seven, by_id, s)
    assert [e.article.article_no for e in out] == [7]
    assert set(out[0].reasons) == {"xref_out", "lexical"}
    assert out[0].score >= 0.03 * 0.45 * 1.0


def test_expand_does_not_pick_other_law_same_number():
    """文本二跳命中的是别法同号条时，扩展候选必须带着正确的法，不许按条号回查串法。"""
    a1 = _art(1, "甲甲甲。", chapter="第一章  一般规定")
    labor2 = _art(2, "乙乙乙。", chapter="第一章  总则", part="第一章", law_abbr=LABOR)
    idx = RelationIndex([a1, labor2])
    by_id = {labor2.id: labor2}

    def returns_labor(_text: str, _k: int):
        return [(labor2.id, 1.0)]

    s = ExpandSettings(enabled=True, min_lexical_support=1)
    out = expand_once([_Seed(a1)], idx, returns_labor, by_id, s)
    assert len(out) == 1
    assert out[0].article.law_abbr == LABOR


# ---------------- 多法同号：by_no 二元主键（Lead 追加缺陷的守卫） ----------------


def test_retriever_by_no_never_mixes_laws(monkeypatch):
    """两条不同法但同条号：二元 key 取到的法正确，单键视图仍为主法，exists 不误判。"""
    monkeypatch.delenv("CIVIL_QA_EXPAND", raising=False)
    from app.config import load_config
    from app.retrieval.hybrid import Retriever

    cfg = load_config()
    minfa = _art(577, "当事人一方不履行合同义务的，应当承担违约责任。")
    labor = _art(577, "单行法同号条文。", law_abbr=LABOR, part="第一章", chapter="第一章")
    # 顺序模拟真实语料：民法典在前、单行法在后（旧单键结构正是被后者覆盖）
    r = Retriever(cfg, articles=[minfa, labor])

    assert r.by_law_no[(MINFA, 577)].law_abbr == MINFA
    assert r.by_law_no[(LABOR, 577)].law_abbr == LABOR
    assert r.by_no[577].law_abbr == MINFA          # 单键兼容视图恒为主法，不再被单行法覆盖
    assert r.article_by_no(577).law_abbr == MINFA
    assert r.article_by_no(577, LABOR).law_abbr == LABOR
    assert r.exists(MINFA, 577) is True
    assert r.exists(LABOR, 577) is True
    assert r.exists(MINFA, 578) is False


def test_retriever_single_law_view_is_unchanged(monkeypatch):
    """纯民法典语料下，新增二元键不得改变单键视图内容（可逆性的一部分）。"""
    monkeypatch.delenv("CIVIL_QA_EXPAND", raising=False)
    from app.config import load_config
    from app.retrieval.hybrid import Retriever

    arts = [_art(n, f"第{n}条正文。", chapter="第八章  违约责任") for n in (576, 577, 578)]
    r = Retriever(load_config(), articles=arts)
    assert {k: v.article_no for k, v in r.by_no.items()} == {576: 576, 577: 577, 578: 578}
    assert all(v.law_abbr == MINFA for v in r.by_no.values())
    assert set(r.by_law_no) == {(MINFA, 576), (MINFA, 577), (MINFA, 578)}


# ---------------- 接线：可逆性与前缀一致性（验收线 B + (i)(ii)） ----------------


def test_switch_off_never_builds_relations(index_ready, monkeypatch):
    """开关关闭时：不构建关系索引、不调用 expand_once、两次检索逐位相同。"""
    monkeypatch.delenv("CIVIL_QA_EXPAND", raising=False)
    from app.config import load_config
    import app.retrieval.hybrid as hybrid_mod

    r = hybrid_mod.Retriever(load_config())
    assert r._relations is None

    called = {"n": 0}

    def boom(*_a, **_k):
        called["n"] += 1
        raise AssertionError("扩展开关关闭时不得调用 expand_once")

    monkeypatch.setattr(hybrid_mod, "expand_once", boom)
    q = "定金和订金有什么区别？"
    a = [(h.article.id, round(h.score, 9)) for h in r.search(q, top_k=10, intent=hybrid_mod.QueryIntent(question=q))]
    b = [(h.article.id, round(h.score, 9)) for h in r.search(q, top_k=10, intent=hybrid_mod.QueryIntent(question=q))]
    assert called["n"] == 0
    assert a == b and a


def test_switch_off_prefix_still_stable(index_ready, monkeypatch):
    """验收线 (i)：关掉开关时前缀一致性仍在（可逆性与前缀解耦是两件事，都要证）。"""
    monkeypatch.delenv("CIVIL_QA_EXPAND", raising=False)
    from app.config import load_config
    from app.retrieval.understanding import analyze
    import app.retrieval.hybrid as hybrid_mod

    r = hybrid_mod.Retriever(load_config())
    q = "定金和订金有什么区别？"
    it = analyze(q)
    a = [h.article.id for h in r.search(q, top_k=10, intent=it)]
    b = [h.article.id for h in r.search(q, top_k=30, intent=it)][:10]
    assert a == b


def test_prefix_stable_with_expand_enabled(index_ready, monkeypatch):
    """验收线 (ii)：**扩展开着**时前缀一致性仍须成立：search(q,10) == search(q,30)[:10]。

    不变量：pool = max(rerank_candidates, top_k)，而 rerank_candidates=30 ≥ 两种 top_k 下的取值，
    故 pool 恒为 30 → 种子集、extra、精排候选上限 (pool+extra) 全同 → 前 10 只由 `hits[:top_k]` 决定。
    即 extra 与 top_k 无关（前提：rerank_candidates ≥ max(top_k)，本文件同时钉住这条前提）。
    """
    monkeypatch.setenv("CIVIL_QA_EXPAND", "1")
    from app.config import load_config
    from app.retrieval.understanding import analyze
    import app.retrieval.hybrid as hybrid_mod

    cfg = load_config()
    assert int(cfg.retrieval.rerank_candidates) >= 30, "不变量前提：rerank_candidates ≥ max(top_k)"
    r = hybrid_mod.Retriever(cfg)
    assert r._relations is not None

    class _Det:
        last_meta: dict = {}

        def rerank(self, query, hits, top_k):
            for h in hits:
                h.features["rerank"] = 0.5
            return sorted(hits, key=lambda h: h.article.id)

    monkeypatch.setattr(r, "reranker", _Det())
    monkeypatch.setattr(r, "_rerank_down_until", 0.0)
    q = "定金和订金有什么区别？"
    it = analyze(q)
    a = [h.article.id for h in r.search(q, top_k=10, intent=it)]
    b = [h.article.id for h in r.search(q, top_k=30, intent=it)][:10]
    assert a == b
