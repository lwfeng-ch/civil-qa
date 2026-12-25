"""检索层：查询理解、先验、精排归一与降级可见的契约。

本文件里的用例分两类：
  1. 纯函数/纯数据 —— 不需要索引、不需要网络，任何环境都必须绿；
  2. 依赖真实索引（articles.jsonl / bm25.pkl）—— 无索引时 skip。
网络依赖一律禁止：精排/向量的「请求构造」由 tests/test_nvidia.py 覆盖，
这里只验证融合与排序语义，用假后端注入。
"""
import pytest

from app.config import load_config
from app.retrieval.hybrid import Retriever, chapter_title
from app.retrieval.rerank import apply_fusion, minmax
from app.retrieval.understanding import analyze


@pytest.fixture(scope="module")
def retriever():
    cfg = load_config()
    if not cfg.index_path.exists():
        pytest.skip("索引未构建")
    return Retriever(cfg)


# ---------------- 查询理解 ----------------

def test_domain_routing_contract():
    it = analyze("房东不退押金怎么办？")
    assert it.top_domain == "合同编"
    assert it.confidence > 0


def test_domain_routing_marriage():
    it = analyze("离婚时房子怎么分割？")
    assert it.top_domain == "婚姻家庭编"


def test_domain_routing_tort():
    it = analyze("楼上高空抛物砸伤人要赔吗？")
    assert it.top_domain == "侵权责任编"


def test_domain_multi_label():
    # 跨编问题必须保留多个先验，不能只留一个
    it = analyze("离婚后对方不配合办理房屋过户怎么办")
    names = [d for d, _ in it.domains]
    assert "婚姻家庭编" in names


def test_explicit_article_detected():
    it = analyze("民法典第五百七十七条怎么理解")
    assert 577 in it.explicit_articles


def test_no_domain_for_smalltalk():
    it = analyze("你是谁？")
    assert it.domains == []
    assert it.confidence == 0.0


def test_colloquial_guarantee_hits_chapter():
    """「担保人」是口语里最常见的说法，词表若只收「保证人」就整章漏召。

    实测 T07/T60/T91 三题的 gold 全在保证合同章（686/687/688/692/693），
    而旧词表对「担保人」零命中，导致这题 gold 一条都召不回。
    """
    it = analyze("朋友借钱，我在借条「担保人」后面签了个名，现在债主要我还全款")
    assert "保证合同" in it.chapters
    assert it.top_domain == "合同编"


def test_colloquial_product_liability_hits_domain():
    """「聚能环」「三无产品」「中毒」都不是法条原词，但必须能路由到侵权责任编。"""
    it = analyze("我在网上买了个4.5元的燃气灶聚能环，装上后妻儿一氧化碳中毒身亡")
    assert it.top_domain == "侵权责任编"
    assert "产品责任" in it.chapters


def test_colloquial_surveillance_hits_privacy_chapter():
    it = analyze("对门邻居装的摄像头正对着我家大门，我进出都被拍到")
    assert "隐私权和个人信息保护" in it.chapters


def test_chapter_title_strips_prefix_only():
    assert chapter_title("第十四章\u2002\u2002租赁合同") == "租赁合同"
    assert chapter_title("第十五章\u2002\u2002融资租赁合同") == "融资租赁合同"


def test_chapter_title_full_equality_excludes_financing_lease():
    """「融资租赁合同」包含「租赁合同」，全等比较才能排除它。

    这是本项目踩过两次的坑：先验侧修过（chapter_title），词法侧曾用 contains。
    """
    assert chapter_title("第十五章  融资租赁合同") != chapter_title("第十四章  租赁合同")


# ---------------- 精排归一与融合 ----------------

def test_minmax_normalizes_to_unit_interval():
    assert minmax([1.0, 2.0, 3.0]) == [0.0, 0.5, 1.0]
    assert minmax([-3.0, -2.0, -1.0]) == [0.0, 0.5, 1.0]


def test_minmax_all_equal_is_neutral():
    """全等时返回 0.5：模型没有给出区分，任何强弱解读都是编造。"""
    assert minmax([2.0, 2.0, 2.0]) == [0.5, 0.5, 0.5]
    assert minmax([]) == []


class _Hit:
    """最小 SearchHit 替身：apply_fusion 只用到 article.id / score / features。"""

    def __init__(self, aid, score, rrf):
        self.article = type("A", (), {"id": aid, "text": aid})()
        self.score = score
        self.features = {"rrf": rrf}


@pytest.mark.parametrize("backend", ["cross", "nvidia", "onnx"])
def test_rerank_returns_own_meta_even_after_later_skips(backend):
    from app.retrieval.rerank import CrossEncoderReranker, NvidiaReranker, OnnxReranker

    class Scores:
        def score(self, query, texts):
            if query == "error":
                raise RuntimeError("inference failed")
            return [0.0, 2.0 if query == "ok" else 0.0]

        def predict(self, pairs, show_progress_bar):
            return self.score(pairs[0][0], pairs)

        def rerank(self, query, passages):
            return list(enumerate(self.score(query, passages)))

    def candidates():
        hits = [_Hit("a", 0.02, 0.02), _Hit("b", 0.01, 0.01)]
        for hit in hits:
            hit.source = "bm25"
        return hits

    cfg = load_config()
    cfg.retrieval.rerank_weight = 1.0
    cfg.retrieval.rerank_fusion = "score"
    cfg.retrieval.rerank_min_spread = 0.5
    if backend == "cross":
        ranker = CrossEncoderReranker(cfg=cfg)
        ranker._model = Scores()
    elif backend == "nvidia":
        ranker = NvidiaReranker(Scores(), cfg)
    else:
        ranker = OnnxReranker(Scores(), cfg)

    ordered, ok = ranker.rerank_with_meta("ok", candidates(), 2)
    assert [(h.article.id, h.score) for h in ordered] == [("b", 1.0), ("a", 0.0)]
    unchanged, skipped = ranker.rerank_with_meta("flat", candidates(), 2)
    assert [(h.article.id, h.score) for h in unchanged] == [("a", 0.02), ("b", 0.01)]
    assert ranker.last_meta == skipped and ranker.last_meta is not skipped
    empty, meta = ranker.rerank_with_meta("error", [], 2)
    assert empty == [] and not meta
    with pytest.raises(RuntimeError, match="inference failed"):
        ranker.rerank_with_meta("error", candidates(), 2)
    legacy = ranker.rerank("ok", candidates(), 1)
    assert isinstance(legacy, list) and [h.article.id for h in legacy] == ["b"]
    assert ok["rerank_skipped"] is None and skipped["rerank_skipped"] == "low_spread"


@pytest.mark.parametrize("enabled, reason", [(False, "disabled"), (True, "missing_api_key")])
def test_search_record_distinguishes_disabled_and_missing_credentials(tmp_path, enabled, reason):
    from app.config import Config
    from app.corpus.parser import Article

    cfg = Config()
    cfg.corpus.index_dir = str(tmp_path)
    cfg.retrieval.vector_enabled = cfg.retrieval.rerank_enabled = False
    cfg.retrieval.vector_backend = cfg.retrieval.rerank_backend = "nvidia"
    r = Retriever(cfg, [Article("民法典", "民法典", 1, "一", "租赁合同")])
    cfg.retrieval.vector_enabled = cfg.retrieval.rerank_enabled = enabled
    r.vector, r.reranker = r._init_vector(cfg), r._init_reranker(cfg)
    before = r.health
    hits, record = r.search_with_record("租赁合同")
    assert hits and record["recall_layers"] == ["bm25"]
    assert record["rerank_reason"] == record["vector_reason"] == reason
    assert record["rerank_active"] is record["vector_active"] is record["rerank_attempted"] is False
    assert record["degraded"] is enabled
    assert r.health == before


def test_fusion_orders_by_weighted_signal():
    """两路归一后加权：高权重指派给精排，则精排排序必须决定最终名次。"""
    hits = [_Hit("a", 0.02, 0.02), _Hit("b", 0.01, 0.01)]
    raw = {"a": -2.9, "b": -2.7}          # b 的 logit 更高
    out, meta = apply_fusion(hits, raw, weight=1.0, fusion="score",
                             min_spread=0.0, rrf_k=60)
    assert [h.article.id for h in out] == ["b", "a"]
    assert out[0].features["rerank_raw"] == -2.7
    assert out[0].features["rerank"] == 1.0
    assert out[1].features["rerank"] == 0.0
    assert meta["spread"] == pytest.approx(0.2, abs=1e-6)


def test_fusion_keeps_raw_logit_and_normalized_separately():
    hits = [_Hit("a", 0.0, 0.01), _Hit("b", 0.0, 0.02)]
    out, _ = apply_fusion(hits, {"a": -2.75, "b": -2.70}, weight=0.5, fusion="score",
                          min_spread=0.0, rrf_k=60)
    for h in out:
        assert h.features["rerank_raw"] != h.features["rerank"] or h.features["rerank_raw"] == -2.75


def test_fusion_skips_low_spread():
    """判别力不足必须整批跳过，而不是把噪声放大到满量程。

    实测该模型在「租赁 vs 融资租赁」上 gap=-0.02、全量程仅 0.2：
    对这种情况做 min-max 再给权重，比不精排更糟。
    """
    hits = [_Hit("a", 0.02, 0.02), _Hit("b", 0.015, 0.015), _Hit("c", 0.01, 0.01)]
    raw = {"a": -2.75, "b": -2.80, "c": -2.85}   # spread = 0.1 < 0.5
    out, meta = apply_fusion(hits, raw, weight=0.35, fusion="score",
                             min_spread=0.5, rrf_k=60)
    assert meta["rerank_skipped"] == "low_spread"
    assert [h.article.id for h in out] == ["a", "b", "c"]      # 原 RRF 顺序
    assert all(h.score == h.features["rrf"] for h in out)      # 分数未被改写
    assert all(h.features["rerank_skipped"] == "low_spread" for h in out)


def test_fusion_rank_mode_ignores_logit_magnitude():
    """rank 融合只用名次：把 logit 整体平移一个常数，结果必须完全不变。"""
    hits = [_Hit("a", 0, 0.02), _Hit("b", 0, 0.015), _Hit("c", 0, 0.01)]
    base = {"a": -2.9, "b": -2.7, "c": -2.8}
    shifted = {k: v + 100.0 for k, v in base.items()}
    o1, m1 = apply_fusion(hits, base, weight=0.0, fusion="rank", min_spread=0.0, rrf_k=60)
    hits2 = [_Hit("a", 0, 0.02), _Hit("b", 0, 0.015), _Hit("c", 0, 0.01)]
    o2, m2 = apply_fusion(hits2, shifted, weight=0.0, fusion="rank", min_spread=0.0, rrf_k=60)
    assert [h.article.id for h in o1] == [h.article.id for h in o2]
    assert m1["fusion"] == m2["fusion"] == "rank"


def test_fusion_unscored_candidates_are_not_treated_as_worst():
    """没拿到 logit 的候选不能被归一空间判成最后一名。

    「服务端只回部分结果」和「模型认为它最差」是两件事，
    混为一谈会把一个纯粹的系统问题变成虚假的排序信号。
    """
    hits = [_Hit("a", 0.02, 0.02), _Hit("b", 0.01, 0.01), _Hit("c", 0.005, 0.005)]
    raw = {"a": -2.9, "b": -2.7}        # c 没有分数
    out, meta = apply_fusion(hits, raw, weight=0.35, fusion="score",
                             min_spread=0.0, rrf_k=60)
    assert meta["unscored"] == 1
    c = next(h for h in out if h.article.id == "c")
    assert c.features["rerank"] is None
    # 它仍按 RRF 名次排在最后（c 的 rrf 最低），而不是被精排维度额外压下去
    assert [h.article.id for h in out][-1] == "c"


# ---------------- 先验：只加分，不惩罚 ----------------

def test_prior_is_additive_only(retriever):
    """先验只能是 ≥1 的乘子。任何 <1 的值都意味着一部分正确条文被主动压下去。"""
    it = analyze("房东不退押金怎么办？")
    for art in retriever.articles[:200]:
        p = retriever._prior(art, it, True)
        assert p >= 1.0
        assert p <= retriever.cfg.retrieval.prior_cap + 1e-9


def test_prior_disabled_is_identity(retriever):
    it = analyze("房东不退押金怎么办？")
    art = next(a for a in retriever.articles if a.article_no == 713)
    assert retriever._prior(art, it, False) == 1.0


def test_prior_chapter_beats_domain(retriever):
    """章命中必须严格强于只有编命中：同编内两章共用措辞，编粒度推不开它们。"""
    it = analyze("房东不退押金怎么办？")
    in_chapter = next(a for a in retriever.articles if a.article_no == 713)   # 租赁合同章
    out_chapter = next(a for a in retriever.articles if a.article_no == 577)  # 合同编·违约责任
    assert retriever._prior(in_chapter, it, True) > retriever._prior(out_chapter, it, True)


def test_prior_does_not_penalize_other_domain(retriever):
    """跨编题的正确条文不能被先验压下去。

    历史上 `_prior` 对非命中编做 `1.0-0.15*conf` 惩罚，本意是压噪声编，
    实际把「离婚分房要物权编」这类正确条文的分数打折了。
    """
    it = analyze("离婚时房子怎么分割？")
    wuye = next(a for a in retriever.articles if a.part == "物权编")
    assert retriever._prior(wuye, it, True) >= 1.0


# ---------------- 候选裁剪与显式条号保护 ----------------

class _SpyReranker:
    """记录送进精排的候选数量，用于验证 rerank_candidates 裁剪真的生效。"""

    def __init__(self):
        self.seen = 0
        self.last_meta = {}

    def rerank(self, query, hits, top_k):
        self.seen = len(hits)
        for i, h in enumerate(hits):
            h.features["pre_rerank_score"] = h.score
            h.score = -float(i)          # 保持原顺序，便于断言
        return hits[:top_k]


def test_rerank_candidates_are_truncated(retriever, monkeypatch):
    monkeypatch.setattr(retriever.cfg.retrieval, "rerank_candidates", 8)
    spy = _SpyReranker()
    monkeypatch.setattr(retriever, "reranker", spy)
    monkeypatch.setattr(retriever, "_rerank_down_until", 0.0)
    retriever.search("房东不退押金怎么办？", 10)
    # 裁剪生效：送精排的候选不超过 rerank_candidates（显式条号会额外保位）
    assert spy.seen <= 10


def test_explicit_article_survives_rerank(retriever, monkeypatch):
    """用户点名的条号不能被精排挤出结果。

    article_boost 只影响融合排序；旧实现让 logit 覆盖 score，
    577 这类被点名的条会被同域条文的 logit 挤掉。
    """
    class _Reverse:
        def rerank(self, query, hits, top_k):
            self.last_meta = {}
            for i, h in enumerate(hits):
                h.features["pre_rerank_score"] = h.score
                h.score = float(i)
            return list(reversed(hits))[:top_k]

    monkeypatch.setattr(retriever, "reranker", _Reverse())
    monkeypatch.setattr(retriever, "_rerank_down_until", 0.0)
    it = analyze("民法典第五百七十七条")
    hits = retriever.search("民法典第五百七十七条", 5, intent=it)
    assert hits[0].article.article_no == 577
    assert hits[0].source == "article_no"


# ---------------- 降级可见 ----------------

def test_health_reports_reasons(retriever):
    """降级必须有原因：False 本身不说明任何事。"""
    h = retriever.health
    assert set(h) >= {
        "vector_enabled", "vector_active", "vector_reason",
        "rerank_active", "rerank_reason", "index_meta", "degraded",
    }
    # 离线环境下两路都不可用，原因必须具体到能指导排障，而不是空串
    assert h["vector_reason"] in {"disabled", "missing_api_key", "index_missing", "cooldown",
                                  "init_failed", None} or h["vector_reason"].startswith("init_failed")
    assert isinstance(h["index_meta"], dict)
    assert "exists" in h["index_meta"]


def test_health_marks_degraded_when_a_layer_is_down(retriever, monkeypatch):
    """「开了但当前离线」与「压根没启用」是两件事，reason 必须能分开。

    `disabled` 是配置事实，`cooldown` 是瞬时状态。若把两者混成一个布尔值，
    监控上就分不清「端点抖动」和「没配 key」，这正是降级可见化要解决的问题。
    本用例构造的是前者：先塞一个可用的 stub 向量层，再让它进入冷却窗。
    """
    monkeypatch.setattr(retriever, "vector", object())          # 层存在
    monkeypatch.setattr(retriever, "_degrade_reason", {})        # 且没有 disabled 记录
    monkeypatch.setattr(retriever, "_vector_down_until", float("inf"))
    h = retriever.health
    assert h["vector_active"] is False
    assert h["vector_reason"] == "cooldown"
    assert h["degraded"] is True


def test_health_marks_disabled_distinctly(retriever, monkeypatch):
    """配置未启用时必须是 disabled，不能被 cooldown 覆盖——
    否则「端点故障」会被误读成「本来就没开」，排障方向直接错。

    注意 `disabled` 不算 `degraded`：它是配置选择（离线跑批、压测刻意关掉），
    算进降级会让「degraded=true 就终止跑批」这条准入在离线环境永久误触发。
    """
    monkeypatch.setattr(retriever, "vector", None)
    monkeypatch.setattr(retriever, "_degrade_reason", {"vector": "disabled"})
    h = retriever.health
    assert h["vector_active"] is False
    assert h["vector_reason"] == "disabled"
    assert h["degraded"] is False


def test_vector_reason_is_not_sticky(retriever, monkeypatch):
    """一次瞬时抖动不能永久污染 health——这是本组用例里最贵的一条。

    `degraded` 是跑批准入条件。若「当前不可用原因」记录后永不清除，
    已恢复的层会一直报降级：准入永久阻塞、排障被引向错误方向，
    那个用来防沉默失效的机制自己变成沉默失效。
    """
    class _Boom:
        def search(self, query, top_k=8):
            raise RuntimeError("endpoint down")

    class _Ok:
        def search(self, query, top_k=8):
            return []

    monkeypatch.setattr(retriever, "vector", _Boom())
    monkeypatch.setattr(retriever, "_degrade_reason", {})
    monkeypatch.setattr(retriever, "_degrade_history", {})
    monkeypatch.setattr(retriever, "_vector_down_until", 0.0)
    monkeypatch.setattr(retriever, "_vector_down_until", 0.0)
    retriever.search("押金 租赁", 3)
    h_bad = retriever.health
    assert h_bad["degraded"] is True
    assert "search_failed" in (h_bad["vector_reason"] or "")
    assert h_bad["vector_last_error"] and "search_failed" in h_bad["vector_last_error"]

    # 恢复：冷却窗过后本轮成功，当前原因必须被清除，但历史留痕要还在
    monkeypatch.setattr(retriever, "vector", _Ok())
    monkeypatch.setattr(retriever, "_vector_down_until", 0.0)
    retriever.search("押金 租赁", 3)
    h_ok = retriever.health
    assert h_ok["vector_reason"] is None
    assert h_ok["degraded"] is False
    assert h_ok["vector_last_error"] and "search_failed" in h_ok["vector_last_error"]


def test_prefix_is_stable_across_top_k(retriever, monkeypatch):
    """同一 query + intent，`search(q, 10)` 必须等于 `search(q, 30)[:10]`。

    这是**指标可比性的结构守卫**。历史上这条不成立的原因不止一个，逐个修掉：
      1. 每路召回深度、融合池、精排候选集、精排返回条数都曾随 top_k 变化；
      2. 精排 min-max 在候选集内归一，候选集一变，同一条文的分母就变；
      3. 进入精排的判定条件写成 `len(hits) > top_k`，同一个 query 在 top_k=10 时
         走精排、在 top_k=30 时直接跳过 —— 前缀必然分裂（实测 30/30 题不一致）。
    现在 pool / 候选集 / 返回条数 / 进入条件全部只依赖 `rerank_candidates`，
    top_k 只在最后 `hits[:top_k]` 处生效。这条用例把该性质钉死：
    任何一次「让 top_k 重新影响排序」的改动都会立刻让它变红。
    """
    class _Det:
        """确定性精排：只按 article id 排，排除模型分数的随机性与归一化影响。"""

        last_meta: dict = {}

        def rerank(self, query, hits, top_k):
            for h in hits:
                h.features["rerank"] = 0.5
            return sorted(hits, key=lambda h: h.article.id)

    monkeypatch.setattr(retriever, "reranker", _Det())
    monkeypatch.setattr(retriever, "_rerank_down_until", 0.0)
    q = "定金和订金有什么区别？"
    it = analyze(q)
    a = [h.article.id for h in retriever.search(q, top_k=10, intent=it)]
    b = [h.article.id for h in retriever.search(q, top_k=30, intent=it)][:10]
    assert a == b


def test_prior_survives_into_rerank_stage(retriever):
    """先验必须在精排阶段仍然有效，不能被第二阶段归一化丢掉。

    早期缺陷：融合阶段用了「RRF × 先验」，精排阶段却拿 features["rrf"]（纯 RRF）
    做第二阶段基准，于是先验在精排后被整体丢弃——章先验对最终名次完全不起作用。
    修法是在 hit 上同时保留 `rrf`（原始）与 `fused`（先验加权），精排用后者。
    判据：同一个候选，先验加权后的 fused 必须 ≥ 原始 rrf，且两者都可见。
    """
    q = "房东不退押金怎么办？"
    hits = retriever.search(q, top_k=10, intent=analyze(q))
    for h in hits:
        assert "rrf" in h.features
        assert "fused" in h.features
        # fused = rrf × prior；prior ≥ 1（只加分不惩罚），故 fused ≥ rrf
        assert h.features["fused"] >= h.features["rrf"] - 1e-9


def test_rerank_failure_is_visible_as_reason(retriever, monkeypatch):
    class _Boom:
        last_meta = {}

        def rerank(self, query, hits, top_k):
            raise RuntimeError("endpoint down")

    monkeypatch.setattr(retriever, "reranker", _Boom())
    monkeypatch.setattr(retriever, "_rerank_down_until", 0.0)
    retriever.search("定金 违约金 租赁 押金", 3)
    assert retriever.health["rerank_reason"].startswith("failed:")
    assert retriever.health["rerank_active"] is False


def test_diagnose_shape(retriever):
    d = retriever.diagnose("定金和订金有什么区别？")
    assert d["intent"]["top_domain"] == "合同编"
    assert d["hits"] and {"rank", "id", "score", "source", "part", "chapter"} <= set(d["hits"][0])
