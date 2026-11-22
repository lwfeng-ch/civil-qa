# -*- coding: utf-8 -*-
"""零引用长塌缩的程序化兜底（P1-1）。

取证（P1 交付总结 §五 + 2026-11-16 逐题探针）：`no_citation` 打回后模型连续
提交 byte-identical 答案（T04 6 字符、T05 29-40 字符、T09 226-315 字符长塌缩），
rescue 消息（可引清单+升级指令）对这类失败无效——「对零引用类失败，重试机制是无效的」。

策略：论证已在、只缺 <ref/> 的长塌缩形态，由程序在**句末**插入证据池中
高置信相关条文的引用；插不上的句子保持原样——宁可少引，不程序性编造。

默认关闭（CIVIL_QA_COLLAPSE_RESCUE）；关闭时引擎不调用本模块，行为逐位不变。
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence

SWITCH_ENV = "CIVIL_QA_COLLAPSE_RESCUE"
_TRUTHY = frozenset({"1", "true", "yes", "on"})

#: 长塌缩判定下限：低于此长度的答案属短塌缩，程序插引用会主导答案内容，不做。
MIN_ANSWER_CHARS = 150

#: 默认插入上限：与 verify.max_refs 同量级，避免兜底本身制造 too_many_refs。
DEFAULT_MAX_INSERTS = 4

#: 相关性阈值（CJK bigram Jaccard）。默认值经测试构造校准；真实跑批阈值
#: 由 E3 冒烟人工抽读后再定（spec §轨道2 E3），调整须记录在 SYNC 文档。
DEFAULT_MIN_SCORE = 0.10

_REF_IN_SENT_RE = re.compile(r'<ref\s+id=|《[^》]{2,40}》\s*[#＃]?\s*第')

# 保界切分：分隔符（。！？；）留在句尾，"".join(句子) 可逐字复原原文——
# 这是「论证文本不得被改写」断言的机制保证（只允许新增 <ref/>，其余逐位不变）。
_SENT_SPLIT_RE = re.compile(r'(?<=[。！？；])')


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    src = os.environ if env is None else env
    return str(src.get(SWITCH_ENV, "")).strip().lower() in _TRUTHY


def _bigrams(text: str) -> set[str]:
    t = re.sub(r"\s+", "", text or "")
    return {t[i : i + 2] for i in range(len(t) - 1)} | set(t)


def _score(sentence: str, ev_text: str) -> float:
    a = _bigrams(sentence)
    b = _bigrams(ev_text)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _sentences(answer: str) -> list[str]:
    # 保界切分产生的空段（句末连续标点后）直接丢弃，其余段原样保留。
    return [s for s in _SENT_SPLIT_RE.split(answer or "") if s]


def insert_refs(
    answer: str,
    evidence_items: Sequence[tuple[str, str]],
    min_score: float = DEFAULT_MIN_SCORE,
    max_inserts: int = DEFAULT_MAX_INSERTS,
) -> tuple[str, list[str]]:
    """在句末插入高置信条文引用。返回 (新答案, 插入的条文 id 列表)。

    只处理**整份答案没有任何引用**的形态（调用方已按 no_citation 判定）；
    句内已有引用痕迹（<ref 或 《…》第N条）的句子跳过，防止重复标注。
    """
    text = answer or ""
    if not text or not evidence_items:
        return text, []
    inserted: list[str] = []
    out: list[str] = []
    for sent in _sentences(text):
        if len(inserted) >= max_inserts:
            out.append(sent)
            continue
        if _REF_IN_SENT_RE.search(sent):
            out.append(sent)
            continue
        best_id, best = None, min_score
        for eid, ev_text in evidence_items:
            sc = _score(sent, ev_text)
            if sc > best:
                best_id, best = eid, sc
        if best_id is not None and best_id not in inserted:
            out.append(f'{sent}<ref id="{best_id}"/>')
            inserted.append(best_id)
        else:
            out.append(sent)
    if not inserted:
        return text, []
    # 保界切分 ⇒ join 复原原文（除插入的 <ref/> 外逐字不变）
    return "".join(out), inserted
