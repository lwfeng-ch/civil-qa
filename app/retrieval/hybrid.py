"""混合检索：BM25 + 向量 + 元数据先验，经 RRF 融合后按条去重。

三层职责必须分清：
  - 硬过滤（hard filter）：时效状态、法律版本、用户显式条号 —— 错了就是错误答案
  - 软先验（soft prior）  ：编/章路由 —— 只能加权，不能过滤，否则跨编问题召回归零
  - 精排（rerank）        ：cross-encoder 对候选重打分 —— 可选，缺模型时自动跳过

两处历史教训写在这里，避免后来的人再踩：

1. **先验只加分，不惩罚。** 早期实现在编不命中时乘 `1.0 - 0.15*conf`，
   名为「抑制噪声编」，实际是纯负收益：跨编题的正确条文（如离婚分房要物权编）
   被自己的先验压下去，而它本来就该在答案里。

2. **章名比较必须全等，不能用子串/分词包含。**「融资租赁合同」包含「租赁合同」，
   用 contains 会让章先验同时命中两章，等于没加。`chapter_title()` 归一后全等才是对的。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Sequence

from ..config import Config
from ..corpus.parser import Article, load_jsonl
from ..observe import span as obs_span
from .bm25 import BM25Index, article_numbers_in_query
from .expand import RelationIndex, expand_once, settings_from_cfg
from .understanding import QueryIntent

log = logging.getLogger(__name__)

_CHAPTER_PREFIX = re.compile(r"^第[一二三四五六七八九十百千零〇两]+章\s*")


def chapter_title(chapter: str) -> str:
    """「第十五章  融资租赁合同」-> 「融资租赁合同」。

    注意不能用 contains 判断：「融资租赁合同」包含「租赁合同」，
    会让章先验错误地同时命中两章，等于没加。
    """
    return _CHAPTER_PREFIX.sub("", (chapter or "").strip()).strip()


@dataclass
class SearchHit:
    article: Article
    score: float
    source: str  # bm25 | vector | hybrid | article_no
    features: dict = field(default_factory=dict)


class Retriever:
    def __init__(self, cfg: Config, articles: Sequence[Article] | None = None) -> None:
        self.cfg = cfg
        # 降级原因分两类，必须分清，否则「一次抖动永久报降级」：
        #   `_degrade_reason`   —— **当前**不可用的原因（可用时清空），`degraded` 只看它；
        #   `_degrade_history`  —— **历史上**发生过的错误，只用于排障，永不参与判定。
        # 只用单一字典时，一次瞬时失败会让 degraded 永久为 True——而 degraded 又是
        # 「跑批准入」的条件，等于这个防沉默失效的机制自己变成了沉默失效。
        self._degrade_reason: dict[str, str] = {}
        self._degrade_history: dict[str, str] = {}
        self.articles = list(articles) if articles else load_jsonl(cfg.index_path)
        self.by_id = {a.id: a for a in self.articles}
        # **条号不能单独作主键。** 扩语料后是「民法典 + 单行法」多法并存，577 这类条号跨法重号；
        # `{a.article_no: a}` 在 parse 顺序（民法典在前、单行法在后）下留下的是**单行法**那条，后果三级：
        #   1. 显式条号通道（用户问「第577条」）取到别法同号条文；
        #   2. 检索扩展按条号回查串法；
        #   3. 最重的一级在校验层：`verify/anchor.py::check_ref` 先按条号取条文、再比 law_abbr，
        #      真实存在的条文会被判成 not_in_law / law_mismatch —— **误杀正确引用**。
        # 故主键是 `(法简称, 条号)`；`by_no` 保留为**主法（民法典）兼容视图**，
        # 既有调用点不必全改，纯民法典场景行为逐位不变。
        self.law_abbr = (
            str(getattr(getattr(cfg, "corpus", cfg), "law_abbr", "民法典") or "民法典")
            .strip()
            .strip("《》")
        )
        self.by_law_no: dict[tuple[str, int], Article] = {}
        self.by_no: dict[int, Article] = {}
        self._by_no_any: dict[int, list[Article]] = {}
        for a in self.articles:
            abbr = (a.law_abbr or "").strip().strip("《》")
            self.by_law_no[(abbr, a.article_no)] = a
            self._by_no_any.setdefault(a.article_no, []).append(a)
            if abbr == self.law_abbr:
                self.by_no[a.article_no] = a
        self.bm25 = BM25Index(cfg.retrieval.bm25_k1, cfg.retrieval.bm25_b)
        if cfg.bm25_path.exists():
            self.bm25 = BM25Index.load(cfg.bm25_path)
        else:
            self.bm25.build(self.articles)

        # NVIDIA 客户端按需创建：只有启用向量或精排且后端是 nvidia 时才需要 key
        self.nvidia = None
        if self._needs_nvidia(cfg):
            from ..nvidia import NvidiaClient

            self.nvidia = NvidiaClient(cfg.nvidia)

        self.vector = self._init_vector(cfg)
        from .rerank import build_reranker

        self.reranker = build_reranker(cfg, self.nvidia)
        # 外部端点抖动时进入冷却窗口（不是永久熔断）：一次故障只付一次重试代价，
        # 但冷却结束后自动重试，避免「一次 429 让长驻进程此后永不精排」。
        self._rerank_down_until = 0.0
        self._vector_down_until = 0.0
        self.cooldown_s = float(getattr(cfg.retrieval, "degrade_cooldown_s", 60.0) or 60.0)
        # 二跳关联扩展：开关默认关（RetrievalConfig 无该字段时安全回退为 off）。
        # 关闭时**连关系索引都不构建**，`_search` 与改动前逐位等价——可逆性由
        # tests/test_retrieval_expand.py::test_switch_off_never_builds_relations 钉住。
        self._expand = settings_from_cfg(cfg)
        self._relations = RelationIndex(self.articles) if self._expand.enabled else None
        # 构造期没有兜底原因时视为可降级层「已就绪」：具体降级由 _init_vector 写入，
        # 熔断由冷却窗写入，这里不预设，避免把「正常」写成「降级」。

    # ---------------- 初始化辅助 ----------------

    @staticmethod
    def _needs_nvidia(cfg: Config) -> bool:
        vb = (getattr(cfg.retrieval, "vector_backend", "local") or "local").lower()
        rb = (getattr(cfg.retrieval, "rerank_backend", "local") or "local").lower()
        return (cfg.retrieval.vector_enabled and vb == "nvidia") or (
            getattr(cfg.retrieval, "rerank_enabled", False) and rb == "nvidia"
        )

    def _init_vector(self, cfg: Config):
        """向量检索是可选层：初始化失败只能降级，不能拖垮 BM25 主链路。

        每一处 return None 都要记 `_degrade_reason`：降级本身可接受，
        但「为什么降级」不可见会让排障重新回到猜的阶段。
        """
        if not cfg.retrieval.vector_enabled:
            self._degrade_reason["vector"] = "disabled"
            return None
        from .vector import VectorIndex

        backend = (getattr(cfg.retrieval, "vector_backend", "local") or "local").lower()
        if backend == "nvidia" and (self.nvidia is None or not self.nvidia.available):
            self._degrade_reason["vector"] = "missing_api_key"
            log.warning("vector_enabled=true 但缺少 NVIDIA_API_KEY，已跳过向量召回（退化为 BM25-only）")
            return None

        vp = Path(str(cfg.vectors_path).replace(".npy", ".npz"))
        try:
            if vp.exists():
                return VectorIndex.load(
                    vp, cfg.retrieval.vector_model, backend=backend, client=self.nvidia
                )
            if backend == "nvidia":
                # 远程 embedding 按条计费且有速率限制，不在请求路径上现场构建 1260 条
                self._degrade_reason["vector"] = "index_missing"
                log.warning("向量索引不存在，已跳过向量召回；请先执行 python -m app.cli ingest")
                return None
            return VectorIndex(cfg.retrieval.vector_model, backend=backend).build(self.articles)
        except Exception as e:  # noqa: BLE001
            self._degrade_reason["vector"] = f"init_failed: {type(e).__name__}"
            log.warning("向量检索初始化失败，已退化为 BM25-only：%s", e)
            return None

    # ---------------- 对外接口 ----------------

    def search(
        self,
        query: str,
        top_k: int | None = None,
        intent: QueryIntent | None = None,
        use_domain_prior: bool = True,
        question: str | None = None,
    ) -> list[SearchHit]:
        """检索一层，并在观测层留一条 span（召回明细是排障最常看的东西）。"""
        with obs_span(
            "retrieval.search",
            type="retrieval",
            request={
                "query": query,
                "top_k": top_k or self.cfg.retrieval.top_k,
                "intent": intent.to_dict() if intent is not None else None,
                "domain_prior": use_domain_prior,
            },
        ) as sp:
            hits = self._search(query, top_k, intent, use_domain_prior, question)
            sp.finish(
                response={
                    "count": len(hits),
                    "hits": [
                        {
                            "rank": i + 1,
                            "id": h.article.id,
                            "score": round(h.score, 5),
                            "source": h.source,
                            "features": h.features,
                        }
                        for i, h in enumerate(hits)
                    ],
                }
            )
            return hits

    def _search(
        self,
        query: str,
        top_k: int | None = None,
        intent: QueryIntent | None = None,
        use_domain_prior: bool = True,
        question: str | None = None,
    ) -> list[SearchHit]:
        top_k = top_k or self.cfg.retrieval.top_k
        allowed = self._hard_filter(intent)
        k = self.cfg.retrieval.rrf_k
        # 候选池深度必须**与 top_k 解耦**，否则同一个 query 在不同 top_k 下会给出不同前缀：
        # 池子大小决定送进精排的候选集，而精排做 min-max 归一化，归一区间随之漂移，
        # 融合分整体搬家、相对顺序改变。实测 26 题里 22 题存在这种前缀不一致，
        # 它会让 R@k 变成不可比的量，消融实验据此得出的差异全是伪差异。
        # 解耦必须**贯穿整条链**，只改其中一处没用：
        #   每路召回深度 → 融合候选池 → 精排候选集 → 精排返回条数，
        # 四处都以同一个 pool 为基准，top_k 只在最后 `hits[:top_k]` 处生效。
        cap = int(getattr(self.cfg.retrieval, "rerank_candidates", 30) or 30)
        pool = max(cap, top_k)
        depth = pool * max(1, int(getattr(self.cfg.retrieval, "recall_depth", 3) or 3))

        fused: dict[str, float] = {}
        sources: dict[str, set[str]] = {}
        ranks: dict[str, dict] = {}

        lexical = self.bm25.search(query, top_k=depth, allowed=allowed)
        for rank, (doc_id, s) in enumerate(lexical, start=1):
            fused[doc_id] = fused.get(doc_id, 0.0) + 1.0 / (k + rank)
            sources.setdefault(doc_id, set()).add("bm25")
            ranks.setdefault(doc_id, {})["bm25_rank"] = rank
            ranks[doc_id]["bm25"] = round(s, 4)

        if self.vector is not None and time.time() >= self._vector_down_until:
            try:
                vec = self.vector.search(query, top_k=depth)
                # 成功即清除「当前不可用」的原因，否则一次瞬时抖动会让 degraded 永久为 True。
                # 「历史上出过错」单独留在 _degrade_history，供排障，不参与任何判定。
                self._degrade_reason.pop("vector", None)
            except Exception as e:  # noqa: BLE001
                # 向量是可选层：端点抖动时本轮退回纯词法，不能让整次问答失败
                self._vector_down_until = time.time() + self.cooldown_s
                reason = f"search_failed: {type(e).__name__}"
                self._degrade_reason["vector"] = reason
                self._degrade_history["vector"] = f"{reason} @ {time.strftime('%H:%M:%S')}"
                log.warning(
                    "向量检索失败，%.0fs 内跳过向量层（仅用词法）：%s", self.cooldown_s, e
                )
                vec = []
            for rank, (doc_id, s) in enumerate(vec, start=1):
                if doc_id not in self.by_id:
                    continue
                fused[doc_id] = fused.get(doc_id, 0.0) + 1.0 / (k + rank)
                sources.setdefault(doc_id, set()).add("vector")
                ranks.setdefault(doc_id, {})["vector_rank"] = rank
                ranks[doc_id]["vector"] = round(s, 4)

        # 显式条号通道：用户/模型点名「第X条」，该条必须进候选并置顶
        explicit: list[SearchHit] = []
        for no in sorted(set(article_numbers_in_query(query)) | set(intent.explicit_articles if intent else [])):
            art = self.article_by_no(no)
            if art is not None:
                explicit.append(
                    SearchHit(art, self.cfg.retrieval.article_boost, "article_no", {"explicit": no})
                )

        weighted = {
            doc_id: score * self._prior(self.by_id.get(doc_id), intent, use_domain_prior)
            for doc_id, score in fused.items()
        }
        ranked = sorted(weighted.items(), key=lambda x: x[1], reverse=True)

        hits: list[SearchHit] = explicit[:]
        seen = {h.article.id for h in hits}
        for doc_id, score in ranked:
            if doc_id in seen:
                continue
            art = self.by_id.get(doc_id)
            if art is None:
                continue
            hits.append(
                SearchHit(
                    art,
                    score,
                    "+".join(sorted(sources.get(doc_id, {"hybrid"}))),
                    {
                        # `rrf` 存**未经先验的原始 RRF 分**（可复现、可对照）；
                        # `fused` 存**先验加权后**的融合分，它是精排第二阶段的基准。
                        # 只存 rrf 会让先验在精排阶段被整体丢弃——见下方精排分支的注释。
                        "rrf": round(fused[doc_id], 5),
                        "fused": round(score, 5),
                        "prior": round(self._prior(art, intent, use_domain_prior), 3),
                        **ranks.get(doc_id, {}),
                    },
                )
            )
            seen.add(doc_id)
            if len(hits) >= pool:
                break

        # ---- 二跳关联扩展：只往池尾追加，绝不动一跳的排序（开关关时 extra 恒为 0） ----
        extra = self._inject_expansion(hits, pool) if self._relations is not None else 0

        # 是否进入精排**不能由 top_k 决定**：`len(hits) > top_k` 会让同一个 query
        # 在 top_k=10 时走精排、在 top_k=30 时跳过，前缀因此分裂（实测 30/30 题不一致）。
        # 进入条件只用承载候选通道的 pool：候选池本身够不够多是唯一真实的边界。
        # 精排对全池重新打分、返回全序，最终才 `hits[:top_k]`——这才是「top_k 只影响截断」。
        if self.reranker is not None and len(hits) >= pool and time.time() >= self._rerank_down_until:
            # 送精排的候选数恒为 pool（不随 top_k 变化），保证归一化基准稳定。
            # 返回条数也恒为 len(cand)：精排必须交回**整个候选集**的全序，
            # 若按 top_k 截断，top_k=10 与 30 拿到的尾段不同，前缀又会被截断差异带偏。
            cand = hits[: max(pool, top_k + len(explicit)) + extra]
            want = len(cand)
            try:
                reranked = self.reranker.rerank(query, cand, want)
                if explicit:
                    # 显式条号是用户的明确请求：始终前置，且保留 article_boost 原分。
                    # 旧实现让精排覆盖全部候选，577 这类被点名的条会被 logit 挤出结果。
                    keep = {e.article.id for e in explicit}
                    merged = list(explicit)
                    merged += [h for h in reranked if h.article.id not in keep]
                    # 精排未返回的候选（低 spread 跳过 / 服务端只回部分）按原 RRF 序补齐。
                    # 补齐上限用 pool 而不是 top_k，保证候选集大小与 top_k 无关。
                    seen = {h.article.id for h in merged}
                    merged += [h for h in cand if h.article.id not in seen][
                        : max(0, pool + extra - len(merged))
                    ]
                    hits = merged
                else:
                    # 精排跳过时 rerank() 原样返回候选（顺序仍是 RRF），候选集不会因此缩小
                    hits = reranked
                if self.reranker is not None:
                    meta = getattr(self.reranker, "last_meta", {}) or {}
                    if meta.get("rerank_skipped") == "low_spread":
                        self._degrade_reason["rerank"] = "low_spread"
                    else:
                        self._degrade_reason.pop("rerank", None)
            except Exception as e:  # noqa: BLE001
                self._rerank_down_until = time.time() + self.cooldown_s
                reason = f"failed: {type(e).__name__}"
                self._degrade_reason["rerank"] = reason
                self._degrade_history["rerank"] = f"{reason} @ {time.strftime('%H:%M:%S')}"
                log.warning(
                    "NVIDIA 精排失败，%.0fs 内退回融合排序：%s", self.cooldown_s, e
                )
        elif self.reranker is not None:
            # 精排被跳过时也要记原因：候选不足、冷却窗、判别力不足三种
            if time.time() < self._rerank_down_until:
                self._degrade_reason["rerank"] = "cooldown"
            elif len(hits) <= top_k:
                self._degrade_reason["rerank"] = "too_few_candidates"

        # ---- 适用性重排信号（默认关）：必须发生在 `hits[:top_k]` 截断**之前** ----
        # 作用边界（不得夸大，写在这里防止后来者误读）：它只改变「哪些条文活到 top_k
        # 之内」，**不改变模型看到的展示顺序**——`engine._observation()` 与
        # `EvidencePool.render_all()` 都按 `evidence.score` 重新排序。所以本信号的收益
        # 只能体现为「应适用条文进入了 top_k」，不会体现为「排序更好看」。
        #
        # 三条不许越界：
        #   ① 默认关：开关关时下面整段不执行，返回值逐位等于改动前；
        #   ② 只重排不删除：`apply_rerank` 保证长度与元素集合不变（证据不足≠不适用）；
        #   ③ 显式条号始终前置：用户/模型点名的条目不参与重排，不被挤出结果。
        #
        # 为什么 `question` 必须是**原始问题**而不是子查询：适用性事实（年龄→行为能力、
        # 主体身份）只能从原始问题抽——子查询里通常没有「5 岁女儿」，只看子查询会让
        # facts 恒为空，整条信号形同虚设。
        if question:
            from ..applicability import rerank as _applicability

            if _applicability.switch_on():
                keep = {e.article.id for e in explicit}
                pinned = [h for h in hits if h.article.id in keep]
                rest = [h for h in hits if h.article.id not in keep]
                ordered = _applicability.apply_rerank(
                    question,
                    [(h.article.id, h.article.text) for h in rest],
                    enabled=True,
                )
                by_id = {h.article.id: h for h in rest}
                hits = pinned + [by_id[i] for i, _ in ordered if i in by_id]
        return hits[:top_k]

    # ---------------- 二跳关联扩展 ----------------

    def _inject_expansion(self, hits: list[SearchHit], pool: int) -> int:
        """把二跳关联条追加到候选池尾部，返回追加条数。

        三条不可动摇的顺序要求：
          1. **只在 `hits[:pool]` 截断之后追加**，否则扩展条会把真一跳结果挤出候选池，
             那是纯负收益（用推测覆盖证据）；
          2. **只追加、不删除、不降权**任何一跳结果，扩展的目标是「补齐没进池的关联条」；
          3. 追加条数受 `expand.max_extra` 硬上限，`exclude` 掉已在池内的条，避免重复投喂。

        返回的 `extra` 会一并进入精排候选集上限（`pool + extra`），因此**与 top_k 无关**，
        前缀一致性守卫 `search(q,10) == search(q,30)[:10]` 不受影响。
        """
        if not hits or self._expand.max_extra <= 0:
            return 0
        exp = expand_once(
            hits,
            self._relations,
            self._expand_lexical,
            self.by_id,
            self._expand,
            exclude={(h.article.law_abbr.strip().strip("《》"), h.article.article_no) for h in hits},
        )
        added = 0
        for e in exp:
            hits.append(
                SearchHit(
                    e.article,
                    e.score,
                    "expand",
                    {
                        "expand_reasons": list(e.reasons),
                        "expand_seeds": list(e.from_seeds),
                    },
                )
            )
            added += 1
        return added

    def _expand_lexical(self, text: str, k: int) -> list[tuple[str, float]]:
        """以种子条文全文再走一次 BM25 —— 这才是「二跳」：按**条文**检索，
        而不是按提问检索，因此能捞回提问字面里根本没出现的同域条文。"""
        return self.bm25.search(text, top_k=k)

    @property
    def health(self) -> dict:
        """检索层健康快照：写进轨迹，才能解释「这次为什么没走向量/精排」。

        除了布尔值还必须给原因：`vector_active=False` 本身不说明任何事，
        「缺 key」「索引缺失」「端点抖动进冷却」三种降级对排障的含义完全不同。

        **`*_reason` 只表示「此刻不可用的原因」，`*_last_error` 是历史留痕。**
        两者必须分开：只用 reason 记录历史时，一次瞬时抖动会让 `degraded` 永久为 True，
        而 `degraded` 又是跑批准入条件——那个用来防沉默失效的机制会自己变成沉默失效
        （已恢复的层一直被报降级，准入永久阻塞，排障被引向错误方向）。
        """
        now = time.time()
        v_reason = self._degrade_reason.get("vector")
        if v_reason is None and self.vector is not None and now < self._vector_down_until:
            v_reason = "cooldown"
        if v_reason is None and self.vector is None:
            v_reason = "disabled"
        r_reason = self._degrade_reason.get("rerank")
        if r_reason is None and self.reranker is not None and now < self._rerank_down_until:
            r_reason = "cooldown"
        if r_reason is None and self.reranker is None:
            r_reason = "disabled"
        # `degraded` 只表示「本该可用但此刻不可用」，**不含 disabled**：
        # disabled 是配置选择（离线跑批、压测刻意关掉），把它算进降级会让
        # 「degraded=true 就终止跑批」这条准入在离线环境下永久误触发。
        # 真正要告警的是「配置说该开，但它挂了」——那才是沉默失效。
        v_bad = v_reason is not None and v_reason != "disabled"
        r_bad = r_reason is not None and r_reason != "disabled" and r_reason != "too_few_candidates"
        return {
            "vector_enabled": self.vector is not None,
            "vector_active": self.vector is not None and now >= self._vector_down_until,
            "vector_reason": v_reason,
            # 历史留痕：只用于排障，**不参与 degraded 判定**
            "vector_last_error": self._degrade_history.get("vector"),
            "rerank_active": self.reranker is not None and now >= self._rerank_down_until,
            "rerank_reason": r_reason,
            "rerank_last_error": self._degrade_history.get("rerank"),
            "vector_backend": (getattr(self.cfg.retrieval, "vector_backend", "") or ""),
            "rerank_backend": (getattr(self.cfg.retrieval, "rerank_backend", "") or ""),
            # 索引 meta 是「索引与配置是否同源」的唯一证据：换模型未重建索引时靠它发现
            "index_meta": self._index_meta(),
            # 只按「此刻」判定：recovered 的层不能继续算降级
            "degraded": v_bad or r_bad,
        }

    def _index_meta(self) -> dict:
        """读向量索引里记录的模型与后端；缺失时返回空，不抛异常。"""
        vp = Path(str(self.cfg.vectors_path).replace(".npy", ".npz"))
        if not vp.exists():
            return {"exists": False}
        try:
            import numpy as np

            data = np.load(vp, allow_pickle=True)
            meta = list(data["meta"]) if "meta" in data.files else []
            return {
                "exists": True,
                "model": meta[0] if len(meta) > 0 else "",
                "backend": meta[1] if len(meta) > 1 else "",
                "configured_model": (getattr(self.cfg.retrieval, "vector_model", "") or ""),
                "configured_backend": (getattr(self.cfg.retrieval, "vector_backend", "") or ""),
            }
        except Exception as e:  # noqa: BLE001 元信息读不出来不影响检索本身
            return {"exists": True, "error": type(e).__name__}

    def get(self, article_id: str) -> Article | None:
        return self.by_id.get(article_id)

    def article_by_no(self, no: int, law_abbr: str | None = None) -> Article | None:
        """按条号取条文：先按 (法, 条号) 精确取，命中不了才在条号唯一时回退。

        多法同号时**不回退**：宁可返回 None（该条号在本语料无法唯一确定）也不串法。
        显式条号通道与 `exists()` 都走这里，避免「先按条号取、再比法名」那种必然误判的写法。
        """
        if law_abbr is not None:
            return self.by_law_no.get((law_abbr.strip().strip("《》"), no))
        art = self.by_law_no.get((self.law_abbr, no))
        if art is not None:
            return art
        cands = self._by_no_any.get(no) or []
        return cands[0] if len(cands) == 1 else None

    def exists(self, law_abbr: str, no: int) -> bool:
        """该法该条号是否存在。改按二元主键判定：旧写法「按条号取到 + 比法名」在多法同号语料上必然误判。"""
        return (law_abbr.strip().strip("《》"), no) in self.by_law_no

    def laws_of_no(self, no: int) -> list[str]:
        """该条号在现行语料里出现于哪几部法（法简称，去重保序）。

        给校验层用：`by_no` 只是主法兼容视图，多法语料里它只含民法典，
        拿它反查「这条号实际属于哪部法」必然得出错误答案。
        """
        seen: list[str] = []
        for art in self._by_no_any.get(no) or []:
            abbr = (art.law_abbr or "").strip().strip("《》")
            if abbr and abbr not in seen:
                seen.append(abbr)
        return seen

    def law_of_no(self, no: int) -> str | None:
        """该条号唯一归属的法简称；多法同号一律返回 None（不猜、不串法）。"""
        laws = self.laws_of_no(no)
        return laws[0] if len(laws) == 1 else None

    # ---------------- 内部 ----------------

    def _hard_filter(self, intent: QueryIntent | None) -> set[str] | None:
        """只做「错了就必错」的过滤。当前语料单一法律，主要是时效状态。"""
        statuses = {a.status for a in self.articles}
        if statuses == {"现行有效"}:
            return None
        return {a.id for a in self.articles if a.status == "现行有效"}

    def _prior(self, art: Article | None, intent: QueryIntent | None, enabled: bool) -> float:
        """编先验 + 章先验，只加分、不惩罚。

        **惩罚是纯负收益**：旧实现给非 top_domain 的条文乘 `1.0 - 0.15*conf`，
        本意是压噪声编，实际会把跨编题的正确条文（离婚分房要物权编、一房二卖要物权编）
        一起压下去。正确条文本来就该在答案里，先验没有理由让它更差。

        章先验比编先验精确得多：同一编内「租赁合同」与「融资租赁合同」共用大量措辞，
        只按编加权推不开这两章。倍数由 `retrieval.chapter_prior_boost` 配置。

        章命中判定必须用 `chapter_title()` 归一后全等：「融资租赁合同」包含「租赁合同」，
        用子串包含会让两章同时命中，等于把先验做成常数。

        **倍数取 1.3，但这不是"最优值"，是"风险受控的默认值"。**
        30 题分层实测（健康态、精排融合后）：1.0→R@10 0.7596 / MRR 0.7641；
        1.3→0.8429 / 0.8077；1.7→0.8590 / 0.8141；2.0→0.8590 / 0.8397。
        即小样本上「越大越好」。但本项目已有一次明确先例：押金单题最优 boost=1.6 时，
        全局 R@10 反而从 0.4103 掉到 0.3910 —— 单题最优是噪声拟合。
        所以 1.3 的定位是保守默认，不是实测最优；要改必须先拿到全量 88 题交叉验证数字
        （脚本 `reports/_tmp/full_sweep2.py`，带 n_degraded 健康门控）。
        截至 2026-11-07 该全量验证因端点抖动全部 DISCARD，尚未取得可用数据。
        """
        if art is None or intent is None or not enabled:
            return 1.0
        w = 1.0
        dom_boost = float(getattr(self.cfg.retrieval, "domain_prior_boost", 1.15) or 1.0)
        chap_boost = float(getattr(self.cfg.retrieval, "chapter_prior_boost", 1.3) or 1.0)
        cap = float(getattr(self.cfg.retrieval, "prior_cap", 1.6) or 1.6)
        if intent.domains and art.part == intent.top_domain:
            w = 1.0 + (dom_boost - 1.0) * intent.confidence
        title = chapter_title(art.chapter)
        if intent.chapters and title in intent.chapters:
            # 章命中按**强弱**给不同倍数，不能让所有命中章都拿满额：
            # 词表扩张后一道题常同时命中 2–3 章（T07=保证合同+借款合同，
            # T03=租赁合同+离婚+遗嘱），若都乘 1.3，先验就退化成常数，
            # 覆盖率提上去了、召回却纹丝不动，原因正是这里。
            # 主章拿满额，陪衬章按 strength 比例衰减，且最低保留 1.0（不加也不罚）。
            strength = intent.chapter_strength(title) if hasattr(intent, "chapter_strength") else 1.0
            boost = 1.0 + (chap_boost - 1.0) * max(0.0, min(1.0, strength))
            w = min(cap, w * boost)
        return w

    def diagnose(self, query: str, intent: QueryIntent | None = None) -> dict:
        """检索诊断：把「为什么召回它」摊开，用于调参与答辩演示。"""
        if intent is None:
            from .understanding import analyze

            intent = analyze(query)
        hits = self.search(query, top_k=self.cfg.retrieval.top_k * 2, intent=intent)
        return {
            "query": query,
            "intent": intent.to_dict() if intent else None,
            "hits": [
                {
                    "rank": i + 1,
                    "id": h.article.id,
                    "score": round(h.score, 5),
                    "source": h.source,
                    "part": h.article.part,
                    "chapter": h.article.chapter,
                    "features": h.features,
                }
                for i, h in enumerate(hits)
            ],
        }
