# -*- coding: utf-8 -*-
"""P-4 守卫：剥离悬空引用后不得留下悬空连接词或连续标点。

为什么单独成文件（2026-12-13）：
P-4 的缺陷是「用户可见的语法硬伤」——T71 原文剥离后留下「第39条**和，**」。
原实现 `_strip_refs` 只有 `replace` + 空格压缩，仓库里**没有任何用例断言剥离后的
文本质量**（`tests/test_verify.py::test_dangling_ref_stripped` 只断言 citations 与
`res.stripped` 非空，不看正文）。本文件补的是「剥离后的正文是否可读」这一层。

反向守卫的必要性：
清理连接词的正则一旦放宽，就会吃掉正文里的正常并列（「甲方和乙方」「甲、乙双方」）。
故每个正向用例都配一条反向用例，钉住「不动正常并列」。
"""
from __future__ import annotations

import pytest

from app.config import VerifyConfig
from app.corpus.parser import Article
from app.verify.verdict import Verifier, _strip_refs


def _art(no: int, text: str = "条文正文") -> Article:
    return Article(
        law="中华人民共和国民法典",
        law_abbr="民法典",
        article_no=no,
        article_no_cn=str(no),
        text=text,
    )


class _Stub:
    def __init__(self, arts):
        self.by_no = {a.article_no: a for a in arts}
        self.by_id = {a.id: a for a in arts}

    def exists(self, law_abbr: str, no: int) -> bool:
        a = self.by_no.get(no)
        return a is not None and a.law_abbr == law_abbr

    def get(self, article_id: str):
        return self.by_id.get(article_id)

    def law_of_no(self, no: int):
        return "民法典"

    def owner_of(self, no: int):
        return "民法典"


# ---------------------------------------------------------------- 正向：悬空连接词必须被清掉


@pytest.mark.parametrize(
    ("answer", "drop", "must_not_contain"),
    [
        # T71 真实形态：并列引用其一悬空，剥离后留下「和，」
        (
            "根据《民法典》第586条和《民法典》第587条，可以主张。",
            ["《民法典》第586条"],
            ["和，", "和《民法典》"],
        ),
        # 同一形态的另一种读法：删右侧那条
        (
            "根据《民法典》第586条和《民法典》第587条，可以主张。",
            ["《民法典》第587条"],
            ["和，", "和《民法典》", "和，可以"],
        ),
        # 顿号并列
        (
            "依《民法典》第586条、第587条，可以主张。",
            ["《民法典》第586条"],
            ["、第", "依、"],
        ),
        # 以及
        (
            "根据《民法典》第586条以及《民法典》第587条处理。",
            ["《民法典》第586条"],
            ["以及《民法典》", "根据以及"],
        ),
        # 与
        (
            "依据《民法典》第586条与《民法典》第587条，可以主张。",
            ["《民法典》第586条"],
            ["与《民法典》", "依据与"],
        ),
    ],
)
def test_dangling_conjunction_removed(answer, drop, must_not_contain):
    out = _strip_refs(answer, drop)
    for bad in must_not_contain:
        assert bad not in out, f"剥离后仍含悬空连接词 {bad!r}：{out!r}"
    # 保留下来的条文必须原样还在（只删该删的）
    assert "第587条" in out or "第586条" in out
    assert "根据" in out or "依" in out


def test_no_double_punctuation_after_strip():
    out = _strip_refs("依《民法典》第586条、第587条，可以主张。", ["《民法典》第586条"])
    assert "，、" not in out
    assert "、、" not in out
    assert "、。" not in out


def test_real_t71_shape():
    """T71 的真实形态复现（`reports/diag20/g3.json` 的 stripped=['第53条']）。"""
    answer = "根据《著作权法》第39条和《著作权法》第53条，未经表演者许可，复制、发行录有其表演的录音制品。"
    out = _strip_refs(answer, ["《著作权法》第53条"])
    assert "和，" not in out
    assert "根据《著作权法》第39条，未经表演者许可" in out


# ---------------------------------------------------------------- 反向：正文并列不得被动


@pytest.mark.parametrize(
    "text",
    [
        "甲方和乙方应当协商解决。",
        "甲、乙双方可以约定。",
        "承租人与出租人之间的约定有效。",
        "该合同的权利以及义务一并转移。",
        "公司及股东均须承担责任。",
        "这涉及当事人与第三人之间的关系。",
    ],
)
def test_normal_coordination_untouched(text):
    """无引用可删时，正文里的正常并列必须逐字不变。"""
    assert _strip_refs(text, []) == text


@pytest.mark.parametrize(
    "text",
    [
        "甲方和乙方应依《民法典》第586条处理。",
        "甲、乙双方依照《民法典》第586条、第587条主张。",
    ],
)
def test_normal_coordination_kept_when_other_ref_stripped(text):
    """只删一条引用时，正文里的「和」「、」并列不得被连带清掉。"""
    out = _strip_refs(text, ["《民法典》第586条"])
    assert "甲方和乙方" in out or "甲、乙双方" in out


# ---------------------------------------------------------------- 端到端：Verifier 路径


def test_verifier_strip_path_has_no_dangling_conjunction():
    """走完整 Verifier：悬空引用被剥离后，答案正文不得含悬空连接词。

    586 必须**存在于语料**（否则走 `anchor_blocking` 打回而非剥离），
    只是不在 `evidence_ids` 里 —— 这才是「悬空」的定义。
    """
    retriever = _Stub([_art(586), _art(587)])
    v = Verifier(retriever, VerifyConfig())
    res = v.verify(
        "根据《民法典》第586条和《民法典》第587条，可以主张权利。",
        evidence_ids={"《民法典》#第587条"},
        ever_searched=True,
    )
    assert res.status == "pass"
    assert res.checks and any(c.startswith("dangling_stripped:") for c in res.checks)
    assert "和，" not in (res.answer or "")
    # citations 口径不变：仍只保留池内那条
    assert [c.article_id for c in res.citations] == ["《民法典》#第587条"]


def test_verifier_dangling_count_unchanged():
    """`dangling_stripped:N` 的 N 仍是 len(raws)，不受连接词清理影响。"""
    retriever = _Stub([_art(586), _art(587)])
    v = Verifier(retriever, VerifyConfig())
    res = v.verify(
        "依《民法典》第586条、第587条，可以主张。",
        evidence_ids={"《民法典》#第587条"},
        ever_searched=True,
    )
    assert "dangling_stripped:1" in res.checks
