"""精排（可选）：对「查询—条文」逐对打分。

精排负责「排准」，但必须先把两件事说清楚，否则会把噪声当信号：

1. **logit 不是概率，量纲也不封闭。** `nvidia/nemotron-3.5-rerank-8b` 返回可负的 logit，
   实测全量程只有 0.2 左右；而 RRF 融合分是 1/(60+rank) 量级（约 0.016）。
   早期实现拿 logit **直接覆盖** `hit.score`，等于把 RRF 的排序贡献整体抹掉——
   本次检索实验里「押金题 top-10 全是融资租赁条文」的直接成因就是这个量纲跨越。

2. **不是所有 cross-encoder 都可用；判别力必须先测量。**
   实测（2026-11-06，押金题，已知相关 vs 已知无关各 6 条）：
   相关条文 logit 均值 -2.8166、无关条文均值 -2.7960，**gap = -0.0205（负值）**，
   即模型系统性给无关条文更高分，且全量程只有 0.199，与噪声同量级。
   对这种排序器做 min-max 归一，等于把噪声放大到满量程；再给它主导权，结果比不精排更糟。
   所以本模块的顺序是：**先测 spread，判别力不足就整体跳过**，而不是硬着头皮融合。

融合口径（`retrieval.rerank_fusion`）：
  - `score`（默认）：`w × norm(logit) + (1-w) × norm(rrf)`，两份信号都归一到 [0,1] 后加权；
  - `rank`：`1/(rrf_k+rank_rerank) + 1/(rrf_k+rank_rrf)`——logit 绝对值无意义时，
    名次信息仍可用，适合给消融实验做对照。

`features` 里同时保留 `rerank_raw`（原始 logit）与 `rerank`（归一值）：
只存一个的话，事后就无法判断「这次排序是模型给的还是融合给的」。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Sequence

if TYPE_CHECKING:  # pragma: no cover
    from ..config import Config
    from ..nvidia import NvidiaClient
    from .hybrid import SearchHit


def minmax(values: Sequence[float]) -> list[float]:
    """归一到 [0,1]。

    全等时返回 0.5 而不是 0/0：候选集分数全部相同意味着「模型没有给出区分」，
    此时任何归一值都不该被当作强弱信号，居中是最诚实的表达。
    """
    if not values:
        return []
    lo, hi = min(values), max(values)
    if hi <= lo:
        return [0.5] * len(values)
    span = hi - lo
    return [(v - lo) / span for v in values]


def apply_fusion(
    hits: list["SearchHit"],
    raw: dict[str, float],
    *,
    weight: float,
    fusion: str,
    min_spread: float,
    rrf_k: int,
) -> tuple[list["SearchHit"], dict]:
    """把精排原始分融合进 hit.score，返回 (重排后的候选, 本次精排的元信息)。

    约定：`hits` 是待精排的候选（顺序即 RRF 顺序），`raw` 形如 {article_id: logit}。
    未被精排打分的候选（服务端只回部分结果）保持 RRF 分，不参与归一——
    否则它会因为「没有 logit」而被当成分数最低，等于被静默丢弃。
    """
    scored = [h for h in hits if h.article.id in raw]
    if not scored:
        return hits, {"rerank_skipped": "no_scores", "spread": 0.0}

    vals = [float(raw[h.article.id]) for h in scored]
    spread = round(max(vals) - min(vals), 4)
    for h in scored:
        h.features["rerank_raw"] = round(float(raw[h.article.id]), 4)

    # 判别力自检：spread 过窄说明模型对这批候选几乎没给出区别，
    # 此时归一化只会把噪声拉满量程，因此直接退回 RRF 原名次。
    if spread < min_spread:
        for h in hits:
            h.features["rerank_skipped"] = "low_spread"
        return hits, {"rerank_skipped": "low_spread", "spread": spread}

    norm = minmax(vals)
    if fusion == "rank":
        # 名次融合：完全丢弃 logit 绝对值，只用两路的相对次序
        order_rerank = {h.article.id: i + 1 for i, h in enumerate(sorted(scored, key=lambda h: -raw[h.article.id]))}
        order_rrf = {h.article.id: i + 1 for i, h in enumerate(hits)}
        for h in hits:
            if h.article.id not in raw:
                continue
            r_rr = order_rerank[h.article.id]
            r_f = order_rrf[h.article.id]
            h.features["rerank"] = round(1.0 / (rrf_k + r_rr), 5)
            h.features["rerank_rank"] = r_rr
            h.score = 1.0 / (rrf_k + r_rr) + 1.0 / (rrf_k + r_f)
        return sorted(hits, key=lambda h: -h.score), {
            "rerank_skipped": None, "spread": spread, "fusion": "rank"
        }

    w = max(0.0, min(1.0, float(weight)))
    # 第一路信号的基准用 `fused`（RRF × 元数据先验），**不是原始 rrf**。
    # 这是一个曾经真实存在的缺陷：早期实现拿 features["rrf"]（纯 RRF 分）做第二阶段归一，
    # 于是先验在融合阶段生效、到了精排阶段又被整体丢弃——章先验对「精排后的名次」
    # 完全不起作用。实测后果（30 题分层，健康态）：MRR 0.7737，且 T02/T35/T50 三题
    # 首条 gold 从 #1/#1/#2 掉到 #6/#3/#5；改用 fused 后这三题恢复、全局
    # R@5 0.6571→0.7147、R@10 0.8109→0.8429、MRR 0.7737→0.8077、cover 0.5385→0.6154。
    # 缺 `fused` 的历史轨迹（旧索引/旧快照）退回 rrf，保证向后兼容。
    base = [float(h.features.get("fused", h.features.get("rrf", 0.0))) for h in hits]
    base_norm = minmax(base)
    n_norm = {h.article.id: norm[i] for i, h in enumerate(scored)}
    scored_ids = set(n_norm)
    for i, h in enumerate(hits):
        n_rr = n_norm.get(h.article.id)
        if n_rr is None:
            # 未打分候选（服务端只回部分结果 / 低 spread 未覆盖）：
            # 精排维度按「无信息」处理，取该子集最低分，让装配顺序继续由第一阶段名次决定。
            # 绝不能保留原始 RRF 分（0.016 量级），那会被归一空间判成最后一名，
            # 而「没拿到分数」和「模型认为它最差」是两件完全不同的事。
            h.features["rerank"] = None
            n_rr = 0.0
        else:
            h.features["rerank"] = round(n_rr, 4)
        h.score = w * n_rr + (1.0 - w) * base_norm[i]
    return sorted(hits, key=lambda h: -h.score), {
        "rerank_skipped": None, "spread": spread, "fusion": "score", "weight": w,
        "unscored": len(hits) - len(scored_ids),
    }


def _need_spread(cfg: "Config") -> float:
    return float(getattr(cfg.retrieval, "rerank_min_spread", 0.5) or 0.0)


def _weight(cfg: "Config") -> float:
    return float(getattr(cfg.retrieval, "rerank_weight", 0.35) or 0.0)


def _fusion(cfg: "Config") -> str:
    return str(getattr(cfg.retrieval, "rerank_fusion", "score") or "score").strip().lower()


class CrossEncoderReranker:
    """本地 CrossEncoder 后端。

    与 nvidia 后端共用同一套归一与融合：两个后端的 logit / score 语义不同，
    但排序语义必须一致，否则「换后端」会变成一次没被记录的实验变量。
    """

    def __init__(self, model_name: str = "BAAI/bge-reranker-base", cfg: "Config | None" = None) -> None:
        self.model_name = model_name
        self.cfg = cfg
        self.last_meta: dict = {}

    def _load(self):
        if self._model is None:
            try:
                from sentence_transformers import CrossEncoder
            except ImportError as e:  # pragma: no cover
                raise RuntimeError(
                    "未安装 sentence-transformers，无法启用精排。"
                    "请 pip install sentence-transformers 或关闭 retrieval.rerank_enabled"
                ) from e
            self._model = CrossEncoder(self.model_name)
        return self._model

    _model = None

    def rerank(self, query: str, hits: list["SearchHit"], top_k: int) -> list["SearchHit"]:
        return self.rerank_with_meta(query, hits, top_k)[0]

    def rerank_with_meta(self, query: str, hits: list["SearchHit"], top_k: int) -> tuple[list["SearchHit"], dict]:
        if not hits:
            return hits, {}
        model = self._load()
        pairs = [(query, h.article.text) for h in hits]
        scores = model.predict(pairs, show_progress_bar=False)
        raw = {h.article.id: float(s) for h, s in zip(hits, scores)}
        for h in hits:
            h.features["pre_rerank_score"] = round(float(h.score), 5)
        meta = {"spread": 0.0}
        if self.cfg is not None:
            ordered, meta = apply_fusion(
                hits, raw, weight=_weight(self.cfg), fusion=_fusion(self.cfg),
                min_spread=_need_spread(self.cfg), rrf_k=int(getattr(self.cfg.retrieval, "rrf_k", 60)),
            )
        else:  # pragma: no cover  仅在无配置的独立使用时走到
            ordered = sorted(hits, key=lambda h: -raw.get(h.article.id, float("-inf")))
        self.last_meta = meta.copy()
        return ordered[:top_k], meta


class NvidiaReranker:
    """NVIDIA reranking 端点客户端。

    passages 结构为 [{"text": ...}]；多模态场景可追加 `image` 字段（base64 data URL），
    本项目语料是纯文本，不构造 image，但保留该能力供扩展。
    """

    def __init__(self, client: "NvidiaClient", cfg: "Config | None" = None) -> None:
        self.client = client
        self.cfg = cfg
        self.last_meta: dict = {}

    def rerank(self, query: str, hits: list["SearchHit"], top_k: int) -> list["SearchHit"]:
        return self.rerank_with_meta(query, hits, top_k)[0]

    def rerank_with_meta(self, query: str, hits: list["SearchHit"], top_k: int) -> tuple[list["SearchHit"], dict]:
        if not hits:
            return hits, {}
        passages = [{"text": h.article.text} for h in hits]
        # 端点不接受 top_n（实测 400 extra_forbidden），裁剪一律在客户端做
        ranked = self.client.rerank(query, passages) if False else self.client.rerank(query, passages)

        raw: dict[str, float] = {}
        for idx, score in ranked:
            if 0 <= idx < len(hits):
                raw[hits[idx].article.id] = float(score)
        for h in hits:
            h.features["pre_rerank_score"] = round(float(h.score), 5)

        if self.cfg is None:  # pragma: no cover
            ordered = sorted(hits, key=lambda h: -raw.get(h.article.id, float("-inf")))
            meta = {"spread": 0.0}
        else:
            ordered, meta = apply_fusion(
                hits, raw, weight=_weight(self.cfg), fusion=_fusion(self.cfg),
                min_spread=_need_spread(self.cfg), rrf_k=int(getattr(self.cfg.retrieval, "rrf_k", 60)),
            )
        self.last_meta = meta.copy()
        return ordered[:top_k], meta


class OnnxReranker:
    """整批成功后才提交精排结果，失败保留原来的候选顺序与分值。"""

    def __init__(self, model, cfg: "Config"):
        from ..config import ConfigError, _env_number

        # 在实例构建时固定推理量，避免同批查询因环境变化而使用不同的精排深度。
        self.depth = _env_number("CIVIL_QA_ONNX_RERANK_DEPTH", int, 6)
        if not 2 <= self.depth <= 50:
            raise ConfigError("CIVIL_QA_ONNX_RERANK_DEPTH 必须在 2 到 50 之间")
        self.model = model
        self.cfg = cfg
        self.last_meta = {}

    def rerank(self, query, hits, top_k):
        return self.rerank_with_meta(query, hits, top_k)[0]

    def rerank_with_meta(self, query, hits, top_k):
        import math
        from .. import consultation

        if not hits:
            return [], {}
        # CPU 实例只重排固定前缀。保留完整召回池，top_k 仍只影响最终裁剪。
        candidates, tail = hits[:self.depth], hits[self.depth:]
        scores = self.model.score(query, [h.article.text for h in candidates])
        if len(scores) != len(candidates) or not all(math.isfinite(x) for x in scores):
            raise ValueError('精排缺分或得分非法')
        if consultation.expired():
            raise TimeoutError('精排预算已耗尽')
        raw = {h.article.id: float(s) for h, s in zip(candidates, scores)}
        for h in candidates:
            h.features['pre_rerank_score'] = round(float(h.score), 5)
        ordered, meta = apply_fusion(
            candidates, raw, weight=_weight(self.cfg), fusion=_fusion(self.cfg),
            min_spread=_need_spread(self.cfg), rrf_k=self.cfg.retrieval.rrf_k,
        )
        # 混合检索会前置点名法条，证据池还会按 score 排序，须同时保留原分。
        for hit in candidates:
            if hit.source == 'article_no':
                hit.score = self.cfg.retrieval.article_boost
        self.last_meta = meta.copy()
        return (ordered + tail)[:top_k], meta


def build_reranker(cfg: "Config", client: "NvidiaClient | None" = None):
    """按配置返回精排器；不可用时返回 None，检索自动退化为纯融合排序。"""
    if not getattr(cfg.retrieval, "rerank_enabled", False):
        return None
    backend = (getattr(cfg.retrieval, "rerank_backend", "local") or "local").strip().lower()
    if backend == 'onnx':
        from .onnx_local import RANK, bundle_dir, session
        return OnnxReranker(session(bundle_dir(), RANK), cfg)
    if backend == "nvidia":
        if client is None:
            return None
        if not client.available:
            return None
        return NvidiaReranker(client, cfg)
    return CrossEncoderReranker(cfg.retrieval.rerank_model, cfg)
