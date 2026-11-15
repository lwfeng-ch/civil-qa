"""题面事实抽取：只抽事实，不做法律评价。

允许抽取的只有题面**明说**的东西。没写就是没写：返回空，不补默认值。
特别地，「出现『学生』就推定未成年」「没写年龄就按成年人」都是伪造事实，
一旦进判定就会把「信息不足」变成「不适用」——而这正是本任务要禁止的
「强行判定」。

LLM 的位置：本模块是纯正则/词表实现。任务允许「LLM 只抽事实」，但把这一步
交给模型会引入不可复现的判定，故当前实现**不调用模型**；若将来要换成模型
抽取，出口必须仍是本 ``Facts`` 结构，且没抽到的字段必须留 None。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..corpus.cn_number import cn_to_int
from .conditions import ELEMENT_TERMS, SCENE_TERMS, SUBJECT_TERMS

#: 周岁的法律分界，出处为语料内的真实条文（tests 有接地断言，语料改了会红）：
#: 第17条「十八周岁以上的自然人为成年人」、
#: 第19条「八周岁以上的未成年人为限制民事行为能力人」、
#: 第20条「不满八周岁的未成年人为无民事行为能力人」。
ADULT_AGE = 18
LIMITED_AGE = 8

#: 已满十六周岁未满十八周岁、以自己劳动收入为主要生活来源者「视为完全民事
#: 行为能力人」（第18条第2款）。这一条会让 16–17 岁的能力档位**不确定**，
#: 故该年龄段一律记 unknown 而不是硬判——不确定性要显式写出来，不能被默认值吃掉。
VIEWED_AS_ADULT_FROM = 16

CAPACITY_NONE = "无民事行为能力人"
CAPACITY_LIMITED = "限制民事行为能力人"
CAPACITY_FULL = "完全民事行为能力人"
CAPACITY_TERMS: tuple[str, ...] = (CAPACITY_NONE, CAPACITY_LIMITED, CAPACITY_FULL)

_CN_NUM = "[一二三四五六七八九十百零〇两]"
_AGE_RE = re.compile(rf"([0-9]{{1,3}}|{_CN_NUM}{{1,4}})\s*(?:周岁|岁)")


@dataclass(frozen=True)
class Facts:
    """题面事实。空字段表示「题面没说」，不是「不适用」。"""

    ages: tuple[int, ...] = ()
    capacity: str | None = None
    subjects: frozenset[str] = frozenset()
    scenes: frozenset[str] = frozenset()
    elements: frozenset[str] = frozenset()
    unknown: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        """一条事实都没抽到。此时任何判定都只能是「信息不足」。"""
        return not (self.ages or self.subjects or self.scenes or self.elements)


@dataclass(frozen=True)
class AgeReading:
    """年龄读数。``certain`` 为假时年龄已读到但不能定档。"""

    ages: tuple[int, ...] = ()
    capacity: str | None = None
    certain: bool = False
    note: str = ""


def capacity_of_age(age: int) -> str:
    """年龄→行为能力档位。只做分档，不做任何其他法律评价。"""
    if age >= ADULT_AGE:
        return CAPACITY_FULL
    if age >= LIMITED_AGE:
        return CAPACITY_LIMITED
    return CAPACITY_NONE


def _ages(text: str) -> tuple[int, ...]:
    out: list[int] = []
    for m in _AGE_RE.finditer(text or ""):
        tok = m.group(1)
        try:
            v = int(tok) if tok.isdigit() else cn_to_int(tok)
        except (TypeError, ValueError):
            continue
        if 0 < v < 150 and v not in out:
            out.append(v)
    return tuple(out)


def read_age(question: str) -> AgeReading:
    """读题面年龄并尝试定档；任何不确定都返回 ``certain=False``。"""
    ages = _ages(question)
    if not ages:
        return AgeReading(ages=ages, note="行为能力：题面未给出年龄")
    caps = {capacity_of_age(a) for a in ages}
    if len(caps) > 1:
        return AgeReading(
            ages=ages,
            note="行为能力：题面出现多个不同年龄，无法唯一确定主体",
        )
    age = ages[0]
    if VIEWED_AS_ADULT_FROM <= age < ADULT_AGE:
        return AgeReading(
            ages=ages,
            note=(
                "行为能力：已满十六周岁未满十八周岁，是否以自己劳动收入为主要"
                "生活来源（第18条第2款）题面未说明"
            ),
        )
    return AgeReading(
        ages=ages,
        capacity=capacity_of_age(age),
        certain=True,
        note="",
    )


def extract_facts(question: str) -> Facts:
    """从题面抽事实。返回值只反映题面写了什么。"""
    q = question or ""
    reading = read_age(q)
    unknown: list[str] = []
    if not reading.certain:
        unknown.append(reading.note)
    subjects = frozenset(t for t in SUBJECT_TERMS if t in q)
    scenes = frozenset(t for t in SCENE_TERMS if t in q)
    return Facts(
        ages=reading.ages,
        capacity=reading.capacity,
        subjects=subjects,
        scenes=scenes,
        elements=frozenset(t for t in ELEMENT_TERMS if t in q),
        unknown=tuple(u for u in unknown if u),
    )
