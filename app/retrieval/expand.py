"""二跳关联扩展：一跳召回之后，用种子条文自身的关系再走一跳，把「题目未问、论证需要」的关联条送进候选池。

为什么需要它（实测依据，不是直觉）
----------------------------------
`docs/specs/2026-11-07-会话终验报告.md` §7：全量 100 题里 40 道「只漏 1 条 gold」，
按检索排名分桶后 **23 道（57.5%）的缺失条文根本没进 top-20 候选**，且集中于
第577/1198/985/1042/1173 条这类「题目未问、论证需要」的关联条。
检索层对「问题字面里不出现的关系」天然无能为力：用户问「这钱还能不能要回来」，
论证需要的是「违约责任 + 不当得利 + 与有过失」这一组关系，而提问里一个字都没提。

四条设计红线
------------
1. **只做加法。** 扩展候选只进入精排候选集，不删除、不降权任何一跳结果；
   扩展侧也**不按编章过滤**——那等于把「编章先验」升级成硬过滤，项目硬约束禁止。
2. **可逆。** 开关关闭时 hybrid 不构建关系索引、不调用本模块任何函数，
   `_search` 与改动前等价（`tests/test_retrieval_expand.py` 钉住这条）。
3. **不无脑塞满。** 文本相似这一路必须由 ≥`min_lexical_support` 条独立种子共识才收
   （单种子自证是噪声，因为 BM25 对任何条文全文都能返回一批「有点像」的条）；
   互引/相邻可单种子成立；总量受 `max_extra` 硬上限。
4. **条号绝不能单独作键。** 扩语料后是「民法典 + 单行法」多法并存，577 这类条号跨法重号：
   以条号为键会串法（详见下节），本模块一律用 `(法简称, 条号)` 二元键。

关系信号全部来自本地语料，不新增索引文件、不出网：
  - `xref`     ：条文正文点名的「第X条」，**双向**（本条点名别人 / 别人点名本条）。
                 全语料 1260 条里仅 49 条正文含互引，命中即高置信；
  - `adjacent` ：同章内条号相邻（|Δ|=1）。「通则条 + 紧邻特别规定」是最常见的论证组合；
  - `lexical`  ：以种子条文全文再走一次 BM25 —— 这才是真正的「二跳」，负责把按**提问词**
                 召回不到、但与本条同域的条文捞回来。

为什么键必须是 `(法简称, 条号)`
------------------------------
A 单键 `by_no = {a.article_no: a}` 在「民法典 + 10 部单行法」的语料上是**错误结构**：
parse 顺序民法典在前、单行法在后，跨法同号时留下的是单行法那条。本模块里按条号回查
就会把扩展候选指向别法同号条文（串法）。故：
    - 内部关系（互引/相邻）以 `(法, 条号)` 为键，且**互引只按同法解析**：
      条文正文里的「第X条」指同一部法内的条，跨法同号不是同一个东西；
    - `by_no` 只保留为**主法（民法典）兼容视图**，读旧代码的人不会撞上一堆 KeyError。

开关取值一律走 cfg 安全回退（`getattr(cfg.retrieval, ..., 默认值)`），不写 config.yaml；
实验期用 `CIVIL_QA_EXPAND=1/0` 环境变量切换，与项目既有 `CIVIL_QA_VECTOR` /
`CIVIL_QA_RERANK` 是同一套约定 —— 对照必须走配置/参数开关，不做 monkeypatch 检索器实例。
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, replace
from typing import Callable, Iterable, Mapping, Sequence

from ..corpus.cn_number import parse_article_no
from ..corpus.parser import Article

log = logging.getLogger(__name__)

_XREF_RE = re.compile(r"第\s*([0-9]+|[一二三四五六七八九十百千零〇两]+)\s*条")
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})
# 兼容视图的默认主法：只有这一部法的条号可以单键索引。
_DEFAULT_LAW = "民法典"

ArticleKey = tuple[str, int]


def law_of(art: Article) -> str:
    """法简称归一（去掉《》与空白）—— 二元键的第一维。"""
    return (getattr(art, "law_abbr", "") or "").strip().strip("《》")


def _as_key(value: object, default_law: str = _DEFAULT_LAW) -> ArticleKey | None:
    """把 int / (法, 条号) 两种写法归一成二元键。int 视为「主法条号」。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return (default_law.strip("《》"), value)
    if isinstance(value, (tuple, list)) and len(value) == 2:
        try:
            return (str(value[0]).strip().strip("《》"), int(value[1]))
        except (TypeError, ValueError):
            return None
    return None


# ---------------- 取值辅助（配置可能不存在，一律安全回退） ----------------


def _as_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        v = value.strip().lower()
        if v in _TRUTHY:
            return True
        if v in _FALSY:
            return False
    return default


def _as_int(value: object, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _as_float(value: object, default: float, lo: float, hi: float) -> float:
    try:
        x = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if x != x:  # NaN
        return default
    return max(lo, min(hi, x))


# ---------------- 开关 ----------------


@dataclass(frozen=True)
class ExpandSettings:
    """扩展参数。默认全关：`enabled=False` 时本模块不被任何代码路径触及。"""

    enabled: bool = False
    seeds: int = 3            # 取前 N 条一跳结果作为种子
    per_seed: int = 3         # 每个种子做文本二跳时最多取几条
    max_extra: int = 6        # 总扩展上限（硬约束：不许无脑塞满）
    decay: float = 0.45       # 扩展分 = 种子融合分 × decay × 关系权重
    w_xref: float = 1.0
    w_adjacent: float = 0.6
    w_lexical: float = 0.4
    min_lexical_support: int = 2  # 纯文本相似证据需要几条独立种子支持
    default_law: str = _DEFAULT_LAW  # 兼容视图与 int 键的归属法

    def describe(self) -> dict:
        return {
            "enabled": self.enabled,
            "seeds": self.seeds,
            "per_seed": self.per_seed,
            "max_extra": self.max_extra,
            "decay": self.decay,
            "min_lexical_support": self.min_lexical_support,
            "default_law": self.default_law,
            "w": {"xref": self.w_xref, "adjacent": self.w_adjacent, "lexical": self.w_lexical},
        }


def settings_from_cfg(cfg: object) -> ExpandSettings:
    """从配置读开关，配置里没有这些键时用安全默认值（不改 config.yaml）。"""
    r = getattr(cfg, "retrieval", cfg)
    c = getattr(cfg, "corpus", cfg)
    default_law = str(getattr(c, "law_abbr", _DEFAULT_LAW) or _DEFAULT_LAW).strip().strip("《》")
    s = ExpandSettings(
        enabled=_as_bool(getattr(r, "expand_enabled", False), False),
        seeds=_as_int(getattr(r, "expand_seeds", 3), 3, 1, 10),
        per_seed=_as_int(getattr(r, "expand_per_seed", 3), 3, 0, 10),
        max_extra=_as_int(getattr(r, "expand_max_extra", 6), 6, 0, 30),
        decay=_as_float(getattr(r, "expand_decay", 0.45), 0.45, 0.0, 1.0),
        w_xref=_as_float(getattr(r, "expand_w_xref", 1.0), 1.0, 0.0, 2.0),
        w_adjacent=_as_float(getattr(r, "expand_w_adjacent", 0.6), 0.6, 0.0, 2.0),
        w_lexical=_as_float(getattr(r, "expand_w_lexical", 0.4), 0.4, 0.0, 2.0),
        min_lexical_support=_as_int(getattr(r, "expand_min_support", 2), 2, 1, 5),
        default_law=default_law or _DEFAULT_LAW,
    )
    # 环境变量优先级最高：config.yaml 不在本线写域，实验期靠它做真实对照。
    env = os.getenv("CIVIL_QA_EXPAND")
    if env is not None:
        s = replace(s, enabled=_as_bool(env, s.enabled))
    env_max = os.getenv("CIVIL_QA_EXPAND_MAX")
    if env_max is not None:
        s = replace(s, max_extra=_as_int(env_max, s.max_extra, 0, 30))
    return s


# ---------------- 静态关系索引 ----------------


class RelationIndex:
    """条文互引（双向）+ 同章相邻条。随语料构建一次，只读。

    键一律是 `(法简称, 条号)`：
      - 互引只按**同法**解析（正文「第X条」指本法内的条，跨法同号不是同一事）；
      - 相邻关系只在**同法同章**内成立：跨章相邻（合同编末条与婚姻家庭编首条）不是法律关联，
        只是条号连续；跨法同章名（「总则」在两部法里都有）同样不是关联。
    另保留 `by_no`（主法兼容视图）供旧调用点与人工排查。
    """

    def __init__(self, articles: Sequence[Article], default_law: str = _DEFAULT_LAW) -> None:
        self.default_law = (default_law or _DEFAULT_LAW).strip().strip("《》")
        self.by_key: dict[ArticleKey, Article] = {}
        self.by_no: dict[int, Article] = {}
        self._by_no_any: dict[int, list[ArticleKey]] = {}
        self.out_refs: dict[ArticleKey, set[ArticleKey]] = {}
        self.in_refs: dict[ArticleKey, set[ArticleKey]] = {}
        self.neighbors: dict[ArticleKey, list[ArticleKey]] = {}

        for a in articles:
            key = (law_of(a), a.article_no)
            self.by_key[key] = a
            self._by_no_any.setdefault(a.article_no, []).append(key)
            if key[0] == self.default_law:
                self.by_no[a.article_no] = a

        for a in articles:
            src = (law_of(a), a.article_no)
            for no in self._refs_in(a.text):
                if no == a.article_no:
                    continue
                tgt = (src[0], no)
                if tgt not in self.by_key:
                    continue
                self.out_refs.setdefault(src, set()).add(tgt)
                self.in_refs.setdefault(tgt, set()).add(src)

        groups: dict[tuple[str, str, str, str], list[ArticleKey]] = {}
        for a in articles:
            groups.setdefault((law_of(a), a.part, a.subpart, a.chapter), []).append(
                (law_of(a), a.article_no)
            )
        for keys in groups.values():
            ordered = sorted(keys, key=lambda k: k[1])
            for i, key in enumerate(ordered):
                nb: list[ArticleKey] = []
                if i > 0:
                    nb.append(ordered[i - 1])
                if i + 1 < len(ordered):
                    nb.append(ordered[i + 1])
                if nb:
                    self.neighbors[key] = nb

    @staticmethod
    def _refs_in(text: str) -> list[int]:
        out: list[int] = []
        for m in _XREF_RE.finditer(text or ""):
            try:
                out.append(parse_article_no(m.group(1)))
            except (ValueError, TypeError):
                continue
        return out

    def resolve(self, law: str, no: int) -> Article | None:
        """按 (法, 条号) 取条文。

        先精确取；取不到时才在「该条号在全语料唯一」的前提下回退 —— 多法同号时**不回退**，
        宁可返回 None 也不串法（串法会让扩展把别法同号条文塞进候选池）。
        """
        key = ((law or "").strip().strip("《》"), no)
        art = self.by_key.get(key)
        if art is not None:
            return art
        keys = self._by_no_any.get(no) or []
        return self.by_key[keys[0]] if len(keys) == 1 else None

    def stats(self) -> dict:
        return {
            "n_articles": len(self.by_key),
            "n_laws": len({k[0] for k in self.by_key}),
            "n_xref_out": len(self.out_refs),
            "n_with_neighbors": len(self.neighbors),
            "default_law": self.default_law,
        }


# ---------------- 一跳 -> 关联候选 ----------------


@dataclass(frozen=True)
class Expansion:
    article: Article
    score: float
    reasons: tuple[str, ...]
    from_seeds: tuple[int, ...]


def expand_once(
    seeds: Sequence[object],
    relations: RelationIndex,
    lexical_search: Callable[[str, int], Iterable[tuple[str, float]]],
    by_id: Mapping[str, Article],
    settings: ExpandSettings,
    exclude: Iterable[object] = (),
) -> list[Expansion]:
    """一跳结果 -> 关联候选。

    `seeds` 只要求具备 `.article` 与 `.score`（SearchHit 或测试里的假对象都可以），
    这样本模块不反向依赖 hybrid，避免循环导入。
    `exclude` 是**一跳已经在候选池里的条**：扩展只负责「补没进来的」，不重复投喂。
    可传 int 条号（视为主法）或 `(法简称, 条号)` 二元组。
    """
    if not settings.enabled or settings.max_extra <= 0 or not seeds:
        return []
    excluded = {k for k in (_as_key(x, settings.default_law) for x in exclude) if k is not None}
    votes: dict[ArticleKey, dict] = {}

    for seed in list(seeds)[: settings.seeds]:
        art = getattr(seed, "article", None)
        if art is None:
            continue
        base = float(getattr(seed, "score", 0.0) or 0.0)
        if base <= 0:
            continue
        src = (law_of(art), art.article_no)

        # 同一候选可能同时被互引/相邻/文本三种关系命中：**逐关系累加权重**。
        # 早期实现用 `setdefault` 只留第一关系，结果是「互引 + 文本二跳」两路独立证据
        # 同时命中时，分数与 `reasons` 都只剩互引一条，多一条证据反而毫无贡献——
        # 这是把「证据叠加」写成了「先到先得」，tests::test_xref_wins_over_lexical_weight 钉住。
        rels: dict[ArticleKey, dict[str, float]] = {}
        for tgt in sorted(relations.out_refs.get(src, ())):
            rels.setdefault(tgt, {})["xref_out"] = settings.w_xref
        for tgt in sorted(relations.in_refs.get(src, ())):
            rels.setdefault(tgt, {}).setdefault("xref_in", settings.w_xref)
        for tgt in relations.neighbors.get(src, ()):
            rels.setdefault(tgt, {}).setdefault("adjacent", settings.w_adjacent)

        if settings.per_seed > 0 and settings.w_lexical > 0:
            for doc_id, _score in lexical_search(art.text, settings.per_seed):
                hit = by_id.get(doc_id)
                if hit is None:
                    continue
                tgt = (law_of(hit), hit.article_no)
                if tgt == src:
                    continue
                rels.setdefault(tgt, {}).setdefault("lexical", settings.w_lexical)

        for tgt, weights in rels.items():
            if tgt in excluded or tgt not in relations.by_key:
                continue
            slot = votes.setdefault(
                tgt, {"score": 0.0, "why": set(), "seeds": [], "lex": 0}
            )
            slot["score"] += base * settings.decay * sum(weights.values())
            slot["why"].update(weights)
            slot["seeds"].append(art.article_no)
            if "lexical" in weights:
                slot["lex"] += 1

    kept: list[tuple[ArticleKey, dict]] = []
    for key, slot in votes.items():
        # 只有「文本相似」一种证据、且支持它的种子不够 → 视为噪声丢弃（不许无脑塞满）。
        if slot["why"] == {"lexical"} and slot["lex"] < settings.min_lexical_support:
            continue
        kept.append((key, slot))

    kept.sort(key=lambda item: (-item[1]["score"], item[0]))
    out: list[Expansion] = []
    for key, slot in kept[: settings.max_extra]:
        out.append(
            Expansion(
                article=relations.by_key[key],
                score=round(slot["score"], 6),
                reasons=tuple(sorted(slot["why"])),
                from_seeds=tuple(sorted(set(slot["seeds"]))),
            )
        )
    return out
