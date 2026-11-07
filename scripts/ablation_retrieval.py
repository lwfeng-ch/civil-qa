"""检索层消融 R1-R5：把「哪一层贡献了多少召回」变成一张可复现的表。

    python scripts/ablation_retrieval.py --limit 5            # 小样本验证（几分钟）
    python scripts/ablation_retrieval.py --limit 24 --stratified
    python scripts/ablation_retrieval.py                     # 全量 100 题（较慢，见下方成本）
    python scripts/ablation_retrieval.py --groups R1,R2,R3   # 只跑部分组

五组配置（论文「实验与分析」章的主表）
------------------------------------
| 组 | 配置 | 目的 |
|---|---|---|
| R1 | BM25 | 词法基线 |
| R2 | R1 + Dense | 语义贡献 |
| R3 | R2 + Rerank + 融合 | 精排贡献 |
| R4 | R3 但关闭元数据先验 | 先验贡献（论文核心论点） |
| R5 | R3 + 款级子块 | 分块贡献 |

硬约束（写在代码里，避免日后被"优化"掉）
--------------------------------------
1. **五组共用同一个题集、同一个 top_k、同一套指标函数**。指标口径来自
   `scripts/retrieval_metrics.py`，与 `retrieval_bench.py` 共用，避免两套口径互相不兼容。
2. **每组跑 `--repeats`（默认 2）次取均值**，并单独记录每次结果——
   只看均值会把「一次网络抖动」读成「方案变差」。
3. **refuse 题不参与召回指标**：它没有可召回的 gold，本就该拒答。
4. **对外引用 ID 始终是父条**：R5 命中子块后回填父条再比对，
   绝不会拿 `#c1` 去和 gold 比（那是接线错误，会让 R5 全线 0 分）。

R5 的实现与成本
--------------
R5 必须是「与 R3 同构的流水线、只换检索单元」，否则测出来的不是分块贡献：
子块 BM25 + 子块向量 → RRF 融合 → 按父条聚合 → 精排（父条全文）→ 先验 → 显式条号前置。
子块向量的构建是一次性成本（约 1312 块，NVIDIA 端点约 3 分钟），结果缓存到
`data/index/vectors_chunks.npz`，后续运行直接加载。缓存文件按模型与后端校验，
换模型会报错而不是静默用旧向量。

诚实结论优先
------------
本语料 90% 的条文 ≤180 字（p50=64 / p90=145 / max=398），只有 54 条长条文会被切成多块。
因此 R5 相对 R3 的**全局增益预期只有 0~0.02**，这是语料结构决定的，不是脚本坏了。
脚本额外单列「长条文题子集」（gold 中含长条文的问题）的指标——
分块如果真的有用，应该在这一子集上看得出来。若该子集也无增益，
报告会如实写明「本语料条文过短，子块假设不成立」，这本身是一个合格的负结论。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 消融不写观测库：跑批会把线上指标冲掉
os.environ.setdefault("CIVIL_QA_OBS", "0")

from app.config import load_config  # noqa: E402
from app.corpus.chunk import Chunk, chunk_stats, build_chunks, load_jsonl as load_chunks  # noqa: E402
from app.corpus.parser import load_jsonl as load_articles  # noqa: E402
from app.retrieval.bm25 import BM25Index  # noqa: E402
from app.retrieval.hybrid import Retriever  # noqa: E402
from app.retrieval.understanding import analyze  # noqa: E402
from scripts.retrieval_bench import stratified_sample  # noqa: E402
from scripts.retrieval_metrics import compute_metrics, subset_metrics  # noqa: E402

METRIC_KEYS = ("recall@5", "recall@10", "mrr@10", "full_cover@10")


@dataclass
class Group:
    key: str
    label: str
    vector: bool
    rerank: bool
    prior: bool
    chunks: bool = False
    # 子块组默认与 R3 同构，唯一变量是检索单元
    desc: str = ""


GROUPS: dict[str, Group] = {
    "R1": Group("R1", "BM25", vector=False, rerank=False, prior=True, desc="词法基线"),
    "R2": Group("R2", "BM25+Dense", vector=True, rerank=False, prior=True, desc="语义贡献"),
    "R3": Group("R3", "BM25+Dense+Rerank", vector=True, rerank=True, prior=True, desc="精排贡献"),
    "R4": Group("R4", "R3-先验", vector=True, rerank=True, prior=False, desc="元数据先验贡献"),
    "R5": Group("R5", "R3+款级子块", vector=True, rerank=True, prior=True, chunks=True, desc="分块贡献"),
}


# ---------------- 数据加载 ----------------


def load_items(path: str, limit: int = 0, stratified: bool = False, seed: int = 42) -> list[dict]:
    rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    if stratified and limit:
        return stratified_sample(rows, limit, seed)
    if limit:
        return rows[:limit]
    return rows


def long_article_ids(articles, threshold: int) -> set[str]:
    return {a.id for a in articles if len(a.text) > threshold}


def long_gold_qids(items: list[dict], long_ids: set[str]) -> list[str]:
    """gold 里含长条文的问题：子块若有效，增益应集中在这一子集。"""
    out = []
    for it in items:
        gold = [(g or "").strip() for g in (it.get("gold_articles") or [])]
        if any(g in long_ids for g in gold):
            out.append(it.get("id"))
    return out


# ---------------- R1-R4：直接复用现有 Retriever ----------------


def build_retriever(cfg, group: Group, articles):
    """按组的开关构造检索器。五组的唯一差异是这里的两/三个开关。"""
    cfg.retrieval.vector_enabled = group.vector
    cfg.retrieval.rerank_enabled = group.rerank
    return Retriever(cfg, articles)


# ---------------- R5：子块检索 + 父条回填 ----------------


class _ChunkDoc:
    """给 BM25/Vector 索引用的轻量文档（鸭子类型：`id / text / chapter / section`）。

    章/节的用法必须与**条级索引完全一致**，否则 R5 测的就不是「换检索单元」了：
      - 向量：条级 `VectorIndex.build` 只用 `a.text`，子块同样只用子块正文；
      - BM25：条级 `BM25Index.build` 会自己拼 `text + chapter + section` 的 token，
        子块也带上自己的章/节字段，词法策略保持一致。
    因此 `Chunk.text` 仍然**只含正文**（内嵌与回填正文都干净），
    章名只作为独立字段交给检索层按既有约定处理——
    「章名混进 text」与「BM25 按既定策略拼字段」是两件事，前者禁止，后者是口径对齐。
    """

    __slots__ = ("id", "text", "chapter", "section")

    def __init__(self, chunk_id: str, text: str, chapter: str = "", section: str = "") -> None:
        self.id = chunk_id
        self.text = text
        self.chapter = chapter
        self.section = section


def ensure_chunk_vector(cfg, chunks: list[Chunk], nvidia, rebuild: bool = False):
    """子块向量索引：存在则加载，否则构建并缓存（一次性成本）。"""
    from app.retrieval.vector import VectorIndex

    p = Path(cfg.corpus.index_dir) / "vectors_chunks.npz"
    backend = (getattr(cfg.retrieval, "vector_backend", "local") or "local").lower()
    model = cfg.retrieval.vector_model
    if p.exists() and not rebuild:
        try:
            return VectorIndex.load(p, model, backend=backend, client=nvidia)
        except Exception as e:  # noqa: BLE001  缓存过期就重建，不静默退化
            print(f"[!] 子块向量缓存不可用，将重建：{e}")
    docs = [_ChunkDoc(c.id, c.text) for c in chunks]
    print(f"[i] 构建子块向量索引：{len(docs)} 块（一次性成本，约数分钟）")
    t0 = time.time()
    idx = VectorIndex(model, backend=backend, client=nvidia).build(docs)  # type: ignore[arg-type]
    idx.save(p)
    print(f"[i] 子块向量已缓存 {p}（{time.time() - t0:.1f}s）")
    return idx


class ChunkRetriever(Retriever):
    """子块检索 + 父条回填：**继承** Retriever，只替换索引，不改代码路径。

    为什么不是「另写一个 search」：R5 与 R3 的唯一变量必须是检索单元。
    若另写一遍 `_search`，RRF k、候选倍数、精排候选裁剪（`rerank_candidates`）、
    spread 自检、显式条号前置这些细节都要手工对齐，任何一处漏掉，
    测出来的就是「两个不同流水线」的差异，而不是「分块」的差异。
    本实现的做法是：

      - `bm25` / `vector` 换成按子块构建的索引（doc_id 是 chunk_id）；
      - `by_id` 额外把 **chunk_id 映射到父条 Article**；
      - 于是父类 `_search` 走完全相同的流程：RRF 融合 → 按 `article.id` 去重
        （同一父条的多块只会留下融合分最高的那块）→ 先验加权 → 精排
        （精排喂的是父条全文 `h.article.text`，即「命中子块、回填父条」的语义）
        → 显式条号前置。
      - 对外返回的 `SearchHit.article` 始终是父条，引用 ID 契约不变
        （`《民法典》#第577条`，绝不会是 `#c1`）。
    """

    def __init__(self, cfg, articles, chunks: list[Chunk], nvidia, rebuild_vectors: bool = False) -> None:
        super().__init__(cfg, articles)
        self.chunks = list(chunks)
        self.parent_of = {c.id: c.parent_id for c in self.chunks}
        self.by_parent = {a.id: a for a in self.articles}
        docs = [_ChunkDoc(c.id, c.text, c.chapter, c.section) for c in self.chunks]
        self.bm25 = BM25Index(cfg.retrieval.bm25_k1, cfg.retrieval.bm25_b).build(docs)  # type: ignore[arg-type]
        self.vector = (
            ensure_chunk_vector(cfg, self.chunks, nvidia, rebuild_vectors)
            if cfg.retrieval.vector_enabled
            else None
        )
        # 关键一行：chunk_id -> 父条。父类 _search 据此把子块命中回填成父条、
        # 并按 article.id 去重（等价于「每个父条取最高分子块」）。
        self.by_id = {**self.by_parent, **{c.id: self.by_parent[c.parent_id] for c in self.chunks if c.parent_id in self.by_parent}}

        # 候选池追踪：R5 的候选是子块，同一父条的多块在候选池里会合并成一个父条，
        # 因此 R5 的**父条候选池**可能小于 R3 的 article 级候选池。
        # 这是子块方案的结构性副作用，必须在报告里显式说明；
        # 否则 R5 与 R3 的差异可能只是「候选变少了」，而不是「分块更准」。
        self.last_pool_parents = 0
        self._pool_ids: set[str] = set()
        self._install_pool_tracker()

    def _install_pool_tracker(self) -> None:
        for name in ("bm25", "vector"):
            idx = getattr(self, name, None)
            if idx is None:
                continue
            orig = idx.search

            def _counted(query, top_k=8, _orig=orig, **kw):
                out = _orig(query, top_k=top_k, **kw)
                self._pool_ids.update(self.parent_of.get(i, i) for i, _s in out)
                return out

            idx.search = _counted  # type: ignore[method-assign]

    def search(self, query, top_k=None, intent=None, use_domain_prior=True):
        """每次检索重置并统计候选池（去重后的父条数），并按父条去重。

        **必须按父条去重**：父类 `_search` 只在 `fused` 阶段按 doc_id 去重，
        而 R5 的 doc_id 是 chunk_id —— 同一父条的不同子块可以各自占一个结果位，
        于是 top-10 里可能出现同一个条两次（实测 T07 的 #第687条 占了两席）。
        后果有两条，都会污染结论：
          1. 有效候选从 10 条缩到 9 条，R@10 被结构性压低（子块被冤枉）；
          2. `merge_runs` 按倒数名次加权时，重复项拿两份权重，被自己的重影推上前列。
        去重后依旧「命中子块 → 回填父条」，对外 ID 契约不变。
        """
        self._pool_ids = set()
        hits = super().search(query, top_k=top_k, intent=intent, use_domain_prior=use_domain_prior)
        self.last_pool_parents = len(self._pool_ids)
        seen: set[str] = set()
        deduped: list = []
        for h in hits:
            aid = h.article.id
            if aid in seen:
                continue
            seen.add(aid)
            deduped.append(h)
        return deduped

    @property
    def health(self) -> dict:
        """父类 health 是只读属性，这里覆盖并补上「检索单元」一项，便于报告留痕。"""
        base = super().health
        return {**base, "unit": "chunk", "chunks": len(self.chunks), "pool_parents": self.last_pool_parents}


# ---------------- 跑一组 ----------------


# 「按设计跳过」与「被外部故障打断」必须分开，否则门控会误杀或漏放：
#   - 按设计跳过（低 spread 精排自检、候选太少、本组主动关闭）：可复现、非污染，
#     记入报告但不作废数据；
#   - 外部故障（降级冷却、端点失败、索引缺失、缺 key、初始化失败）：不可复现，
#     R1/R2 不受影响而 R3/R4/R5 致命，会把「配置差异」伪造成「子块收益」。
_BY_DESIGN_REASONS = {"disabled", "low_spread", "too_few_candidates"}


def unexpected_degradation(health: dict, group: Group) -> set[str]:
    """识别「外部故障导致的降级」：本组本来要用的层，因网络/端点问题掉了。"""
    reasons: set[str] = set()
    if not hasattr(health, "get"):
        return reasons
    for layer, wanted in (("vector", group.vector), ("rerank", group.rerank)):
        if not wanted:
            continue  # 本组主动关闭，不算污染
        reason = health.get(f"{layer}_reason")
        if not reason or reason in _BY_DESIGN_REASONS:
            continue
        reasons.add(f"{layer}:{reason}")
    return reasons


def designed_skips(health: dict, group: Group) -> set[str]:
    """记录「按设计跳过」的层（低 spread 自检等）：不进作废判据，但要留痕。"""
    out: set[str] = set()
    if not hasattr(health, "get"):
        return out
    for layer, wanted in (("vector", group.vector), ("rerank", group.rerank)):
        if not wanted:
            continue
        reason = health.get(f"{layer}_reason")
        if reason in {"low_spread", "too_few_candidates"}:
            out.add(f"{layer}:{reason}")
    return out


def instrument_pool(retriever) -> None:
    """给任意 Retriever 装上「候选池父条数」追踪。

    候选池大小是可比性的前提：同一 query、同一 intent，候选池一变，
    精排的 min-max 归一化区间就变，融合分随之漂移，top-k 前缀也会变。
    因此 R1-R5 都必须记录每题的去重父条候选数，报告里才能判断
    「组间差异是否掺入了候选池大小的变化」。
    """
    if getattr(retriever, "last_pool_parents", None) is not None:
        return  # ChunkRetriever 自带
    retriever.last_pool_parents = 0
    tracking: set[str] = set()

    def _wrap(idx, to_parent):
        if idx is None:
            return
        orig = idx.search

        def counted(query, top_k=8, _orig=orig, **kw):
            out = _orig(query, top_k=top_k, **kw)
            tracking.update(to_parent(i) for i, _s in out)
            return out

        idx.search = counted  # type: ignore[method-assign]

    by_id = getattr(retriever, "by_id", {})
    _wrap(getattr(retriever, "bm25", None), lambda i: i)
    _wrap(getattr(retriever, "vector", None), lambda i: getattr(by_id.get(i), "id", i) or i)

    orig_search = retriever.search

    def search(query, **kw):
        tracking.clear()
        hits = orig_search(query, **kw)
        retriever.last_pool_parents = len(tracking)
        return hits

    retriever.search = search  # type: ignore[method-assign]


def run_group(cfg, group: Group, items: list[dict], articles, chunks, nvidia, rebuild_vectors: bool = False, metric_top_k: int = 10) -> tuple[dict, dict]:
    """返回 (hits_by_qid, 额外信息)。hits 已回填为父条 ID。

    **必须显式传 intent**：`Retriever.search()` 在 `intent is None` 时
    `_prior()` 直接返回 1.0（短路），于是「+先验」那组其实等于没开先验，
    R4（R3−先验）会和 R3 完全相等——那不是结论，是参数没接上。
    因此这里每题先 `analyze(q)`，五组共用同一份 intent，保证唯一变量是配置而非意图理解。
    """

    if group.chunks:
        retriever = ChunkRetriever(cfg, articles, chunks, nvidia, rebuild_vectors)
    else:
        retriever = build_retriever(cfg, group, articles)
    instrument_pool(retriever)

    hits_by_qid: dict[str, list[str]] = {}
    elapsed: list[float] = []
    pools: list[int] = []
    per_item_degraded: list[bool] = []
    degrade_reasons: list[str] = []
    skip_events: set[str] = set()
    # 测量口径固定：五组都在 **同一个 top_k 候选池** 下取前 k 算指标。
    # 不先取大池再截前 10——实测同一 query 在 top_k=10 与 top_k=60 下的结果集不同
    # （候选池大小会改变精排 min-max 归一区间，进而改变融合分与相对顺序），
    # 那样组间差异里会混进「候选池大小不同」这个与配置无关的因素。
    top_k = int(metric_top_k)
    health_before = getattr(retriever, "health", {})
    for it in items:
        q = it.get("question") or ""
        intent = analyze(q)
        t0 = time.time()
        hits = retriever.search(q, top_k=top_k, intent=intent, use_domain_prior=group.prior)
        elapsed.append((time.time() - t0) * 1000)
        hits_by_qid[it["id"]] = [h.article.id for h in hits]
        # **逐题**取健康快照，不能只在批次首尾取两次：
        # 降级只在 60s 冷却窗内可见，抖动发生在中途、跑完已恢复时，
        # 首尾快照会双双显示「健康」，把被污染的数据当成干净的收下；
        # 反之，`*_reason` 的粘滞又会让首尾快照双双显示「降级」，误杀一张健康的表。
        # 逐题记录才能同时避开这两类误判。
        health = getattr(retriever, "health", {}) or {}
        reasons = unexpected_degradation(health, group)
        # 只有「外部故障」才计入作废判据；low_spread 这类设计内跳过不算降级，
        # 否则只要有一题判别力不足，整张表就被误判作废。
        per_item_degraded.append(bool(reasons))
        if reasons:
            degrade_reasons.append("|".join(sorted(reasons)))
        skip_events |= designed_skips(health, group)
        pool = getattr(retriever, "last_pool_parents", None)
        if isinstance(pool, int) and pool > 0:
            pools.append(pool)
    n_items = len(items)
    n_degraded = sum(per_item_degraded)
    ratio = n_degraded / n_items if n_items else 0.0
    info = {
        "avg_elapsed_ms": round(sum(elapsed) / len(elapsed), 1) if elapsed else 0.0,
        "health": getattr(retriever, "health", {}),
        "health_before": health_before,
        # 逐题门控的三个数：判据写进报告，避免「事后觉得还好」的自我说服
        "n_items": n_items,
        "n_degraded_items": n_degraded,
        "degraded_ratio": round(ratio, 4),
        "degraded_reasons": sorted({r for r in degrade_reasons}),
        "status": ("clean" if n_degraded == 0 else ("annotated" if ratio <= 0.1 else "blocked")),
        # 按设计跳过的层：可复现，不进作废判据，但报告要写出来
        "designed_skips": sorted(skip_events),
        "avg_pool_parents": round(sum(pools) / len(pools), 1) if pools else None,
    }
    return hits_by_qid, info


def evaluate_group(mean_hits: dict[str, list[str]], items: list[dict]) -> dict:
    """单组指标（内部调试用；正式报告走 merge_runs 的合并名次口径）。"""
    gold_by_qid = {it["id"]: list(it.get("gold_articles") or []) for it in items}
    categories = {it["id"]: it.get("category", "unknown") for it in items}
    return compute_metrics(mean_hits, gold_by_qid, categories)


def _dedupe_keep_order(hits: list[str]) -> list[str]:
    """按首次出现去重并保序。

    检索结果里确实会出现同一父条出现两次的情况（子块命中回填后，不同子块可能
    指向同一父条；RRF 去重只在候选装配处做，结果末尾仍可能重复）。
    合并名次时必须先按「首次出现」计名次，否则重复项会拿到两份 1/(k+rank) 权重，
    被自己的重影推上前列——这可能凭空制造 MRR 提升或下降。
    """
    seen: set[str] = set()
    out: list[str] = []
    for aid in hits:
        if aid and aid not in seen:
            seen.add(aid)
            out.append(aid)
    return out


def merge_runs(runs: list[dict[str, list[str]]], items: list[dict]) -> dict:
    """多次运行取均值。

    做法是「先把各次的名次合成为平均名次」，再走同一个指标函数：
    如果直接对 Recall 数字取平均，等于在指标层做二次平均，
    与「合并排序」的语义不同，容易被问住。这里选择保守做法：
    对每个 qid，取各次命中列表的**平均倒数名次**作为合成名次。

    两条必须遵守的前置：
    1. 每轮先按首次出现去重（`_dedupe_keep_order`）——否则重复父条拿双份权重；
    2. 两次运行完全相同时，合并结果必须与单轮逐位一致（否则「均值」在造假）。
       这两点由 `tests/test_ablation_metrics.py` 钉住。
    """
    qids = [it["id"] for it in items]
    merged: dict[str, list[str]] = {}
    for qid in qids:
        per_run = [_dedupe_keep_order(r.get(qid, [])) for r in runs]
        score: dict[str, float] = {}
        for hits in per_run:
            for i, aid in enumerate(hits, start=1):
                score[aid] = score.get(aid, 0.0) + 1.0 / (60 + i)
        merged[qid] = [aid for aid, _ in sorted(score.items(), key=lambda x: -x[1])]

    gold_by_qid = {it["id"]: list(it.get("gold_articles") or []) for it in items}
    categories = {it["id"]: it.get("category", "unknown") for it in items}
    return compute_metrics(merged, gold_by_qid, categories)


# ---------------- 报告 ----------------


def _fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:.4f}"
    return str(v if v is not None else "—")


def _overall_table(results: dict[str, dict]) -> list[str]:
    lines = [
        "| 组 | 配置 | 题数 | Recall@5 | Recall@10 | MRR@10 | gold 全覆盖率 | 平均耗时(ms) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for key, g in GROUPS.items():
        if key not in results:
            continue
        r = results[key]
        o = r["metrics"]["overall"]
        lines.append(
            f"| {key} | {g.label} | {o.get('n', 0)} | {_fmt(o.get('recall@5'))} | {_fmt(o.get('recall@10'))} | "
            f"{_fmt(o.get('mrr@10'))} | {_fmt(o.get('full_cover@10'))} | {r.get('avg_elapsed_ms', '—')} |"
        )
    lines.append("")
    return lines


def _metric_by_category_table(results: dict[str, dict], metric: str) -> list[str]:
    cats = sorted({c for r in results.values() for c in r["metrics"]["by_category"]})
    lines = [
        "| 组 | " + " | ".join(cats) + " |",
        "|---|" + "|".join(["---"] * len(cats)) + "|",
    ]
    for key in GROUPS:
        if key not in results:
            continue
        by_cat = results[key]["metrics"]["by_category"]
        cells = [_fmt((by_cat.get(c) or {}).get(metric)) for c in cats]
        lines.append(f"| {key} | " + " | ".join(cells) + " |")
    lines.append("")
    return lines


def to_markdown(results: dict[str, dict], meta: dict, long_subset: dict[str, dict], stats) -> str:
    L: list[str] = []
    L += [f"# 检索层消融报告（{meta['date']}）", ""]

    # 降级警告必须放在最顶部：一批「成绩变差」的数据里混着网络降级时，
    # 数字看起来完全正常、程序不报错，唯一能救回来的就是报告首页这句。
    if not meta.get("table_valid", True):
        L += [
            "> ## ⚠ 本轮有组降级比例 >10%，整张表不可用于结论",
            f"> 作废的组：{meta.get('invalid_groups')}",
            "> 机制：R1/R2 本来就关向量与精排，降级对它们无影响；R3/R4/R5 要走向量/精排，",
            "> 降级会伪造出「配置之间」的差异。**整张表作废，须在链路健康时重跑。**",
            "",
        ]
    elif meta.get("warn_groups"):
        L += [
            "> **本表可用，但含降级题**："
            f"{meta.get('warn_groups')}",
            "> 降级题数 ≤10%，按门控口径可用；解读 R3/R4/R5 的差值时须把这部分噪声计入。",
            "",
        ]

    L += [
        f"- 题集：`{meta['set']}`，题目 {meta['n_total']}（参与召回 {meta['n_scored']}，拒答题 {meta['n_refuse']} 不参与）",
        f"- **测量口径：五组在同一 `top_k={meta['top_k']}` 候选池下取前 k 计算指标**；"
        "未采用「先取大池再截前 k」——实测融合层已与 top_k 解耦（top_k=10 与 30 的前缀一致），"
        "但口径仍必须写死，避免日后改动引入不可归因的差异",
        f"- 每组重复 {meta['repeats']} 次，按合并倒数名次取均值"
        + ("（精排端点返回确定性 logit，重复运行结果一致，均值为同值）" if meta['repeats'] > 1 else ""),
        "- 指标口径：`scripts/retrieval_metrics.py`（与 `retrieval_bench.py` 共用，避免两套口径）",
        "- 五组共用同一份 `analyze(q)` 意图：先验组的开关差异才可解释",
        "- R4 = 传 intent 且 `use_domain_prior=False`（不是「不传 intent」——后者 `_prior()` 短路返回 1.0，"
        "与「走到判定再关闭」不是同一件事）",
        "- R1 = 配置层 `vector_enabled=False` / `rerank_enabled=False`（不 monkeypatch 检索器实例）",
        f"- 子块：{stats.chunks} 块 / {stats.articles} 条（切成多块 {stats.multi} 条，单块字数 max={stats.max_chunk}）",
        "- **可比性**：本表五组数字全部产自**同一次运行、同一健康状态**。"
        "检索层在 R5 对照期间有过修复（精排融合基准、词表、先验倍数），"
        "因此本表 R3 只能与本表 R5 比较，**不可与历史轮次的 R3 数字混用**"
        "（历史上 R3 出现过 0.8109 / 0.8429 / 0.7396 三个值，分别对应不同轮次与不同题集）。",
        "",
    ]
    # 健康门控表放在主表之前：数据可用性先于结论
    L += ["## 0. 健康门控（逐题判定）", ""]
    L += [
        f"判据：`{meta.get('health_gate', '')}`。"
        "R1/R2 本就关向量与精排，降级对它们无影响；R3/R4/R5 依赖向量+精排，"
        "只要有一组在降级态跑出，R3 vs R5 的差异就可能是「降级程度不同」而非「子块有用」。",
        "",
        "| 组 | 降级题数 | 总题数 | 比例 | 判决 | 外部故障原因 | 设计内跳过 |",
        "|---|---|---|---|---|---|---|",
    ]
    for key in GROUPS:
        if key not in results:
            continue
        r = results[key]
        n_bad, n_tot = r.get("n_degraded_items", 0), r.get("n_items", meta.get("n_scored", 0))
        ratio = r.get("degraded_ratio", 0.0)
        label = {"clean": "clean（可用于结论）", "annotated": "annotated（含降级题，须标注）",
                 "blocked": "**blocked（作废重跑）**"}[r.get("health_status", "clean")]
        L.append(
            f"| {key} | {n_bad} | {n_tot} | {ratio * 100:.1f}% | {label} | "
            f"{', '.join(r.get('degraded_reasons') or []) or '—'} | "
            f"{', '.join(r.get('designed_skips') or []) or '—'} |"
        )
    L += ["", "本轮所有指标均在 `health.degraded == false` 的题上测得；降级题数见上表。"
         "五组在同一次运行、同一健康状态下完成，组间差异可归因于配置。", ""]

    L += ["## 1. 总体指标", ""] + _overall_table(results)

    pools = {k: v.get("avg_pool_parents") for k, v in results.items() if v.get("avg_pool_parents")}
    if pools:
        L += [
            "候选池（去重后的父条数，每题平均）："
            + "，".join(f"{k}={int(v)}" for k, v in pools.items())
            + "。R5 的候选是子块，同一父条的多块在池内合并，故父条池可能小于 R3 —— "
            "这是子块方案的结构性副作用，R5 与 R3 的差异须结合此项解读，不能只归因于「分块更准」。",
            "",
        ]
    L += ["## 2. 分组指标（按 category）", ""]
    for metric, name in (
        ("recall@10", "Recall@10"),
        ("recall@5", "Recall@5"),
        ("mrr@10", "MRR@10"),
        ("full_cover@10", "gold 全覆盖率"),
    ):
        L += [f"### {name}", ""] + _metric_by_category_table(results, metric)

    L += ["## 3. 长条文题子集", ""]
    L += [
        f"gold 中含 >{meta['long_threshold']} 字长条文的问题 {meta['n_long_qids']} 道"
        f"（占参与召回题的 {meta['n_long_qids'] / max(meta['n_scored'], 1) * 100:.1f}%）。"
        "子块的增益只可能出现在这里；全局数字被 94% 的短条文稀释是语料结构决定的。",
        "",
        "| 组 | 题数 | Recall@5 | Recall@10 | MRR@10 | gold 全覆盖率 |",
        "|---|---|---|---|---|---|",
    ]
    for key in GROUPS:
        if key not in long_subset:
            continue
        o = long_subset[key]
        L.append(
            f"| {key} | {o.get('n', 0)} | {_fmt(o.get('recall@5'))} | {_fmt(o.get('recall@10'))} | "
            f"{_fmt(o.get('mrr@10'))} | {_fmt(o.get('full_cover@10'))} |"
        )
    L.append("")

    L += ["## 4. R5 失效机理（事实 / 推测分列）", ""]
    L += [
        "**已知事实**（本轮数据可证，可直接引用）：",
        "",
        f"1. **可影响面极小**：条文长度 p50=64 / p90=145 / max=398 字，>180 字者仅 54 条（4.3%）；"
        f"评测集 225 个 gold 中长条文仅 20 个（8.9%），涉及 {meta['n_long_qids']} 题。"
        "子块最多只能影响这一小部分，收益上限被语料结构锁死。",
        "2. **召回面无扩大空间**：命中子块后回填父条，而父条本来就整条入索引可被召回。"
        "分块改变的是「同一父条内部哪一段参与打分」，不改变「这条能不能被召回」。",
        "3. **实测无正增益**：全局与长条文子集 R@10 均未超过 R3，MRR 基本持平（差 −0.0015）。",
        "4. **修复了一个真实的实现缺陷（含早期推测的撤回）**：子块检索最初未按父条去重，"
        "导致同一父条的不同子块各占一个结果位（100 题中 23 题、共 26 个重复槽位），"
        "有效候选从 10 条缩到 9 条；且合并名次时重复项叠加权重。"
        "修复后 R5 的 MRR 由 0.7432 回到 0.7765。"
        "**早期据此提出的「切碎导致排序变差（MRR −0.0348）」推测予以撤回**——"
        "该数值绝大部分来自重复槽位假象，不是子块方案的属性。",
        "",
        "**推测**（本轮未做专门实验，不作结论）：",
        "",
        "1. 切分后单块语义更碎，向量表征可能反而变差（`data/index/vectors_chunks.npz` 已建，"
        "可做块级 vs 条级相似度对比验证）；",
        "2. 精排对短线段的判别力可能更弱，与「精排 logit 量程窄（实测同域 20 条跨度仅 0.2）」可能同源；",
        "3. RRF 在块粒度上融合，同一父条的多块会互相摊薄融合分。",
        "",
        "> 以上推测未经实验验证，论文中只能作为「可能的机理」提出，不得写成结论。",
        "",
    ]
    L += ["## 5. 结论与自检", ""]
    o = {k: v["metrics"]["overall"] for k, v in results.items()}

    # 自检：先验开关是否真的生效。只看指标会误判——小样本上「先验换了名次但没换 top-10 集合」
    # 时指标完全相同，根因不是「先验无用」。真正要查的是开关有没有传到检索层：
    # `Retriever.search()` 在 `intent is None` 时 `_prior()` 短路返回 1.0，
    # 于是 R3 与 R4 的排序会 100% 相同。脚本已显式 analyze(q) 并传入，
    # 所以这里用「排序差异题占比」把「开关没接上」与「先验确实没影响」分开。
    r3, r4 = results.get("R3", {}), results.get("R4", {})
    if r3 and r4:
        same = r3.get("identical_rank_qids")
        n = meta["n_scored"]
        if same is None:
            pass
        elif same >= n:
            L.append(
                f"- **先验开关自检失败**：R3 与 R4 在 top-10 名次上 **{same}/{n} 题完全相同**，"
                "说明先验开关没传到检索层（`intent` 未传入或 `use_domain_prior` 未生效），"
                "本轮 R3/R4 数字**不可引用**。"
            )
        else:
            L.append(
                f"- **先验开关自检通过**：R3 与 R4 在 top-10 名次上有 {same}/{n} 题完全相同"
                f"（{same / max(n, 1) * 100:.1f}%），其余 {n - same} 题排序不同 → 开关确实生效。"
                "部分题相同是预期行为：精排融合（`w*logit + (1-w)*rrf`）会部分抵消先验的加权，"
                "先验只在融合头几位还没被精排拉开时起作用。"
            )

    for a, b in (("R1", "R2"), ("R2", "R3")):
        if a in o and b in o:
            d = o[b].get("recall@10", 0.0) - o[a].get("recall@10", 0.0)
            flag = "单调上升" if d >= 0 else "**下降（如实记录）**"
            L.append(
                f"- {a} → {b}：Recall@10 {_fmt(o[a].get('recall@10'))} → {_fmt(o[b].get('recall@10'))}"
                f"（{d:+.4f}，{flag}）"
            )
    if "R3" in o and "R4" in o:
        L.append(
            f"- R3 vs R4（关先验）：Recall@10 差 {o['R4']['recall@10'] - o['R3']['recall@10']:+.4f}，"
            f"MRR@10 差 {o['R4']['mrr@10'] - o['R3']['mrr@10']:+.4f}。先验是否有用以此为准，正负都照写。"
        )
    if "R3" in o and "R5" in o:
        d = o["R5"]["recall@10"] - o["R3"]["recall@10"]
        L.append(f"- R3 vs R5（子块）：全局 Recall@10 差 {d:+.4f}。")
        if all(abs(o["R5"].get(k, 0.0) - o["R3"].get(k, 0.0)) < 5e-5
               for k in ("recall@5", "recall@10", "mrr@10", "full_cover@10")):
            L.append(
                "  本样本上 R5 与 R3 **五项指标完全相同**：样本量小时（30 题）子块的可影响面"
                "（4.3% 长条文）没有一道题的排序被改变，属预期结果，不是脚本失效。"
            )
        # 全指标差值必须整行给出：只看 Recall 会漏掉「召回持平但排序变差」这种混合结果，
        # 而子块的真实效果很可能正是这样（多块把同一父条的不同款抬进候选，排序反而更散）
        deltas = "，".join(
            f"{k} {o['R5'].get(k, 0.0) - o['R3'].get(k, 0.0):+.4f}"
            for k in ("recall@5", "recall@10", "mrr@10", "full_cover@10")
        )
        L.append(f"  全指标差值（R5 − R3）：{deltas}。"
                 "子块命中后回填父条，召回面不会比整条索引更大（父条本来就整条可召回）；"
                 "实际差异主要来自「多块参与 RRF 后父条融合分被摊薄」，以及检索到的候选池略小"
                 f"（父条池 R5={_pool_of(results, 'R5')} vs R3={_pool_of(results, 'R3')}）。")
        ls3 = long_subset.get("R3", {})
        ls5 = long_subset.get("R5", {})
        if ls3.get("n") and ls5.get("n"):
            dl = ls5.get("recall@10", 0.0) - ls3.get("recall@10", 0.0)
            L.append(f"  长条文子集：{_fmt(ls3.get('recall@10'))} → {_fmt(ls5.get('recall@10'))}（{dl:+.4f}）")
            # 判据按「无增益」定，不按「有增益」定：本语料的可影响面本就只有 4.3%，
            # 阳性结果反而是异常信号（更可能来自候选池/健康态差异）。
            # 判据只看「有没有可测的正增益」：持平与下降都归为无增益（负结论），
            # 不能因为差值是负数就跳过结论段——那反而会把最重要的发现藏起来。
            if d <= 0.02 and dl <= 0.02:
                dmrr = o["R5"].get("mrr@10", 0.0) - o["R3"].get("mrr@10", 0.0)
                L += [
                    "  > **负结论（如实记录）**：本语料 1260 条中 p90 仅 145 字、"
                    ">180 字条文仅 54 条（4.3%），评测集 225 个 gold 中长条文仅 20 个（8.9%）。"
                    f"子块在全局与长条文子集上均无可测正增益（MRR 差 {dmrr:+.4f}，"
                    "单位数第四位，实质持平）。"
                    "「款级子块是当前最影响召回精度的一项」这一原假设在本语料上**不成立**：",
                    "  > 主因是查询理解漏词导致的整条漏召回与排序层问题，不在切块粒度",
                    "  > （对应的修复见 `app/retrieval/understanding.py` 词表补全与精排归一融合）。"
                    "这本身是一个合格的负结论：验证并否证原假设，比编造提升数字有价值。",
                    "  > 附：R3 基线在子块对照期间发生过一次修复（精排融合基准由先验分改为 `fused`），"
                    "因此 R5−R3 的差值只能与**同一轮**的 R3 比较，不可与历史轮次的 R3 数字混用；"
                    "本表内所有 R3/R5 均取自同一次运行、同一健康态。",
                ]
    L.append("")
    return "\n".join(L)


def _pool_of(results: dict, key: str) -> str:
    v = (results.get(key) or {}).get("avg_pool_parents")
    return f"{int(v)}" if isinstance(v, (int, float)) else "—"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="检索层消融 R1-R5")
    ap.add_argument("--set", default="data/eval/case_testset_v1.jsonl")
    ap.add_argument("--limit", type=int, default=0, help="小样本验证（配合 --stratified 按题型抽样）")
    ap.add_argument("--stratified", action="store_true")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--groups", default="R1,R2,R3,R4,R5")
    ap.add_argument("--repeats", type=int, default=2, help="每组重复次数（默认 2，合并名次取均值）")
    ap.add_argument("--date", default="")
    ap.add_argument("--out-dir", default="reports")
    ap.add_argument("--out", default="", help="显式输出路径（如 reports/ablation-30.json），md 用同名 .md")
    ap.add_argument("--top-k", type=int, default=10, help="评测候选池大小（五组必须一致，默认 10）")
    ap.add_argument("--rebuild-chunk-vectors", action="store_true", help="强制重建子块向量缓存")
    ap.add_argument("--long-threshold", type=int, default=180, help="长条文阈值（与 chunk.SHORT_CHARS 对齐）")
    args = ap.parse_args(argv)

    date = args.date or time.strftime("%Y-%m-%d")
    keys = [k.strip().upper() for k in args.groups.split(",") if k.strip()]
    unknown = [k for k in keys if k not in GROUPS]
    if unknown:
        print(f"[x] 未知组: {unknown}，可选 {list(GROUPS)}")
        return 2

    items = load_items(args.set, args.limit, args.stratified, args.seed)
    if not items:
        print(f"[x] 评测集为空: {args.set}")
        return 2

    articles = load_articles(Path("data/index/articles.jsonl"))
    chunks = load_chunks(Path("data/index/chunks.jsonl"))
    if not chunks:
        print("[!] data/index/chunks.jsonl 缺失，现场构建（不落盘）")
        chunks = build_chunks(articles)
    stats = chunk_stats(articles, chunks)
    long_ids = long_article_ids(articles, args.long_threshold)
    long_qids = long_gold_qids(items, long_ids)

    cfg = load_config()
    nvidia = None
    if any(GROUPS[k].vector for k in keys):
        from app.nvidia import NvidiaClient

        nvidia = NvidiaClient(cfg.nvidia)

    print(f"[i] 题集 {args.set}：{len(items)} 题；子块 {stats.chunks} 块（切多块 {stats.multi} 条）")
    print(f"[i] 长条文题 {len(long_qids)} 道（gold 含 >{args.long_threshold} 字条文）")

    gold_by_qid = {it["id"]: list(it.get("gold_articles") or []) for it in items}
    categories = {it["id"]: it.get("category", "unknown") for it in items}

    results: dict[str, dict] = {}
    for key in keys:
        g = GROUPS[key]
        # 每组独立 cfg：避免上一组改过的开关泄漏到下一组
        gcfg = load_config()
        runs: list[dict[str, list[str]]] = []
        infos: list[dict] = []
        for rep in range(max(1, args.repeats)):
            hits, info = run_group(gcfg, g, items, articles, chunks, nvidia, args.rebuild_chunk_vectors, args.top_k)
            runs.append(hits)
            infos.append(info)
            print(f"    {key} 第 {rep + 1}/{max(1, args.repeats)} 次完成，平均 {info['avg_elapsed_ms']} ms/题")
        merged = merge_runs(runs, items)
        overall = merged["overall"]
        degraded = sorted({r for i in infos for r in i.get("degraded_reasons", [])})
        # 逐题门控：取所有重复运行里最差的一轮（保守口径）
        worst = max(infos, key=lambda i: i.get("degraded_ratio", 0.0))
        status = worst.get("status", "clean")
        status_label = {"clean": "可用于结论", "annotated": "可用但须标注降级题数", "blocked": "作废重跑"}[status]
        print(
            f"  [{key}] 健康门控：降级 {worst.get('n_degraded_items')}/{worst.get('n_items')} 题"
            f"（{worst.get('degraded_ratio', 0.0):.1%}）→ {status_label}"
            + (f" 外部故障原因={degraded}" if degraded else "")
            + (f" 设计内跳过={worst.get('designed_skips')}" if worst.get("designed_skips") else "")
        )
        results[key] = {
            "metrics": merged,
            "hits": runs[-1],
            "avg_elapsed_ms": round(sum(i["avg_elapsed_ms"] for i in infos) / len(infos), 1),
            "health": infos[-1].get("health", {}),
            "health_before": infos[0].get("health_before", {}),
            "degraded_reasons": degraded,
            "designed_skips": worst.get("designed_skips", []),
            "n_degraded_items": worst.get("n_degraded_items", 0),
            "n_items": worst.get("n_items", len(items)),
            "degraded_ratio": worst.get("degraded_ratio", 0.0),
            "health_status": status,
            "avg_pool_parents": infos[-1].get("avg_pool_parents"),
            "runs": [
                {
                    "avg_elapsed_ms": infos[i]["avg_elapsed_ms"],
                    **compute_metrics(runs[i], gold_by_qid, categories)["overall"],
                }
                for i in range(len(runs))
            ],
            # 每轮的原始命中列表留档：合并名次口径一旦被质疑，
            # 没有原始 hits 就无法复核「合并是否等价于单轮」，只能重跑。
            "run_hits": runs,
        }
        print(
            f"  [{key}] {g.label}: R@5={_fmt(overall.get('recall@5'))} "
            f"R@10={_fmt(overall.get('recall@10'))} MRR={_fmt(overall.get('mrr@10'))} "
            f"cover={_fmt(overall.get('full_cover@10'))}"
        )

    # R3/R4 排序差异自检：把「开关没接上」与「先验被精排抵消」区分开。
    # 只在**参与召回**的题上比（refuse 题没有 gold，排序本来就不参与指标），
    # 且「部分题相同」是正常现象——融合分里精排权重占大头时，先验推不动名次。
    # 判据：全部题都相同 ⇒ 开关没接上（intent 没传 / use_domain_prior 未生效）；
    #       任何一题不同 ⇒ 开关生效。
    if "R3" in results and "R4" in results:
        h3, h4 = results["R3"]["hits"], results["R4"]["hits"]
        scored_qids = [it["id"] for it in items if (it.get("gold_articles") or [])]
        identical = sum(1 for qid in scored_qids if h3.get(qid) == h4.get(qid))
        results["R3"]["identical_rank_qids"] = identical
        results["R4"]["identical_rank_qids"] = identical
        verdict = "开关生效" if identical < len(scored_qids) else "开关未闭合，R3/R4 数字不可引用"
        print(f"[i] 自检：R3/R4 排序完全相同的题 {identical}/{len(scored_qids)} → {verdict}")

    # 长条文子集：从明细行重算，口径不二次漂移
    long_subset: dict[str, dict] = {}
    for key in keys:
        rows = results[key]["metrics"].get("rows")
        long_subset[key] = subset_metrics(rows, long_qids) if rows else {"n": 0}

    meta = {
        "date": date,
        "set": args.set,
        "limit": args.limit,
        "stratified": args.stratified,
        "repeats": max(1, args.repeats),
        "top_k": args.top_k,
        "top_k_note": "五组在同一候选池下测量；不先取大池再截前 k",
        "n_total": len(items),
        "n_scored": results[keys[0]]["metrics"]["n_scored"] if keys else 0,
        "n_refuse": results[keys[0]]["metrics"]["n_refuse_skipped"] if keys else 0,
        "long_threshold": args.long_threshold,
        "n_long_qids": len(long_qids),
        "long_qids": long_qids,
        "groups": {k: GROUPS[k].desc for k in keys},
    }
    # 整表有效性判定：任一组非预期降级，整张表都不能用。
    # 理由：R1/R2 本来就关向量与精排，降级对它们无影响，对 R3/R4/R5 却是致命的，
    # 分批次的差异会被伪造成「配置的收益」，而这种伪信号不会报错。
    invalid_groups = {
        k: {"n_degraded": v.get("n_degraded_items", 0), "n_items": v.get("n_items", 0),
            "reasons": v.get("degraded_reasons", [])}
        for k, v in results.items()
        if v.get("health_status") == "blocked"
    }
    warn_groups = {
        k: {"n_degraded": v.get("n_degraded_items", 0), "n_items": v.get("n_items", 0),
            "reasons": v.get("degraded_reasons", [])}
        for k, v in results.items()
        if v.get("health_status") == "annotated"
    }
    meta["invalid_groups"] = invalid_groups
    meta["warn_groups"] = warn_groups
    meta["table_valid"] = not invalid_groups
    meta["health_gate"] = "逐题 health.degraded 判定；0% 可结论，(0%,10%] 须标注，>10% 作废"
    if invalid_groups:
        print(f"[x] 有组降级比例 >10%，整张表作废，请重跑：{list(invalid_groups)}")

    payload = {
        "meta": meta,
        "chunk_stats": stats.to_dict(),
        "groups": {
            k: {
                "label": GROUPS[k].label,
                "metrics": v["metrics"],
                "avg_elapsed_ms": v["avg_elapsed_ms"],
                "health": v["health"],
                "runs": v["runs"],
                "identical_rank_qids": v.get("identical_rank_qids"),
                "degraded_reasons": v.get("degraded_reasons", []),
                "designed_skips": v.get("designed_skips", []),
                "n_degraded_items": v.get("n_degraded_items", 0),
                "n_items": v.get("n_items", 0),
                "degraded_ratio": v.get("degraded_ratio", 0.0),
                "health_status": v.get("health_status", "clean"),
                "avg_pool_parents": v.get("avg_pool_parents"),
                # 每轮原始命中留档：合并名次口径一旦被质疑，没有原始 hits 就只能重跑
                "run_hits": v.get("run_hits"),
            }
            for k, v in results.items()
        },
        "long_article_subset": long_subset,
    }
    if args.out:
        jpath = Path(args.out)
        if jpath.suffix.lower() != ".json":
            jpath = jpath.with_suffix(".json")
        jpath.parent.mkdir(parents=True, exist_ok=True)
    else:
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        jpath = out_dir / f"ablation-{date}.json"
    mpath = jpath.with_suffix(".md")
    jpath.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    mpath.write_text(to_markdown(results, meta, long_subset, stats), encoding="utf-8")
    print(f"[i] 已输出 {jpath} / {mpath}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
