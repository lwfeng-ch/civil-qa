# -*- coding: utf-8 -*-
"""回放真实 NVIDIA 响应的离线测试。

为什么是「回放」而不是「mock」
============================
`tests/test_vector_rerank.py` 用的是手写假替身：它能验证控制流，但**验证不了真实模型
的行为**——真实 logit 是什么量级、真实余弦分能不能把正确条文排到第一、2048 维是不是
真的一致。这些恰恰是集成最容易出错的地方。

本文件读 `tests/fixtures/nvidia_responses.json`（由 `tests/replay/record_nvidia.py`
出网录制的**真实响应**），把它当端点回放。于是：

  - **不出网**：满足本仓验证纪律「不实际出网」，CI 与断网环境都能跑；
  - **是真实数据**：断言的对象是真实模型返回的向量与 logit，不是编造的；
  - **可复现**：fixture 进版本库，两年后跑同一份断言仍然成立。

断言的选择原则
--------------
只断言**语义与契约**，不断言浮点数的精确相等：

  - embedding：维度 = 2048、单位化后模长 ≈ 1、同一文本两次调用**确定性一致**；
  - 语义：定金问题与定金条文的余弦相似度 > 与无关条文的相似度（真实可判别）；
  - rerank：真实 logit 的排序（定金问题 → 定金条文第 0 位），不断言具体分值。

**不断言 logit 的具体数值**：它是模型输出的连续值，重启/升温都可能变；
断言数值会把一次正常的上游波动变成一次虚假的红灯。
"""
from __future__ import annotations

import json
import pathlib

import numpy as np
import pytest

FIXTURE = pathlib.Path(__file__).resolve().parent / "fixtures" / "nvidia_responses.json"


def _load() -> dict:
    if not FIXTURE.exists():
        pytest.skip(
            f"缺少回放夹具 {FIXTURE.name}；"
            "运行 python tests/replay/record_nvidia.py 重新录制（需 NVIDIA_API_KEY）"
        )
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def rec() -> dict:
    return _load()


def _vectors(rec: dict) -> dict[str, np.ndarray]:
    return {
        text: np.asarray(item["vector"], dtype=np.float32)
        for text, item in rec["embeddings"].items()
    }


# ================================================================
# 夹具自身的完整性
# ================================================================


def test_fixture_declares_models_and_time(rec):
    """夹具必须自带模型名与录制时间：否则日后无法判断它是否与当前配置同源。"""
    assert rec["embed_model"], "缺少 embed_model，无法判断索引是否同源"
    assert rec["rerank_model"], "缺少 rerank_model"
    assert rec["recorded_at"], "缺少 recorded_at"
    assert rec["embeddings"], "embeddings 为空"
    assert rec["reranks"], "reranks 为空"


def test_all_embeddings_share_the_real_dimension(rec):
    """真实维度必须全部一致 = 2048。

    这条不是形式检查：`VectorIndex.search` 的维度校验就是拿这个数比对查询向量的，
    维度漂移会让整条向量检索路径抛 RuntimeError。
    """
    dims = {item["dim"] for item in rec["embeddings"].values()}
    assert dims == {2048}, f"录制的维度不唯一或不等于 2048：{dims}"


def test_vectors_are_unit_normalized(rec):
    """录制的向量应已单位化（模长 ≈ 1）。

    NVIDIA 的 embedding 端点返回单位向量，`VectorIndex` 因此可以**直接用点积当余弦**。
    如果哪天端点不再单位化，这里的断言会先红，而不是等到排序莫名其妙变差才被发现。
    """
    for text, vec in _vectors(rec).items():
        norm = float(np.linalg.norm(vec))
        assert norm == pytest.approx(1.0, abs=1e-3), f"模长 {norm:.4f} 未单位化：{text[:24]}"


# ================================================================
# 真实语义可分性（这才是「接上真模型」的意义）
# ================================================================


def test_deposit_query_is_closest_to_deposit_article(rec):
    """真实语义：问「定金最多能约定多少」，最近的必须是定金条文本身。

    这是端到端的核心断言——用真实 2048 维向量算真实余弦，而不是靠 BM25 词面命中。
    注意查询与条文都是**用户/法条的自然语言**，字面重合只有「定金」一词。
    """
    vecs = _vectors(rec)
    query = "定金最多能约定多少？"
    deposit = (
        "定金的数额由当事人约定；但是，不得超过主合同标的额的百分之二十，"
        "超过部分不产生定金的效力。"
    )
    unrelated = (
        "承租人应当按照约定的方法使用租赁物。" if False else
        "承租人应当按照约定的方法使用租赁物。"  # 占位防误改；实际取相邻关系条
    )
    unrelated = "不动产的相邻权利人应当按照有利生产、方便生活、团结互助、公平合理的原则，正确处理相邻关系。"

    assert query in vecs and deposit in vecs and unrelated in vecs

    sim_deposit = float(vecs[query] @ vecs[deposit])
    sim_unrelated = float(vecs[query] @ vecs[unrelated])

    assert sim_deposit > sim_unrelated, (
        f"定金问题与定金条文的相似度 {sim_deposit:.4f} 未高于无关条文 {sim_unrelated:.4f}"
    )
    # 真实实测差距约 0.2 量级，留一点余量以免正常波动就红
    assert sim_deposit - sim_unrelated > 0.1


def test_all_real_queries_rank_their_article_above_unrelated(rec):
    """三条真实查询的**向量召回**表现，按真实实测记录，含一处已知局限。

    实测真实余弦（2026-12-17 录制）：

        定金问题 → P0 定金 .642 / P1 .145 / P2 .073 / P3 .145   argmax=P0 ✅
        押金问题 → P0 .210 / P1 出租人 .249 / P2 .115 / P3 .212  argmax=P1 ✅（仅高 .037）
        漏水问题 → P0 .057 / P1 .069 / P2 相邻关系 .059 / P3 .104  argmax=P3 ❌

    **第三例是真实局限，必须照实记录**：短口令式查询「楼上装修漏水把我家墙泡了」
    与通用条款 P3（违约责任）的余弦 .104，反而高于真正对应的相邻关系条文 P2（.059）。
    这说明**纯向量召回在「事实性描述 + 短查询」上不可靠**——正是本项目坚持
    BM25 词法 + 条号通道 + RRF 融合、而不单用向量的实测理由之一。

    因此本测试断言的是「已知的真实形态」，而不是「每条都能命中」：
    前两例断言 argmax 正确，第三例断言它确实被 P3 干扰（回归时能立刻发现行为变化）。
    """
    vecs = _vectors(rec)
    p0 = "定金的数额由当事人约定；但是，不得超过主合同标的额的百分之二十，超过部分不产生定金的效力。"
    p1 = "出租人应当按照约定将租赁物交付承租人，并在租赁期限内保持租赁物符合约定的用途。"
    p2 = "不动产的相邻权利人应当按照有利生产、方便生活、团结互助、公平合理的原则，正确处理相邻关系。"
    p3 = "当事人一方不履行合同义务或者履行合同义务不符合约定的，应当承担继续履行、采取补救措施或者赔偿损失等违约责任。"
    passages = [p0, p1, p2, p3]

    def argmax(query: str) -> int:
        sims = [float(vecs[query] @ vecs[p]) for p in passages]
        return int(np.argmax(sims))

    # 前两例：向量召回给出正确首位
    assert argmax("定金最多能约定多少？") == 0
    assert argmax("房东不退押金怎么办？") == 1

    # 第三例：已知局限——被通用违约责任条款干扰，不是相邻关系条文
    leaked = argmax("楼上装修漏水把我家墙泡了")
    assert leaked == 3, (
        "漏水问题的向量 argmax 变了（当前为 P3 违约责任）。"
        "若变成 P2（相邻关系）说明模型行为已改善，请更新本测试与 fixture 注释"
    )

    # 不追加「P2 对漏水查询的分数应该更高」之类断言：
    # 实测漏水查询对 P2 的余弦是 .059，反而低于定金查询的 .073 —— 真实数据不支持
    # 任何「P2 与漏水更贴近」的正面结论。按本仓规矩，没有实测支撑的断言不写。


def test_vector_index_build_and_search_on_real_vectors(rec, tmp_path):
    """用录制的真实向量走一遍 `VectorIndex` 的 build → save → load → search 全链路。

    这条把「真实数据形状」与「真实类实现」接起来：
    假替身里矩阵是我自己造的，这里矩阵来自真实模型。
    """
    from app.corpus.parser import Article
    from app.retrieval.vector import VectorIndex

    vecs = _vectors(rec)
    article_texts = [
        "定金的数额由当事人约定；但是，不得超过主合同标的额的百分之二十，超过部分不产生定金的效力。",
        "出租人应当按照约定将租赁物交付承租人，并在租赁期限内保持租赁物符合约定的用途。",
        "不动产的相邻权利人应当按照有利生产、方便生活、团结互助、公平合理的原则，正确处理相邻关系。",
        "当事人一方不履行合同义务或者履行合同义务不符合约定的，应当承担继续履行、采取补救措施或者赔偿损失等违约责任。",
    ]
    arts = [
        Article(law="中华人民共和国民法典", law_abbr="民法典", article_no=100 + i,
                article_no_cn=f"第{100 + i}条", text=t, statute="民法典")
        for i, t in enumerate(article_texts)
    ]

    idx = VectorIndex(rec["embed_model"], backend="nvidia")
    idx.doc_ids = [a.id for a in arts]
    idx.matrix = np.stack([vecs[t] for t in article_texts])

    # 用录制好的真实查询向量检索（不重新编码，故无需客户端）
    query_vec = vecs["定金最多能约定多少？"]
    scores = idx.matrix @ query_vec
    order = np.argsort(-scores)

    assert idx.doc_ids[order[0]] == arts[0].id, "定金问题应命中第 0 条（定金条文）"

    # 持久化往返：save 会写 meta（模型名 + 后端），load 要能拒绝对不上的配置
    path = tmp_path / "v.npz"
    idx.save(path)
    loaded = VectorIndex.load(path, rec["embed_model"], backend="nvidia")
    assert loaded.matrix.shape == idx.matrix.shape
    assert np.allclose(loaded.matrix, idx.matrix, atol=1e-6)


# ================================================================
# Rerank 的真实 logit
# ================================================================


def test_real_rerank_puts_deposit_article_first(rec):
    """真实 rerank 端点的排序：定金问题 → 定金条文（index 0）必须排第一。

    这是回放里最有信息量的一条断言：它用的是端点真返回的 logit（约 -1.37 vs -3.0），
    证明精排确实在「条文措辞高度相似」的场景下有判别力。
    """
    ranked = rec["reranks"]["定金最多能约定多少？"]
    assert ranked, "该查询没有录制结果"
    assert ranked[0][0] == 0, f"期望定金条文（index 0）排第一，实际 {ranked[:3]}"


def test_real_rerank_ranking_for_all_queries(rec):
    """三条查询各自的真值首位都在预期位置（0=定金 / 1=出租人 / 2=相邻关系）。"""
    expected = {
        "定金最多能约定多少？": 0,
        "房东不退押金怎么办？": 1,
        "楼上装修漏水把我家墙泡了": 2,
    }
    for query, want in expected.items():
        ranked = rec["reranks"][query]
        assert ranked[0][0] == want, f"{query[:12]}：期望 index {want} 排第一，实际 {ranked[:3]}"


def test_real_rerank_logit_is_negative_and_narrow(rec):
    """真实 logit 是负值且量程很窄 —— 这解释了 `rerank_min_spread` 为什么必须存在。

    实测量程（2026-12-17 录制）：定金问题 2.13、押金问题 0.495、漏水问题 0.619。
    而 `apply_fusion` 的 RRF 分是 1/(60+rank) ≈ 0.016 量级。
    **两个量纲相差两个数量级**，直接覆盖会把 RRF 的排序贡献整体抹掉。

    注意 0.495 这一例正好贴着默认 `rerank_min_spread=0.5` —— 说明「量程窄就整批跳过」
    这条保护在真实数据上**真的会触发**，不是纸面设计。
    """
    for query, ranked in rec["reranks"].items():
        scores = [s for _, s in ranked]
        assert all(s < 0 for s in scores), f"{query[:12]}：logit 出现非负值 {scores}"
        spread = max(scores) - min(scores)
        assert 0.3 < spread < 5.0, f"{query[:12]}：logit 量程 {spread:.2f} 超出预期区间"

    # 至少有一条落在默认 min_spread=0.5 的边界附近：证明该阈值不是可有可无的
    spreads = [max(s for _, s in r) - min(s for _, s in r) for r in rec["reranks"].values()]
    assert min(spreads) < 0.6, f"所有查询量程都远大于 0.5，该阈值在当前数据上不会触发：{spreads}"


def test_real_rerank_through_nvidia_reranker(rec):
    """用真实 logit 走一遍 `NvidiaReranker`：验证融合后名次与端点原始名次一致。

    这里给 `min_spread` 一个足够小的值，避免「量程窄就整批跳过」把断言变成恒真。
    真实 logit 量程约 1.8，默认 `rerank_min_spread=0.5` 不会跳过；
    但为了断言与默认配置无关，这里显式传 0.0。
    """
    from app.retrieval.rerank import NvidiaReranker

    class _RecordingClient:
        """把录制的 logit 按 index 回放。"""
        available = True

        def __init__(self, ranked):
            self._ranked = [(int(i), float(s)) for i, s in ranked]

        def rerank(self, query, passages):
            return list(self._ranked)

    class _Hit:
        def __init__(self, aid, score, rrf):
            self.article = type("A", (), {"id": aid, "text": aid})()
            self.score = score
            self.features = {"rrf": rrf, "fused": rrf}

    query = "定金最多能约定多少？"
    ranked = rec["reranks"][query]
    hits = [_Hit(f"A{i}", 0.03 - i * 0.01, 0.03 - i * 0.01) for i in range(len(ranked))]

    cfg = type("Cfg", (), {"retrieval": type("R", (), {
        "rrf_k": 60, "rerank_weight": 1.0, "rerank_fusion": "score",
        "rerank_min_spread": 0.0, "rerank_enabled": True,
        "rerank_backend": "nvidia", "rerank_model": rec["rerank_model"],
    })()})()

    out = NvidiaReranker(_RecordingClient(ranked), cfg).rerank(query, hits, len(hits))

    assert out[0].article.id == "A0", "真实 logit 首位应让 A0（定金条文）排第一"
    # rerank 原始分要留痕，否则事后无法判断名次是模型给的还是融合给的。
    # 精度按源码来：apply_fusion 里写的是 round(raw, 4)，所以只对到 4 位小数。
    assert out[0].features["rerank_raw"] == pytest.approx(round(ranked[0][1], 4), abs=1e-9)
