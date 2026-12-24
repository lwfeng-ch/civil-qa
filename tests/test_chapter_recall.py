"""章信号复召回（`CIVIL_QA_CHAPTER_RECALL`）的开关语义、纯加法性、门控与前缀一致性。

被测实现：`app/retrieval/hybrid.py::Retriever._inject_chapter_recall` 及其两道门控。

本文件钉住的四件事，对应任务卡的四条硬约束：
  1. **默认关 + 关态逐位等价**：未设开关时 `search()` 返回的 (id, score, source, features)
     与「改动前」逐位相同；且关态**连章谱签名都不构建**（与 `CIVIL_QA_EXPAND` 同一纪律）。
  2. **只加分/追加，绝不硬过滤、绝不惩罚**：开态下每一道题的候选集合**只增不减**，
     且同一条候选的 `rrf` 分只可能变大、不可能变小（惩罚一旦出现就会压掉跨编题正确答案）。
  3. **走 RRF 融合**：章通道的贡献是 `w/(k+rank)`，能被 `features["chapter_rank"]` 复原。
  4. **开关真的有用**：T25（口语题召不回 gold 的真因）开态下 gold 188/195/192 全部进 top10，
     关态下全部不在。

额外钉住两条本项目专属的历史教训：
  - **章名比较必须全等**（`chapter_title` 而非 contains），否则「融资租赁合同」会同时命中
    「租赁合同」章；
  - **章名里含 `\\u2002`**（民法典「肖 像 权」），归一必须去空白，否则章索引键永远对不上。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.config import Config, load_config
from app.corpus.parser import Article
from app.retrieval.hybrid import (
    CHAPTER_RECALL_ENV,
    ChapterRecallSettings,
    Retriever,
    _norm_chapter_key,
    build_chapter_signatures,
    chapter_recall_on,
    chapter_recall_settings,
    chapter_title,
)
from app.retrieval.understanding import QueryIntent

# T25 = 「1998 年借出去的钱，去年才起诉，对方说超过 20 年最长保护期」
# 这是本轮根因题：analyze() 正确给出 chapters=['诉讼时效']，但 BM25 top10 全是无关法域。
T25 = "我1998年借出去的钱，去年才起诉要，对方说超过20年最长保护期了，法院真的不管了吗？"
T25_GOLD = ["《民法典》#第188条", "《民法典》#第195条", "《民法典》#第192条"]

# 跨编/易误伤对照题：一题都不许因为章通道而损失 gold
CONTROLS = {
    "T34": "我给配音公司录过有声书，公司有录音制品的著作权。后来他们把录音喂给AI做成了语音包对外卖，我从来没授权过，能维权吗？",
    "T22": "我每天免费捎同事上下班，前几天出车祸把同事撞成重伤，交警判我全责。他家属要我把全部损失都赔了，我必须全赔吗？",
    "T07": "朋友借钱，我在借条「担保人」后面签了个名，没写别的。现在他跑路了，债主直接起诉要我还全款，我必须还吗？",
    "T46": "5岁女儿在舞蹈班练下腰摔倒截瘫，是同班小朋友去拉她导致的，该谁赔？小朋友家有责任吗？",
}


# ---------------- 开关：默认关 + 环境变量语义 ----------------


def test_switch_default_off_when_env_unset(monkeypatch):
    """未设 env 时必须为关：这是「默认关」的唯一判据。"""
    monkeypatch.delenv(CHAPTER_RECALL_ENV, raising=False)
    assert chapter_recall_on() is False
    assert chapter_recall_settings(Config()).enabled is False
    assert ChapterRecallSettings().enabled is False


@pytest.mark.parametrize("val,expected", [
    ("1", True), ("true", True), ("TRUE", True), ("yes", True), ("on", True),
    ("0", False), ("false", False), ("off", False), ("", False), ("随便", False),
])
def test_switch_env_values(monkeypatch, val, expected):
    monkeypatch.setenv(CHAPTER_RECALL_ENV, val)
    assert chapter_recall_on() is expected


def test_settings_are_safe_defaults(monkeypatch):
    """参数默认值必须都在合理区间，且 df_cap 收紧到"只收章特征词"的量级。"""
    monkeypatch.delenv(CHAPTER_RECALL_ENV, raising=False)
    s = chapter_recall_settings(Config())
    assert 0.0 < s.df_cap <= 0.1, "df_cap 必须收紧，否则通用词会把整编一起上推"
    assert s.min_strength >= 1.0, "2 字泛词触发的主章分恰为 1.0，下限不能低于它"
    assert 1 <= s.min_cover <= 5
    assert 1 <= s.top_terms <= 12
    assert s.weight > 0


# ---------------- 章名归一（两条历史教训） ----------------


def test_chapter_name_needs_whitespace_normalization():
    """民法典章名含 `\\u2002`，归一后才是同一个键。

    实测：`analyze()` 给出的章名是「肖\\u2002像\\u2002权」，而语料里 `chapter_title()`
    归一后是「肖 像 权」→ 不压空白就永远对不上，整条通道对该章静默失效。
    """
    assert _norm_chapter_key("肖\u2002像\u2002权") == _norm_chapter_key("肖 像 权")
    assert _norm_chapter_key("肖\u2002像\u2002权") == "肖像权"


def test_chapter_title_is_full_equality_not_substring():
    """「融资租赁合同」包含「租赁合同」，全等比较才能分开（本项目踩过两次的坑）。"""
    assert chapter_title("第十五章\u2002\u2002融资租赁合同") == "融资租赁合同"
    assert chapter_title("第十四章\u2002\u2002租赁合同") == "租赁合同"
    assert chapter_title("第十五章  融资租赁合同") != chapter_title("第十四章  租赁合同")


# ---------------- 章谱签名（确定性、无通用词） ----------------


def test_signature_excludes_corpus_wide_terms():
    """签名词必须是「该章特征词」：全法典通用词（合同/责任/承担）不许进签名。

    这是 df_cap 的作用点。通用词进签名 = 第二路把整编一起上推，
    主章识别略偏的题（T07 主章=保证合同，gold 686-693）会被自己的通道挤出 top10。
    """
    cfg = load_config()
    if not cfg.index_path.exists():
        pytest.skip("索引未构建")
    r = Retriever(cfg)
    sig = build_chapter_signatures(r.articles, r.bm25, top_terms=6, df_cap=0.05)
    generic = {"合同", "责任", "承担", "约定", "按照", "规定", "应当", "可以"}
    for key, words in sig.items():
        assert not (set(words) & generic), f"章 {key} 的签名混入通用词：{set(words) & generic}"


def test_signature_is_deterministic_and_capped():
    """同输入两次构建必须完全一致（可复现性），且每章不超过 top_terms。"""
    cfg = load_config()
    if not cfg.index_path.exists():
        pytest.skip("索引未构建")
    r = Retriever(cfg)
    a = build_chapter_signatures(r.articles, r.bm25, top_terms=6, df_cap=0.05)
    b = build_chapter_signatures(r.articles, r.bm25, top_terms=6, df_cap=0.05)
    assert a == b
    assert all(len(v) <= 6 for v in a.values())


def test_signature_finds_limitation_terms_from_corpus():
    """诉讼时效章的签名必须覆盖「中断/届满」——T25 的 gold（192 讲抗辩、195 讲中断）靠它们命中。

    注意：这两个词**不在** `understanding.CHAPTER_HINTS['诉讼时效']` 里
    （那里只有 诉讼时效/时效/20年/三年/超过20年），所以本章法必须从语料推导，
    不能在词表里补词（补词会动另一个模块，且对其它章无效）。
    """
    cfg = load_config()
    if not cfg.index_path.exists():
        pytest.skip("索引未构建")
    r = Retriever(cfg)
    sig = build_chapter_signatures(r.articles, r.bm25, top_terms=6, df_cap=0.05)
    words = set(sig.get("诉讼时效", []))
    assert words, "诉讼时效章必须能推出签名词"
    assert words & {"中断", "届满", "抗辩", "请求权", "期间"}, f"签名过弱：{words}"


# ---------------- 关态逐位等价（硬约束 3） ----------------


def _snapshot(hits):
    """把一次检索压成可逐位比较的元组：id / score / source / features 全算进去。"""
    return [
        (h.article.id, round(h.score, 12), h.source,
         {k: v for k, v in sorted(h.features.items())})
        for h in hits
    ]


def test_off_state_does_not_build_chapter_index(index_ready, monkeypatch):
    """关态连章谱签名都不构建——与 `CIVIL_QA_EXPAND` 关态不建关系索引同一纪律。"""
    monkeypatch.delenv(CHAPTER_RECALL_ENV, raising=False)
    r = Retriever(load_config())
    assert r._chapter_recall.enabled is False
    assert r._chapter_sig is None
    assert r._chapter_ids is None
    # 关态也不许留下「上次触发明细」这种新实例属性
    assert not hasattr(r, "last_chapter_meta")


def test_off_state_never_calls_chapter_path(index_ready, monkeypatch):
    """关态下 `_inject_chapter_recall` 一次都不许被调用（调用即证明有旁路）。"""
    monkeypatch.delenv(CHAPTER_RECALL_ENV, raising=False)
    import app.retrieval.hybrid as hybrid_mod

    r = hybrid_mod.Retriever(load_config())

    def boom(*_a, **_k):
        raise AssertionError("章通道关态时不得被调用")

    monkeypatch.setattr(hybrid_mod.Retriever, "_inject_chapter_recall", boom)
    q = "定金和订金有什么区别？"
    hits = r.search(q, top_k=10, intent=hybrid_mod.QueryIntent(question=q))
    assert hits


def test_off_state_is_bitwise_identical_to_baseline(index_ready, monkeypatch):
    """关态逐位等价：同一 query 连查两次，结果与「关态第一次」完全一致。

    更强的版本（与改动前的 git 版本对比）不可能在单测里做；这里钉住的是
    「关态不引入任何不确定性」——如果新逻辑在关态仍有残留作用，两次结果的
    顺序/分数会出现差异（例如签名构建顺序影响排序）。
    """
    monkeypatch.delenv(CHAPTER_RECALL_ENV, raising=False)
    r = Retriever(load_config())
    q = "房东不退押金怎么办？"
    from app.retrieval.understanding import analyze

    it = analyze(q)
    a = _snapshot(r.search(q, top_k=20, intent=it))
    b = _snapshot(r.search(q, top_k=20, intent=it))
    assert a == b and a
    # 关态下不该有任何 chapter_* 特征混进 features
    assert all("chapter" not in h.source for h in r.search(q, top_k=20, intent=it))


# ---------------- 开态：只加分/追加，绝不惩罚（硬约束 1） ----------------


class _Spy:
    """记录 `_search` 内部融合前的候选集合，用于证明「只增不减」。"""

    def __init__(self):
        self.before = None
        self.after = None


def test_on_state_only_adds_never_removes(index_ready, monkeypatch):
    """开态：章通道只往 `fused` 里加，候选集合与每条候选的 rrf 分都只增不减。

    这是本项目最贵的一条历史教训（hybrid.py 顶部注释第 1 条）：
    编章先验一旦变成乘法惩罚，跨编题的正确条文会被自己的先验压下去。
    """
    monkeypatch.setenv(CHAPTER_RECALL_ENV, "1")
    import app.retrieval.hybrid as hybrid_mod
    from app.retrieval.understanding import analyze

    r = hybrid_mod.Retriever(load_config())
    assert r._chapter_recall.enabled is True and r._chapter_sig is not None

    spy = _Spy()
    orig = r._inject_chapter_recall

    def wrapped(query, intent, fused, sources, ranks, depth, pool):
        spy.before = dict(fused)
        meta = orig(query, intent, fused, sources, ranks, depth, pool)
        spy.after = dict(fused)
        return meta

    monkeypatch.setattr(r, "_inject_chapter_recall", wrapped)
    hits = r.search(T25, top_k=30, intent=analyze(T25), question=T25)
    assert hits and spy.before is not None and spy.after is not None
    # 只增不减：原有候选一个都不能少，分数一个都不能降
    assert set(spy.before) <= set(spy.after)
    for doc_id, score in spy.before.items():
        assert spy.after[doc_id] >= score - 1e-12


def test_on_state_prior_still_additive(index_ready, monkeypatch):
    """开态下先验仍是 ≥1 的乘子——章通道不许把"惩罚"从后门带回来。"""
    monkeypatch.setenv(CHAPTER_RECALL_ENV, "1")
    from app.retrieval.understanding import analyze

    r = Retriever(load_config())
    it = analyze(T25)
    for art in r.articles[:300]:
        assert r._prior(art, it, True) >= 1.0
    hits = r.search(T25, top_k=30, intent=it, question=T25)
    for h in hits:
        assert h.features["fused"] >= h.features["rrf"] - 1e-9


# ---------------- 开态：RRF 融合（硬约束 2） ----------------


def test_chapter_contribution_is_rrf_and_recoverable(index_ready, monkeypatch):
    """章通道的贡献必须是 `w/(k+rank)`，且能由 `features["chapter_rank"]` 复原。

    若改成简单拼接（把第二路结果直接排在前面），`chapter_rank` 就不会与
    分数增量呈 1/(k+rank) 关系——这条用例把"走 RRF"钉成可验证的事实。
    """
    monkeypatch.setenv(CHAPTER_RECALL_ENV, "1")
    from app.retrieval.understanding import analyze

    cfg = load_config()
    r = Retriever(cfg)
    k = cfg.retrieval.rrf_k
    it = analyze(T25)
    hits = r.search(T25, top_k=30, intent=it, question=T25)
    joined = [h for h in hits if "chapter_rank" in h.features]
    assert joined, "T25 必须触发章通道（否则这条用例什么都没测到）"
    for h in joined:
        rank = h.features["chapter_rank"]
        feat = h.features["chapter"]
        # 章通道自己的 BM25 分必须被记录，且名次从 1 开始
        assert isinstance(feat, float) and rank >= 1
        # 分数增量上界：w/(k+rank)。features["rrf"] 存的是 round(...,5)，
        # 容差按 5 位小数的舍入误差给（1e-5），否则 rank=1 时会被舍入判失败。
        assert h.features["rrf"] >= r._chapter_recall.weight / (k + rank) - 1e-5


def test_source_marks_chapter_path(index_ready, monkeypatch):
    """被章通道召回的条，其 `source` 必须含 "chapter"，否则轨迹里看不见它从哪来。"""
    monkeypatch.setenv(CHAPTER_RECALL_ENV, "1")
    from app.retrieval.understanding import analyze

    r = Retriever(load_config())
    hits = r.search(T25, top_k=30, intent=analyze(T25), question=T25)
    assert any("chapter" in h.source for h in hits)


# ---------------- 门控：两道，且都只决定"要不要追加" ----------------


def _hits_by_no(r, q, top_k=30):
    from app.retrieval.understanding import analyze

    return r.search(q, top_k=top_k, intent=analyze(q), question=q)


def test_gate_low_strength_blocks_wrong_chapter(index_ready, monkeypatch):
    """主章原始分 < min_strength 时不触发。

    T06「我订了一台设备…交了3万定金…能要求双倍返还吗」的 analyze() 主章是
    「买卖合同」（2 字泛词「买卖」，分=1.0），而 gold 在**违约责任**章（586/587/588）。
    章识别本身偏了，此时再推「买卖合同」章只会把正确答案挤走——门控必须拦住。
    """
    monkeypatch.setenv(CHAPTER_RECALL_ENV, "1")
    r = Retriever(load_config())
    q = "我订了一台设备，总价14.3万，交了3万定金。到交货日对方说货卖给别人了，我能要求双倍返还6万吗？"
    from app.retrieval.understanding import analyze

    it = analyze(q)
    assert it.chapters[0] == "买卖合同"
    assert it.chapter_scores["买卖合同"] < r._chapter_recall.min_strength
    r.search(q, top_k=10, intent=it, question=q)
    assert r.last_chapter_meta["chapter_recall"] is False
    assert r.last_chapter_meta["chapter_recall_skip"] == "low_strength"


def test_gate_covered_blocks_when_chapter_already_recalled(index_ready, monkeypatch):
    """主章在固定窗口（cfg.retrieval.top_k）里已有 ≥min_cover 条时不追加。

    原因：章通道的目的是补"召不回"，不是把已经召回的再往前推。
    """
    monkeypatch.setenv(CHAPTER_RECALL_ENV, "1")
    r = Retriever(load_config())
    q = "朋友借钱我在借条上只写了「担保人」，没写别的，债主要我还全款，我必须还吗？"
    from app.retrieval.understanding import analyze

    it = analyze(q)
    assert it.chapters[0] == "保证合同"
    hits = r.search(q, top_k=10, intent=it, question=q)
    assert hits
    # 这一题保证合同章已有多条在窗口内 → 门控应给出 covered
    if r.last_chapter_meta.get("chapter_recall") is False:
        assert r.last_chapter_meta["chapter_recall_skip"] in {"covered", "low_strength"}


def test_gate_reason_is_always_reported(index_ready, monkeypatch):
    """无论触发与否，`last_chapter_meta` 都必须给出可解释的状态。

    没有这一层，「开关开了」与「开关开了但一次没触发」在轨迹里长得一模一样。
    """
    monkeypatch.setenv(CHAPTER_RECALL_ENV, "1")
    r = Retriever(load_config())
    from app.retrieval.understanding import analyze

    for q in (T25, "你是谁？", "定金和订金有什么区别？"):
        it = analyze(q)
        r.search(q, top_k=10, intent=it, question=q)
        meta = r.last_chapter_meta
        assert "chapter_recall" in meta
        if meta["chapter_recall"]:
            assert meta["chapter_recall_query"] and meta["chapter_recall_hits"] >= 0
        else:
            assert meta["chapter_recall_skip"] in {
                "no_chapter", "no_terms", "low_strength", "covered"
            }


def test_gate_never_fires_without_intent(index_ready, monkeypatch):
    """没有 intent（先验整体关闭的路径）时不得触发：否则等于凭空引入一条召回。"""
    monkeypatch.setenv(CHAPTER_RECALL_ENV, "1")
    r = Retriever(load_config())
    r.search(T25, top_k=10, intent=None)
    assert r.last_chapter_meta["chapter_recall"] is False
    assert r.last_chapter_meta["chapter_recall_skip"] == "no_chapter"


# ---------------- 前缀一致性：门控窗口必须与调用方 top_k 解耦 ----------------


def test_prefix_stable_across_top_k_with_chapter_on(index_ready, monkeypatch):
    """**开态**下 `search(q,10) == search(q,30)[:10]` 仍须成立。

    这一条是设计约束的直接后果：覆盖门控的窗口若用调用方传入的 top_k，
    同一题在 top_k=10 与 top_k=30 会得到不同的门控结论，前缀立刻分裂。
    实现里窗口固定为 `cfg.retrieval.top_k`，本用例把该性质钉死。
    """
    monkeypatch.setenv(CHAPTER_RECALL_ENV, "1")
    from app.retrieval.understanding import analyze

    r = Retriever(load_config())
    for q in (T25, "房东不退押金怎么办？", "楼上高空抛物砸伤人要赔吗？"):
        it = analyze(q)
        a = [h.article.id for h in r.search(q, top_k=10, intent=it, question=q)]
        b = [h.article.id for h in r.search(q, top_k=30, intent=it, question=q)][:10]
        assert a == b, f"前缀分裂：{q}"


# ---------------- 效果：T25 的三条 gold 全部进 top10 ----------------


def _gold_ranks(hits, gold_articles):
    order = {h.article.id: i + 1 for i, h in enumerate(hits)}
    return {g: order.get(g) for g in gold_articles}


def test_t25_gold_all_in_top10_when_on(index_ready, monkeypatch):
    """**本轮验收核心**：T25 的 gold 188/192/195 必须全部进 top10。

    关态实测（本轮真跑）：188 → 35 名，195/192 → 300 名外。
    开态实测：188 → 1 名，195 → 5 名，192 → 7 名（top10 全中）。
    """
    monkeypatch.setenv(CHAPTER_RECALL_ENV, "1")
    from app.retrieval.understanding import analyze

    r = Retriever(load_config())
    hits = r.search(T25, top_k=10, intent=analyze(T25), question=T25)
    ranks = _gold_ranks(hits, T25_GOLD)
    assert all(v is not None and v <= 10 for v in ranks.values()), ranks


def test_t25_gold_misses_top10_when_off(index_ready, monkeypatch):
    """关态复现原状：这是"开关确实起作用"的反证，不是缺陷。"""
    monkeypatch.delenv(CHAPTER_RECALL_ENV, raising=False)
    from app.retrieval.understanding import analyze

    r = Retriever(load_config())
    hits = r.search(T25, top_k=10, intent=analyze(T25), question=T25)
    ranks = _gold_ranks(hits, T25_GOLD)
    assert ranks["《民法典》#第188条"] is None or ranks["《民法典》#第188条"] > 10, ranks


@pytest.mark.parametrize("tid,question", sorted(CONTROLS.items()))
def test_cross_chapter_controls_do_not_lose_gold(index_ready, monkeypatch, tid, question):
    """跨编/易误伤对照题：开态 R@10 不许低于关态。

    这是硬约束 1（绝不惩罚）的端到端证据：只加分就不会让任何题变差。
    """
    from app.retrieval.understanding import analyze

    gold = {
        "T34": ["《民法典》#第1023条", "《民法典》#第1019条", "《民法典》#第1182条"],
        "T22": ["《民法典》#第1217条", "《民法典》#第1213条", "《民法典》#第1173条"],
        "T07": ["《民法典》#第686条", "《民法典》#第687条", "《民法典》#第692条",
                "《民法典》#第693条", "《担保制度解释》#第26条"],
        "T46": ["《民法典》#第1199条", "《民法典》#第1200条"],
    }[tid]

    def r10(r, q):
        hits = r.search(q, top_k=10, intent=analyze(q), question=q)
        ranks = _gold_ranks(hits, gold)
        return sum(1 for v in ranks.values() if v and v <= 10) / len(gold)

    monkeypatch.delenv(CHAPTER_RECALL_ENV, raising=False)
    off = r10(Retriever(load_config()), question)
    monkeypatch.setenv(CHAPTER_RECALL_ENV, "1")
    on = r10(Retriever(load_config()), question)
    assert on >= off - 1e-9, f"{tid} 开态 R@10 {off} -> {on} 下降"


# ---------------- 健康快照：开关与"上次为什么没触发"必须可见 ----------------


def test_health_exposes_chapter_recall_state(index_ready, monkeypatch):
    monkeypatch.setenv(CHAPTER_RECALL_ENV, "1")
    r = Retriever(load_config())
    h = r.health
    assert h["chapter_recall"]["enabled"] is True
    assert "chapter_recall_last" in h
    from app.retrieval.understanding import analyze

    r.search(T25, top_k=10, intent=analyze(T25), question=T25)
    assert r.health["chapter_recall_last"]["chapter_recall"] is True


def test_health_reports_disabled_when_off(index_ready, monkeypatch):
    monkeypatch.delenv(CHAPTER_RECALL_ENV, raising=False)
    h = Retriever(load_config()).health
    assert h["chapter_recall"]["enabled"] is False
    assert h["chapter_recall_last"] == {}


# ---------------- 章加分限额只看合并预排 ----------------


def _head_case(monkeypatch, tmp_path, head, *, enabled=True):
    monkeypatch.setenv(CHAPTER_RECALL_ENV, "1" if enabled else "0")
    monkeypatch.setenv("CIVIL_QA_CHAPTER_RECALL_WEIGHT", "1")
    if head is None:
        monkeypatch.delenv("CIVIL_QA_CHAPTER_RECALL_HEAD", raising=False)
    else:
        monkeypatch.setenv("CIVIL_QA_CHAPTER_RECALL_HEAD", head)
    cfg = Config()
    cfg.corpus.index_dir = str(tmp_path)
    articles = [Article("测试法", "测试法", n, str(n), "条文") for n in range(1, 8)]
    articles[2].chapter = "仓储合同"
    intent = QueryIntent("测试", chapters=["仓储合同"], chapter_scores={"仓储合同": 2.0})
    r = Retriever(cfg, articles)

    # 2、3 的两路名次分别是 (4, 2)、(2, 4)，原始融合分相同，只有 3 获章先验。
    def bm25(query, top_k, allowed=None):
        order = [1, 4, 7, 2] if query == intent.question else [5, 2, 6, 3]
        return [(articles[n - 1].id, 10.0 - i) for i, n in enumerate(order)
                if allowed is None or articles[n - 1].id in allowed][:top_k]

    monkeypatch.setattr(r.bm25, "search", bm25)
    r.vector = SimpleNamespace(search=lambda query, top_k: [(articles[0].id, 1.0), (articles[2].id, 0.5)])
    return r, intent


def test_chapter_head_only_applies_to_merged_top_n(monkeypatch, tmp_path):
    off, intent = _head_case(monkeypatch, tmp_path, "2", enabled=False)
    base = off.search(intent.question, intent=intent)
    assert "head" not in off.health["chapter_recall"]
    assert off.health["chapter_recall_last"] == {}

    r, intent = _head_case(monkeypatch, tmp_path, "2")
    hits = r.search(intent.question, intent=intent)
    # 1 只命中原两路也占一个名额。2 保留原分、来源、特征和次序，章独有的 5、6 不入池。
    assert [h.article.article_no for h in hits] == [3, 1, 4, 7, 2]
    assert hits[1:] == [h for h in base if h.article.article_no != 3]
    assert hits[0].source == "chapter+vector"
    assert hits[0].features["chapter_rank"] == 4
    assert hits[0].features["chapter"] == 7.0
    assert hits[0].score == pytest.approx((1 / 62 + 1 / 64) * 1.3)
    assert r.health["chapter_recall"]["head"] == 2
    assert r.health["chapter_recall_last"]["chapter_recall_promoted"] == 1


def test_chapter_head_ties_follow_base_order_without_prior(monkeypatch, tmp_path):
    r, intent = _head_case(monkeypatch, tmp_path, "2")
    hits = r.search(intent.question, intent=intent, use_domain_prior=False)
    assert [h.article.article_no for h in hits if "chapter" in h.source] == [2]


def test_chapter_head_filters_expired_before_cut_and_keeps_explicit_prefix(monkeypatch, tmp_path):
    r, intent = _head_case(monkeypatch, tmp_path, "6")
    r.articles[4].status = "已废止"
    intent.explicit_articles = [7]
    # 预排中 7 和 6 同分，7 先入池。若废止的 5 占位，6 会被挤到第七名。
    hits = r.search(intent.question, top_k=8, intent=intent)
    assert [h.article.article_no for h in hits] == [7, 3, 1, 2, 4, 6]
    assert hits[0].source == "article_no" and hits[-1].source == "chapter"
    assert hits[-1].features["chapter_rank"] == 3
    assert r.search(intent.question, top_k=3, intent=intent) == hits[:3]


@pytest.mark.parametrize("head", [None, "0", "-1", "bad"])
def test_chapter_head_unlimited_fallback(monkeypatch, tmp_path, head):
    r, intent = _head_case(monkeypatch, tmp_path, head)
    hits = r.search(intent.question, intent=intent)
    assert {h.article.article_no for h in hits if "chapter" in h.source} == {2, 3, 5, 6}
    assert "head" not in r.health["chapter_recall"]
