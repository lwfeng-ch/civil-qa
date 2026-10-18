"""时效守卫：拦截对已废止法律的引用。

民法典施行后，《合同法》《物权法》《担保法》《婚姻法》《继承法》《侵权责任法》
《民法通则》《民法总则》同时废止，相关内容并入民法典。但模型仍常凭记忆写出
「根据《合同法》第107条」——语料侧再怎么清洗也挡不住生成侧，必须在验收层拦截。
"""
from __future__ import annotations

from dataclasses import dataclass

# 法律简称 -> (并入的法律, 对应编)
REPEALED_MAP: dict[str, tuple[str, str]] = {
    "合同法": ("民法典", "合同编"),
    "物权法": ("民法典", "物权编"),
    "担保法": ("民法典", "物权编 / 合同编"),
    "婚姻法": ("民法典", "婚姻家庭编"),
    "继承法": ("民法典", "继承编"),
    "侵权责任法": ("民法典", "侵权责任编"),
    "民法通则": ("民法典", "总则编及相关各编"),
    "民法总则": ("民法典", "总则编"),
    "收养法": ("民法典", "婚姻家庭编"),
}

_NAME_PREFIX = ("中华人民共和国", "中国")


def normalize_law_name(name: str) -> str:
    s = (name or "").strip().strip("《》").strip()
    for p in _NAME_PREFIX:
        if s.startswith(p):
            s = s[len(p) :]
    return s


@dataclass
class RepealHit:
    law: str
    successor: str
    part: str

    def message(self) -> str:
        return (
            f"《{self.law}》已于 2021 年 1 月 1 日随民法典施行而废止，"
            f"相关内容并入《{self.successor}》{self.part}。"
            f"不得将其作为现行有效依据，请改用《民法典》对应条文并重新引用。"
        )


def check_law(law: str) -> RepealHit | None:
    key = normalize_law_name(law)
    hit = REPEALED_MAP.get(key)
    if not hit:
        return None
    return RepealHit(law=key, successor=hit[0], part=hit[1])
