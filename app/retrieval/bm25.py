"""BM25 词法检索：中文分词 + 字粒度二元组补充 + 条号精确匹配加成。"""
from __future__ import annotations

import math
import pickle
import re
from collections import Counter
from pathlib import Path
from typing import Iterable, Sequence

import jieba

from ..corpus.cn_number import normalize_article_text, parse_article_no
from ..corpus.parser import Article

# 法律领域补充词典：避免「留置权」「除斥期间」等术语被切碎
LEGAL_TERMS = [
    "民法典", "留置权", "抵押权", "质权", "用益物权", "担保物权", "居住权",
    "除斥期间", "诉讼时效", "不当得利", "无因管理", "缔约过失", "违约责任",
    "定金", "订金", "违约金", "损害赔偿", "精神损害", "善意取得", "表见代理",
    "法定继承", "遗嘱继承", "遗赠扶养协议", "夫妻共同财产", "个人财产",
    "共同侵权", "连带责任", "补充责任", "过错推定", "高度危险", "消费者",
]
for _t in LEGAL_TERMS:
    jieba.add_word(_t)

_PUNCT_RE = re.compile(r"^[\W_]+$", re.UNICODE)

# 口语 -> 法言法语映射。
# 检索层最大的召回损失不是分词，而是用词不同：「噪音」对不上「噪声」，
# 「房东」对不上「出租人」。这张表是成本最低、见效最直接的一层补偿。
#
# 一条硬约束：**只能扩到「高判别力」的法律词，不能扩到跨章通用词。**
# 「押金」曾扩成 "租赁 返还租赁物 保证金"，其中「租赁」是租赁合同章与融资租赁合同章
# 共用的高频词，等于主动把查询往融资租赁章上引；实测那组扩展对押金题是纯负收益。
# 同理「担保人」必须扩成「保证人」（保证合同章的专有表述），不能扩成「担保」这种能
# 同时命中物权编担保物权、合同编保证合同、侵权编连带责任的泛词。
QUERY_SYNONYMS: dict[str, str] = {
    "噪音": "噪声",
    # 注意：押金不是定金。二者法律效果完全不同（定金有罚则、押金没有），
    # 同义扩展一旦把「押金」扩成「定金」，会直接把用户引到错误条文上。
    "押金": "保证金 返还租赁物 出租人",
    # 「担保人」是口语里最常见的说法；686/687/688/692/693 的原文写的是「保证人」，
    # 不收这条扩展会让保证合同章的 gold 一条都召不回（实测 T07/T60/T91 全灭）。
    "担保人": "保证人 保证责任 保证合同",
    "担保": "保证 保证人",
    "担保责任": "保证责任 保证",
    "房东": "出租人",
    "租客": "承租人",
    "借钱": "借款",
    "欠条": "借条 借款合同",
    "工资": "劳动报酬",
    "辞退": "解除劳动合同",
    "退钱": "返还",
    "赔钱": "赔偿损失",
    "高空抛物": "抛掷物品",
    "孩子": "未成年子女 抚养",
    "彩礼": "赠与 婚约财产",
    "遗产": "继承 遗产",
    "打架": "侵权 人身损害",
    "漏水": "相邻关系 损害赔偿",
    # 口语与法条用词差异较大、且判别力高的几组
    "摄像头": "隐私 个人信息",
    "一直住": "居住权",
    "住一辈子": "居住权",
    "免费捎": "好意同乘",
    "聚能环": "产品缺陷 产品责任",
    "三无产品": "产品缺陷",
    "不可取消": "格式条款",
    "最终解释权": "格式条款",
    "停业": "情势变更 不可抗力",
}


def expand_query(query: str) -> str:
    extra: list[str] = []
    for k, v in QUERY_SYNONYMS.items():
        if k in query:
            extra.append(v)
    return query + (" " + " ".join(extra) if extra else "")


def tokenize(text: str, bigram: bool = True) -> list[str]:
    text = normalize_article_text(text)
    tokens: list[str] = []
    for w in jieba.lcut(text):
        w = w.strip().lower()
        if not w or _PUNCT_RE.match(w):
            continue
        tokens.append(w)
        # 中文二元组：缓解分词边界与法律术语变体带来的召回损失
        if bigram and len(w) >= 2 and all("\u4e00" <= c <= "\u9fff" for c in w):
            for i in range(len(w) - 1):
                tokens.append("#" + w[i : i + 2])
    return tokens


def article_numbers_in_query(query: str) -> list[int]:
    out: list[int] = []
    for m in re.finditer(r"第\s*([0-9]+|[一二三四五六七八九十百千零〇两]+)\s*条", query):
        try:
            out.append(parse_article_no(m.group(1)))
        except ValueError:
            continue
    return out


class BM25Index:
    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.doc_ids: list[str] = []
        self.doc_tokens: list[list[str]] = []
        self.df: Counter[str] = Counter()
        self.idf: dict[str, float] = {}
        self.avgdl: float = 0.0
        self._tf: list[Counter[str]] = []

    def build(self, articles: Sequence[Article]) -> "BM25Index":
        self.doc_ids = [a.id for a in articles]
        self.doc_tokens = [tokenize(a.text + " " + a.chapter + " " + a.section) for a in articles]
        self._tf = [Counter(toks) for toks in self.doc_tokens]
        self.df = Counter()
        for tf in self._tf:
            self.df.update(tf.keys())
        n = len(self.doc_tokens)
        self.avgdl = sum(len(t) for t in self.doc_tokens) / max(n, 1)
        self.idf = {
            w: math.log(1 + (n - c + 0.5) / (c + 0.5)) for w, c in self.df.items()
        }
        return self

    def score(self, query_tokens: Iterable[str], idx: int) -> float:
        tf = self._tf[idx]
        dl = len(self.doc_tokens[idx]) or 1
        total = 0.0
        for t in set(query_tokens):
            f = tf.get(t)
            if not f:
                continue
            idf = self.idf.get(t)
            if idf is None:
                continue
            denom = f + self.k1 * (1 - self.b + self.b * dl / self.avgdl)
            total += idf * f * (self.k1 + 1) / denom
        return total

    def search(
        self, query: str, top_k: int = 8, allowed: set[str] | None = None
    ) -> list[tuple[str, float]]:
        q_tokens = tokenize(expand_query(query))
        if not q_tokens:
            return []
        scores = []
        for i, doc_id in enumerate(self.doc_ids):
            if allowed is not None and doc_id not in allowed:
                continue
            s = self.score(q_tokens, i)
            if s > 0:
                scores.append((doc_id, s))
        scores.sort(key=lambda x: x[1], reverse=True)
        return scores[:top_k]

    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("wb") as f:
            pickle.dump(self, f)

    @classmethod
    def load(cls, path: str | Path) -> "BM25Index":
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"BM25 索引不存在: {p}，请先执行 `python -m app.cli ingest`")
        with p.open("rb") as f:
            obj = pickle.load(f)
        if not isinstance(obj, cls):
            raise TypeError("索引文件格式不符")
        return obj
