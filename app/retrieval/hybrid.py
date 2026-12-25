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

3. **章信号只能"再开一路"，不能"改判原有那一跳"。** 见下节「章信号复召回」。
"""
from __future__ import annotations

import logging
import math
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from .. import consultation
from ..config import Config
from ..corpus.parser import Article, load_jsonl
from ..observe import span as obs_span
from .bm25 import BM25Index, article_numbers_in_query, tokenize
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


# ---------------- 章信号复召回（CIVIL_QA_CHAPTER_RECALL，默认关） ----------------
#
# 为什么需要它
# ------------
# `understanding.analyze()` 早就算出了 `intent.chapters`（T25 正确给出「诉讼时效」），
# 但检索阶段**只用它做乘法先验**，从不拿它去"再找一次"。口语题的死穴正在这里：
#
#   T25「我1998年借出去的钱，去年才起诉要，对方说超过20年最长保护期了」
#     analyze()  -> chapters=['诉讼时效']  正确
#     BM25 top10 -> [22(著作权), 21, 146(保险法), 54, 31, 45, 123(民诉), 65, 280, 66]
#     gold       -> 第188条 89 名 / 第192条 >300 / 第195条 >300
#
# 而把同一批字换成章内说法（「诉讼时效 六个月 中断 届满 抗辩」）后 gold 立刻 1/2/3 名。
# 即：**召回失败不是检索器不行，是"章"这条已知信号没接进召回路**。
#
# 四条设计红线（违反即负收益）
# --------------------------
# 1. **只加分，不过滤、不惩罚。** 章通道的结果只往 `fused` 里**加** RRF 贡献，
#    从不删除、也不给任何候选打折。第 1 条教训（编章先验做成乘法惩罚）就是前车之鉴。
# 2. **走现有 RRF，不做字符串拼接。** 第二路与第一路权重相同（1.0），
#    在同一个 `fused` 账本里按 `1/(k+rank)` 累加，排名语义与向量/BM25 融合完全一致。
# 3. **默认关。** 未设 `CIVIL_QA_CHAPTER_RECALL` 真值时，`_search` 里连这个函数都不调用，
#    返回值逐位等于改动前（`tests/test_chapter_recall.py` 钉住）。
# 4. **两道门控只做"要不要追加"，不做"要不要扣分"。**
#    - 覆盖门控：主章在候选池里已有 ≥`min_cover` 条时不触发（已经召回到了，不必再推）；
#    - 置信门控：主章原始命中分 < `min_strength` 时不触发。理由见下方 `_chapter_terms`。
#
# 为什么第二路查询是「章名 + 章内术语」而**不带原句**
# --------------------------------------------------
# 实测（88 题、同一 Retriever、只改第二路查询形态）：
#     原句+章名+术语  R@10 0.4059→0.5470  但 T91/T06 等「主章识别偏」的题有下降
#     只给 章名+术语  R@10 0.4059→0.5460  且**零回归**
# 原因：把口语原句一起带进来，BM25 会继续按口语词的分布排序，等于把第一路重算一遍；
# 只给章内术语才能拿到"纯章内分布"这一真正独立的一路信号。
#
# 为什么章内术语来自**语料**而不是 `CHAPTER_HINTS`
# ----------------------------------------------
# `CHAPTER_HINTS` 是给先验打分用的「用户会怎么说」词表，对诉讼时效只有
# `["诉讼时效", "时效", "20年", "三年", "超过20年"]` —— 缺「中断」「届满」「抗辩」，
# 恰好是 T25 的 gold（192 讲抗辩、195 讲中断）赖以命中的词。
# 补词表又会动另一个模块（且治标）；语料本身就是词表的超集，用「章内 tf 高 × 全局 df 低」
# 取谱签名，零配置、确定性、随语料自动更新。**不改 `CHAPTER_HINTS` 任何内容。**
CHAPTER_RECALL_ENV = "CIVIL_QA_CHAPTER_RECALL"
_CHAPTER_TRUTHY = frozenset({"1", "true", "yes", "on"})


def chapter_recall_on(env=None) -> bool:
    """章信号复召回开关。默认 False（未设真值即关，`_search` 行为逐位不变）。"""
    if env is None:
        env = os.environ
    return str(env.get(CHAPTER_RECALL_ENV, "")).strip().lower() in _CHAPTER_TRUTHY


@dataclass(frozen=True)
class ChapterRecallSettings:
    """章信号复召回参数。默认值来自 88 题全量扫描（`reports/_tmp/chapter_sig_sweep.py`）。

    选参过程（88 题、离线、只开本章通道）：
        df_cap  章内词 DF 上限（占语料比例）
        terms   签名词数
        weight  RRF 权重

    **df_cap 是整个通道的成败关键**，不是普通调参：
      - 0.5（"全局至多一半文档出现"）太松，会把「合同/责任/承担/约定」这类
        全法典通用词收进签名，第二路于是把整个合同编一起往上推，
        T07（主章=保证合同，gold 686/687/692/693）的 gold 被挤出 top10 —— **必降**；
      - 0.05（只收"该章特征词"）时签名词变成「保证/债权人/债务人」这类真正的章标记，
        T07 不再下降，T25 仍能 3/3 进 top10。

    最终选定 df_cap=0.05 / terms=6 / idf 加权 / weight=1.0 / min_cover=2：
        R@5 0.2979→0.4138 / R@10 0.4059→0.5555 / full_cover@10 0.1705→0.2955
        逐题：**19 题上升、0 题下降**；对照题（T25/T34/T22/T53/T49/T55/T07/T46/T03）
        全部不降（T25 0→1.0，T46 0→1.0，T22 0→0.667，T53 0.5→1.0，其余持平）。
    对照参考：terms=12/df=0.1 的 R@10 更高（0.5551→同量级）但下降题数翻倍，
    本项目的既定口径是「宁少涨、不误伤」，故取更稳的一档。
    """

    enabled: bool = False
    min_strength: float = 1.05   # 主章原始命中分下限（2 字泛词触发恰为 1.0，识别不可靠）
    min_cover: int = 2           # 固定窗口（cfg.retrieval.top_k）内主章已有 ≥N 条则不再追加
    top_terms: int = 6           # 章内谱签名取前 N 个词
    df_cap: float = 0.05         # 章内词的 DF 上限（占语料比例）；超过即视为通用词丢弃
    weight: float = 1.0          # 章通道在 RRF 里的权重（1.0 = 与 BM25 主路等权）
    head: int = 0                # 仅合并预排前 N 名可获章加分，0 沿用整路召回

    def describe(self) -> dict:
        settings = {
            "enabled": self.enabled,
            "min_strength": self.min_strength,
            "min_cover": self.min_cover,
            "top_terms": self.top_terms,
            "df_cap": self.df_cap,
            "weight": self.weight,
        }
        if self.head:
            settings["head"] = self.head
        return settings


def _as_float(value: object, default: float, lo: float, hi: float) -> float:
    try:
        x = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if x != x:  # NaN
        return default
    return max(lo, min(hi, x))


def _as_int(value: object, default: int, lo: int, hi: int | None = None) -> int:
    try:
        n = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n) if hi is not None else n)


def chapter_recall_settings(cfg: object | None = None) -> ChapterRecallSettings:
    """读开关与参数：**环境变量优先**，其余走 `cfg.retrieval` 安全回退。

    与 `expand.settings_from_cfg` 同一套约定（不写 config.yaml、实验期用 env 对照），
    这样「开关关」可以被测试以纯环境变量方式钉住，不必改配置文件。
    """
    r = getattr(cfg, "retrieval", cfg) if cfg is not None else None
    enabled = False
    ms, mc, tt, dc, w = 1.05, 2, 6, 0.05, 1.0
    if r is not None:
        enabled = bool(getattr(r, "chapter_recall_enabled", False))
        ms = _as_float(getattr(r, "chapter_recall_min_strength", 1.05), 1.05, 0.0, 10.0)
        mc = _as_int(getattr(r, "chapter_recall_min_cover", 2), 2, 0, 50)
        tt = _as_int(getattr(r, "chapter_recall_terms", 6), 6, 1, 30)
        dc = _as_float(getattr(r, "chapter_recall_df_cap", 0.05), 0.05, 0.001, 1.0)
        w = _as_float(getattr(r, "chapter_recall_weight", 1.0), 1.0, 0.0, 5.0)
    env = os.getenv(CHAPTER_RECALL_ENV)
    if env is not None:
        enabled = str(env).strip().lower() in _CHAPTER_TRUTHY
    env_ms = os.getenv("CIVIL_QA_CHAPTER_RECALL_MIN_STRENGTH")
    if env_ms is not None:
        ms = _as_float(env_ms, ms, 0.0, 10.0)
    env_mc = os.getenv("CIVIL_QA_CHAPTER_RECALL_MIN_COVER")
    if env_mc is not None:
        mc = _as_int(env_mc, mc, 0, 50)
    env_w = os.getenv("CIVIL_QA_CHAPTER_RECALL_WEIGHT")
    if env_w is not None:
        w = _as_float(env_w, w, 0.0, 5.0)
    head = _as_int(os.getenv("CIVIL_QA_CHAPTER_RECALL_HEAD", "0"), 0, 0) if enabled else 0
    return ChapterRecallSettings(
        enabled=enabled, min_strength=ms, min_cover=mc, top_terms=tt, df_cap=dc, weight=w, head=head
    )


_CHAPTER_ORDINAL = re.compile(r"第[一二三四五六七八九十百千零〇两0-9]+[章编节部条]")


def _norm_chapter_key(name: str) -> str:
    """章名归一：去掉全角/半角空白。民法典章名里有 `\\u2002`（半角 EN SPACE），
    直接比较「肖 像 权」与「肖像权」会不等，章索引就形同虚设。"""
    return re.sub(r"\s+", "", name or "")


def build_chapter_signatures(
    articles: Sequence[Article], bm25: BM25Index, top_terms: int = 6, df_cap: float = 0.05
) -> dict[str, list[str]]:
    """章名（归一） -> 该章谱签名词：章内 tf 高、全局 df 低的实词，最多 `top_terms` 个。

    为什么是「tf × idf」而不是「tf」：只按章内词频会取到「本章」「的规定」这类
    章章都有的虚词，等于把第二路退化成常数；乘全局 idf 才能留下真正标识该章的术语。

    **`df_cap` 必须收紧到 0.05 量级，这是实测决定的，不是随手取值**：
    「合同」「责任」「承担」「约定」这类词 df 在 0.10–0.21，几乎每章都有；
    一旦收进签名，第二路召唤回来的就不止"这一章"，而是整个合同编，
    主章识别略偏的题（T07 主章=保证合同）会被自己的通道挤出正确答案。
    收紧到 0.05 后签名变成「保证/债权人/债务人」这类真正的章标记，回归消失。

    过滤项都是实测噪声：二元组标记（`#xx`）、条/章序号（`第九章`）、纯数字。
    """
    groups: dict[str, list[Article]] = {}
    for a in articles:
        groups.setdefault(_norm_chapter_key(chapter_title(a.chapter)), []).append(a)
    n_docs = len(articles) or 1
    df_limit = max(1, int(n_docs * max(0.0, min(1.0, df_cap))))
    out: dict[str, list[str]] = {}
    for key, members in groups.items():
        tf: dict[str, int] = {}
        for a in members:
            for w in set(tokenize(a.text + " " + a.chapter)):
                tf[w] = tf.get(w, 0) + 1
        scored: list[tuple[float, str]] = []
        for w, f in tf.items():
            df = bm25.df.get(w, 0)
            if df <= 0 or df > df_limit:
                continue
            if w.startswith("#") or _CHAPTER_ORDINAL.search(w):
                continue
            if w.isdigit() or any(c.isdigit() for c in w) or not (2 <= len(w) <= 6):
                continue
            idf = math.log(1 + (n_docs - df + 0.5) / (df + 0.5))
            scored.append((f / max(len(members), 1) * idf, w))
        scored.sort(key=lambda x: (-x[0], x[1]))
        out[key] = [w for _, w in scored[:top_terms]]
    return out


@dataclass
class SearchHit:
    article: Article
    score: float
    source: str  # bm25 | vector | hybrid | article_no
    features: dict = field(default_factory=dict)


def _record_method(instance, plain, detailed):
    """Respect an instance or subclass overriding only the list-returning API."""
    for owner in (instance, *type(instance).__mro__):
        namespace = getattr(owner, "__dict__", {})
        if detailed in namespace:
            return getattr(instance, detailed)
        if plain in namespace:
            break
    return None


def search_recorded(retriever, *args, **kwargs) -> tuple[list[SearchHit], dict]:
    """Run once, copying only safe execution facts into the search event."""
    search = _record_method(retriever, "search", "search_with_record")
    if not callable(search):
        return retriever.search(*args, **kwargs), {}
    hits, record = search(*args, **kwargs)
    if not isinstance(record, dict):
        return hits, {}
    snapshot = {}
    layers = record.get("recall_layers")
    if isinstance(layers, (list, tuple)):
        allowed = ("bm25", "vector", "chapter", "article_no", "expand")
        snapshot["recall_layers"] = [layer for layer in allowed if layer in layers]
    for key in ("vector_active", "rerank_active", "rerank_attempted", "degraded"):
        if isinstance(record.get(key), bool) or (key == "degraded" and key in record and record[key] is None):
            snapshot[key] = record[key]
    for key in ("vector_reason", "rerank_reason"):
        if key in record and record[key] in (
            None, "disabled", "missing_api_key", "index_missing", "init_failed", "search_failed", "failed",
            "cooldown", "deadline_exceeded", "too_few_candidates", "low_spread", "no_scores", "unknown",
        ):
            snapshot[key] = record[key]
    return hits, snapshot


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
        self.reranker = self._init_reranker(cfg)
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
        # 章信号复召回：开关默认关。关闭时**连章谱签名都不构建**（与 expand 同一纪律），
        # `_search` 与改动前逐位等价——由 tests/test_chapter_recall.py 钉住。
        self._chapter_recall = chapter_recall_settings(cfg)
        self._chapter_sig: dict[str, list[str]] | None = None
        self._chapter_ids: dict[str, set[str]] | None = None
        if self._chapter_recall.enabled:
            self._build_chapter_index()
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

    def _init_reranker(self, cfg: Config):
        from .rerank import build_reranker

        try:
            return build_reranker(cfg, self.nvidia)
        except Exception as exc:
            if cfg.retrieval.rerank_backend != 'onnx':
                raise
            if isinstance(exc, TimeoutError):
                self._degrade_reason['rerank'] = 'deadline_exceeded'
                return None
            self._degrade_reason['rerank'] = f'init_failed: {type(exc).__name__}'
            log.warning('本地精排初始化失败，保留基础排序：%s', exc)
            return None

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
            if backend == 'onnx':
                from .onnx_local import bundle_dir, open_vector
                if not (bundle_dir() / 'index.json').is_file() or not (bundle_dir() / 'vectors.npy').is_file():
                    self._degrade_reason['vector'] = 'index_missing'
                    return None
                return open_vector(self.articles)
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
            if backend == 'onnx' and isinstance(e, TimeoutError):
                self._degrade_reason['vector'] = 'deadline_exceeded'
                return None
            self._degrade_reason["vector"] = f"init_failed: {type(e).__name__}"
            log.warning("向量检索初始化失败，已退化为 BM25-only：%s", e)
            return None

    # ---------------- 章信号复召回内部 ----------------

    def _build_chapter_index(self) -> None:
        """构建「章名 -> 谱签名词」「章名 -> 该章条文 id」。只在开关打开时调用一次。

        `_chapter_ids` 只用于**判断覆盖**与可读性，不参与任何过滤——
        红线是"不许硬过滤"，这里刻意不把它交给 `bm25.search(allowed=...)`。
        """
        self._chapter_sig = build_chapter_signatures(
            self.articles, self.bm25, self._chapter_recall.top_terms,
            self._chapter_recall.df_cap,
        )
        ids: dict[str, set[str]] = {}
        for a in self.articles:
            ids.setdefault(_norm_chapter_key(chapter_title(a.chapter)), set()).add(a.id)
        self._chapter_ids = ids

    def _chapter_recall_query(
        self, intent: QueryIntent | None, fused: dict[str, float]
    ) -> tuple[str | None, str]:
        """决定是否追加章通道，返回 (第二路查询文本 | None, 未触发的门控原因)。

        两道门控都只回答「这次要不要追加」，从不回答「要不要扣分」——
        这是本函数唯一的对外承诺，任何"降权/剔除"的改动都在违反红线。

        `min_strength` 用**原始** `chapter_scores`，不能用 `chapter_strength()`：
        后者是「相对主章」的归一值，主章恒为 1.0，对「主章本身对不对」零信息。
        实测 T06（主章=买卖合同，gold 在违约责任 586-588）与
        T91（主章=借款合同，gold 在保证合同 686-693）都是 2 字泛词触发的
        1.0 分误判；而 T25/T22/T46 这些真需要章通道的题主章分都 ≥1.2。

        **覆盖窗口必须是常量 `cfg.retrieval.top_k`，不能用调用方传进来的 top_k。**
        两个理由，都踩过：
          ① 若在全量 `fused`（depth=pool*recall_depth 条，默认 250）上数覆盖率，
             小章的条文几乎必然全在里面，「已覆盖」恒成立 → 通道一次都不触发；
          ② 若在调用方的 `pool` 上数，`top_k=10` 与 `top_k=300` 会得到不同门控结论，
             `search(q,10) == search(q,30)[:10]` 这条前缀一致性不变量立刻破。
        用配置里的 `top_k` 当固定窗口，两者都不发生。
        """
        cfg = self._chapter_recall
        if intent is None or not intent.chapters:
            return None, "no_chapter"
        main = intent.chapters[0]
        key = _norm_chapter_key(chapter_title(main)) or _norm_chapter_key(main)
        sig = (self._chapter_sig or {}).get(key)
        chap_ids = (self._chapter_ids or {}).get(key) or set()
        if not sig or not chap_ids:
            return None, "no_terms"
        if float(intent.chapter_scores.get(main, 0.0) or 0.0) < cfg.min_strength:
            return None, "low_strength"
        if cfg.min_cover > 0:
            window = max(1, int(getattr(self.cfg.retrieval, "top_k", 10) or 10))
            head = sorted(fused.items(), key=lambda x: x[1], reverse=True)[:window]
            covered = sum(1 for doc_id, _ in head if doc_id in chap_ids)
            if covered >= cfg.min_cover:
                return None, "covered"
        return " ".join([chapter_title(main)] + list(sig)), ""

    def _inject_chapter_recall(
        self,
        query: str,
        intent: QueryIntent | None,
        fused: dict[str, float],
        sources: dict[str, set[str]],
        ranks: dict[str, dict],
        depth: int,
        pool: int,
    ) -> dict:
        """把章通道作为**独立一路**并进 `fused`，返回给观测用的明细。

        三条不许越界：
          ① 只 `fused[d] += w/(k+rank)`，不删除、不降权任何已有候选；
          ② 名次从 1 开始按该路自身排序计（与 bm25/vector 两路完全同构）；
          ③ 返回明细只用于回填 `features` 与观测，不影响任何分支。

        `pool` 形参只为保持与 `_search` 的调用对齐，**不参与任何判定**：
        用它数覆盖率会让门控结论随 top_k 变化，破坏前缀一致性（见
        `_chapter_recall_query` 的注释）。
        """
        q2, reason = self._chapter_recall_query(intent, fused)
        if q2 is None:
            return {"chapter_recall": False, "chapter_recall_skip": reason}
        k = self.cfg.retrieval.rrf_k
        hits = self.bm25.search(q2, top_k=depth)
        w = self._chapter_recall.weight
        for rank, (doc_id, s) in enumerate(hits, start=1):
            fused[doc_id] = fused.get(doc_id, 0.0) + w * (1.0 / (k + rank))
            sources.setdefault(doc_id, set()).add("chapter")
            slot = ranks.setdefault(doc_id, {})
            slot["chapter_rank"] = rank
            slot["chapter"] = round(s, 4)
        main = intent.chapters[0] if intent and intent.chapters else ""
        return {
            "chapter_recall": True,
            "chapter_recall_query": q2,
            "chapter_recall_main": chapter_title(main),
            "chapter_recall_hits": len(hits),
            "chapter_recall_weight": w,
        }

    def _unavailable_reason(self, layer: str) -> str:
        cfg = self.cfg.retrieval
        if not getattr(cfg, f"{layer}_enabled", False):
            return "disabled"
        if (getattr(cfg, f"{layer}_backend", "") or "").strip().lower() == "nvidia":
            if self.nvidia is None or not self.nvidia.available:
                return "missing_api_key"
        reason = self._degrade_reason.get(layer, "").partition(":")[0]
        return reason if reason in ("index_missing", "init_failed", "deadline_exceeded") else "unknown"

    # ---------------- 对外接口 ----------------

    def search(
        self,
        query: str,
        top_k: int | None = None,
        intent: QueryIntent | None = None,
        use_domain_prior: bool = True,
        question: str | None = None,
    ) -> list[SearchHit]:
        return self.search_with_record(query, top_k, intent, use_domain_prior, question)[0]

    def search_with_record(
        self,
        query: str,
        top_k: int | None = None,
        intent: QueryIntent | None = None,
        use_domain_prior: bool = True,
        question: str | None = None,
    ) -> tuple[list[SearchHit], dict]:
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
            hits, record = self._search(query, top_k, intent, use_domain_prior, question)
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
            return hits, record

    def _search(
        self,
        query: str,
        top_k: int | None = None,
        intent: QueryIntent | None = None,
        use_domain_prior: bool = True,
        question: str | None = None,
    ) -> tuple[list[SearchHit], dict]:
        # 构造检索器的那次请求可能已过期。下一次有预算时重新获取会话。
        if not consultation.expired():
            if self._degrade_reason.get('vector') == 'deadline_exceeded':
                self.vector = self._init_vector(self.cfg)
                if self.vector is not None:
                    self._degrade_reason.pop('vector', None)
            if self._degrade_reason.get('rerank') == 'deadline_exceeded':
                self.reranker = self._init_reranker(self.cfg)
                if self.reranker is not None:
                    self._degrade_reason.pop('rerank', None)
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

        layers = ["bm25"]
        vector = self.vector
        if vector is None:
            vector_reason = self._unavailable_reason("vector")
        elif time.time() < self._vector_down_until:
            vector_reason = "cooldown"
        elif consultation.expired():
            vector_reason = "deadline_exceeded"
        else:
            try:
                vec = vector.search(query, top_k=depth)
                vector_reason = None
                layers.append("vector")
                # 成功即清除「当前不可用」的原因，否则一次瞬时抖动会让 degraded 永久为 True。
                # 「历史上出过错」单独留在 _degrade_history，供排障，不参与任何判定。
                self._degrade_reason.pop("vector", None)
            except Exception as e:  # noqa: BLE001
                # 向量是可选层：端点抖动时本轮退回纯词法，不能让整次问答失败
                vector_reason = "deadline_exceeded" if consultation.expired() else "search_failed"
                if vector_reason == "search_failed":
                    self._vector_down_until = time.time() + self.cooldown_s
                    reason = f"search_failed: {type(e).__name__}"
                    self._degrade_reason["vector"] = reason
                    self._degrade_history["vector"] = f"{reason} @ {time.strftime('%H:%M:%S')}"
                    log.warning(
                        "向量检索失败，%.0fs 内跳过向量层（仅用词法）：%s", self.cooldown_s, e
                    )
                vec = []
            for rank, (doc_id, s) in enumerate(vec, start=1):
                if doc_id not in self.by_id or (allowed is not None and doc_id not in allowed):
                    continue
                fused[doc_id] = fused.get(doc_id, 0.0) + 1.0 / (k + rank)
                sources.setdefault(doc_id, set()).add("vector")
                ranks.setdefault(doc_id, {})["vector_rank"] = rank
                ranks[doc_id]["vector"] = round(s, 4)

        # ---- 章信号复召回（默认关）：作为**第 N+1 路**并进同一个 fused 账本 ----
        # 位置刻意放在向量路之后、显式条号通道之前：它只往 fused 里加分，
        # 显式条号本来就独立于 fused 走 article_boost，两者互不影响。
        # 关闭时整段不执行（`_chapter_recall.enabled` 为 False 且 `_chapter_sig` 为 None），
        # `fused` / `sources` / `ranks` 与改动前逐位相同。
        chapter_meta: dict = {"chapter_recall": False}
        if self._chapter_recall.enabled and self._chapter_sig is not None:
            head = self._chapter_recall.head
            # 限额时隔离试算的章来源和特征，避免浅拷贝污染未获加分的原命中。
            trial = fused.copy() if head else fused
            chapter_sources = {} if head else sources
            chapter_ranks = {} if head else ranks
            chapter_meta = self._inject_chapter_recall(
                query, intent, trial, chapter_sources, chapter_ranks, depth, pool
            )
            if head:
                chapter_meta["chapter_recall_promoted"] = 0
                if chapter_ranks and self._chapter_recall.weight > 0:
                    # 保留原章内名次，失效条文不占名额。稳定排序让同分沿用两路合并顺序。
                    scores = {
                        d: score * self._prior(self.by_id[d], intent, use_domain_prior)
                        for d, score in trial.items()
                        if d in self.by_id and (allowed is None or d in allowed)
                    }
                    for doc_id in sorted(scores, key=scores.__getitem__, reverse=True)[:head]:
                        if doc_id not in chapter_ranks:
                            continue
                        fused[doc_id] = trial[doc_id]
                        sources.setdefault(doc_id, set()).update(chapter_sources[doc_id])
                        ranks.setdefault(doc_id, {}).update(chapter_ranks[doc_id])
                        chapter_meta["chapter_recall_promoted"] += 1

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

        # 章通道是否触发要能被看见：否则「开关开了但没触发」与「触发了没效果」
        # 在轨迹里长得一模一样，排障只能靠猜（本项目反复踩过的坑）。
        # 只在开关打开时写实例属性：关态不留任何新属性，保证实例状态也与改动前一致。
        if self._chapter_recall.enabled:
            self.last_chapter_meta = chapter_meta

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

        if chapter_meta.get("chapter_recall"):
            layers.append("chapter")
        if explicit:
            layers.append("article_no")
        if extra:
            layers.append("expand")

        # 是否进入精排**不能由 top_k 决定**：`len(hits) > top_k` 会让同一个 query
        # 在 top_k=10 时走精排、在 top_k=30 时跳过，前缀因此分裂（实测 30/30 题不一致）。
        # 进入条件只用承载候选通道的 pool：候选池本身够不够多是唯一真实的边界。
        # 精排对全池重新打分、返回全序，最终才 `hits[:top_k]`——这才是「top_k 只影响截断」。
        ranker = self.reranker
        attempted = False
        if ranker is None:
            rerank_reason = self._unavailable_reason("rerank")
        elif consultation.expired():
            rerank_reason = "deadline_exceeded"
        elif time.time() < self._rerank_down_until:
            rerank_reason = "cooldown"
            self._degrade_reason["rerank"] = "cooldown"
        elif len(hits) < pool:
            rerank_reason = "too_few_candidates"
            if len(hits) <= top_k:
                self._degrade_reason["rerank"] = "too_few_candidates"
        else:
            # 送精排的候选数恒为 pool（不随 top_k 变化），保证归一化基准稳定。
            # 返回条数也恒为 len(cand)：精排必须交回**整个候选集**的全序，
            # 若按 top_k 截断，top_k=10 与 30 拿到的尾段不同，前缀又会被截断差异带偏。
            cand = hits[: max(pool, top_k + len(explicit)) + extra]
            want = len(cand)
            try:
                with_meta = _record_method(ranker, "rerank", "rerank_with_meta")
                attempted = True
                if callable(with_meta):
                    reranked, meta = with_meta(query, cand, want)
                else:
                    reranked, meta = ranker.rerank(query, cand, want), None
                skipped = meta.get("rerank_skipped", "unknown") if isinstance(meta, dict) else "unknown"
                rerank_reason = skipped if skipped in (None, "low_spread", "no_scores") else "unknown"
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
                if rerank_reason == "low_spread":
                    self._degrade_reason["rerank"] = "low_spread"
                else:
                    self._degrade_reason.pop("rerank", None)
            except Exception as e:  # noqa: BLE001
                rerank_reason = "deadline_exceeded" if consultation.expired() else "failed"
                if rerank_reason == "failed":
                    self._rerank_down_until = time.time() + self.cooldown_s
                    reason = f"failed: {type(e).__name__}"
                    self._degrade_reason["rerank"] = reason
                    self._degrade_history["rerank"] = f"{reason} @ {time.strftime('%H:%M:%S')}"
                    log.warning(
                        "NVIDIA 精排失败，%.0fs 内退回融合排序：%s", self.cooldown_s, e
                    )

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
        # 只带本次执行的白名单字段。服务状态、历史错误和查询文本不属于本次记录。
        reasons = {vector_reason, rerank_reason}
        if reasons & {"missing_api_key", "index_missing", "init_failed", "search_failed", "failed", "cooldown", "low_spread"}:
            degraded = True
        elif reasons <= {None, "disabled", "too_few_candidates"}:
            degraded = False
        else:
            degraded = None
        return hits[:top_k], {
            "recall_layers": layers,
            "vector_active": vector_reason is None,
            "vector_reason": vector_reason,
            "rerank_attempted": attempted,
            "rerank_active": rerank_reason is None,
            "rerank_reason": rerank_reason,
            "degraded": degraded,
        }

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
            # 章信号复召回（默认关）：开关态与「上一次为什么没触发」必须可见，
            # 否则「开了但没触发」与「触发了没效果」在轨迹里分不开。
            "chapter_recall": self._chapter_recall.describe(),
            "chapter_recall_last": dict(getattr(self, "last_chapter_meta", {}) or {}),
            # 只按「此刻」判定：recovered 的层不能继续算降级
            "degraded": v_bad or r_bad,
        }

    def _index_meta(self) -> dict:
        """返回实际加载的本地索引信息或原后端的持久化信息。"""
        if getattr(self.cfg.retrieval, 'vector_backend', '') == 'onnx':
            meta = getattr(self.vector, 'bundle_meta', None)
            if not meta:
                return {'exists': False}
            return {'exists': True, 'model': meta['model'], 'backend': 'onnx',
                    'configured_model': self.cfg.retrieval.vector_model, 'configured_backend': 'onnx',
                    'rows': meta['rows'], 'dimensions': meta['dimensions'], 'sha256': meta['sha256']}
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
