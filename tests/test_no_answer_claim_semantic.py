"""`is_no_answer_claim` 的语义判据：真值表 + 开关等价性 + 出口语义守卫。

## 为什么要这份测试（本文件即 bug 的复现脚本）

`app/verify/verdict.py` 原判据是**全文正则匹配**：

    return any(re.search(p, NO_ANSWER_PATTERNS) for p in ...)

它把「文本里出现『未找到 / 无法确定』」等同于「这份答案在拒答」。而民事法律
答案里这两个词几乎总在描述**案件事实的条件分支**，于是真值表整体判反。

真值表（2026-12-13 本轮实跑，旧实现 5/5 返回 True）：

| # | 答案 | 旧判据 | 应有 |
|---|------|--------|------|
| 1 | 如果物业未找到具体抛物人，根据《民法典》第1254条，可能加害的建筑物使用人应当给予补偿。 | True | False |
| 2 | 若对方未找到遗嘱原件，应提供其他证据证明遗嘱内容。 | True | False |
| 3 | 若你未找到书面合同，可通过转账记录证明租赁关系。 | True | False |
| 4 | 由于未找到明确约定，按照民法典第510条确定。 | True | False |
| 5 | 经检索，现行语料中未找到可直接支撑该问题的条文，本系统不对此作答。 | True | True |

第 1 行就是 T51 的真实答案形态。后果链有轨迹证据
（`logs/eval20/traces.eval20-g2.jsonl`，session 5ea15da32801）：
模型答出约 940 字正确内容（引《民法典》第942/1254条）→ 命中的只有
「若…无法确定具体侵权人」「若…无法查明」这类条件句 → `no_answer` 打回 →
模型逐字重交 → `repeated_answer` 门控收口 → `give_up`。
即：打回的唯一依据，是答案**正确描述了法条的适用条件**。

## 全量轨迹量化（同一轮，`logs/**/*.jsonl`）

- 被判 `no_answer` 的提交答案去重后 80 条，长度 > 120 字的 131/157 次提交、
  带条号引用的 124/157 次 —— 绝大多数是实质作答；
- 真正拒答的短形态只有两种（13 字「抱歉，我无法回答这个问题。」、
  18 字「现有语料中未找到可支撑该问题的条文。」）。

## 断言结构

1. `test_truth_table` —— 上表 5 条逐条钉住（核心产出）；
2. `test_legacy_when_switched_off` —— 开关显式关闭时**逐位等于**旧实现；
3. `test_new_true_is_subset_of_old_true` —— 新判据的 True 集合是旧集合的真子集，
   即本次改动只会**撤销**误判，不可能新造一个「声称无答案」的指控；
4. `test_legitimate_refusal_still_gives_up` —— 真拒答仍走 `give_up` +
   `legitimate_refusal`，出口语义没被修坏；
5. 反例族群：语料自指的长实质答案、条件句、系统自指、超长真拒答（剩余风险留档）。
"""
from __future__ import annotations

import re

import pytest

from app.config import VerifyConfig
from app.corpus.parser import Article
from app.verify.verdict import (
    NO_ANSWER_MAX_CHARS,
    NO_ANSWER_PATTERNS,
    NO_ANSWER_SEMANTIC_ENV,
    Verifier,
    is_no_answer_claim,
    no_answer_semantic_on,
)

#: 真值表：(答案, 期望, 说明)。前 4 条是正常法律表述，第 5 条是真拒答。
TRUTH_TABLE = [
    (
        "如果物业未找到具体抛物人，根据《民法典》第1254条，可能加害的建筑物使用人应当给予补偿。",
        False,
        "T51 真实答案形态：条件分句 + 规范性结论，不是在声称无答案",
    ),
    (
        "若对方未找到遗嘱原件，应提供其他证据证明遗嘱内容。",
        False,
        "条件句描述当事人举证状态",
    ),
    (
        "若你未找到书面合同，可通过转账记录证明租赁关系。",
        False,
        "条件句 + 「可以」规范性论断",
    ),
    (
        "由于未找到明确约定，按照民法典第510条确定。",
        False,
        "「由于」因果分句描述适用前提",
    ),
    (
        "经检索，现行语料中未找到可直接支撑该问题的条文，本系统不对此作答。",
        True,
        "真拒答：主语是本系统，宾语是「不对此作答」",
    ),
]


def _legacy(text: str) -> bool:
    """改动前的原判据（全文正则）。仅供等价性对照，不参与生产路径。"""
    return any(re.search(p, text) for p in NO_ANSWER_PATTERNS)


@pytest.fixture(autouse=True)
def _default_on(monkeypatch):
    """本文件断言「默认开」的语义判据；显式清掉外部环境的开关值。"""
    monkeypatch.delenv(NO_ANSWER_SEMANTIC_ENV, raising=False)


# ---------------- 1. 真值表（核心产出） ----------------


@pytest.mark.parametrize("answer,expected,why", TRUTH_TABLE, ids=[f"case{i}" for i in range(1, 6)])
def test_truth_table(answer, expected, why):
    assert is_no_answer_claim(answer) is expected, why


def test_truth_table_was_all_true_before_fix():
    """反事实守卫：旧实现在这 5 条上**全部**返回 True —— 这正是 bug 本身。

    若哪天有人把判据改回全文匹配，上面的真值表会红，本用例会绿——
    两者一起指明了「回退」这条路。
    """
    assert all(_legacy(a) for a, _, _ in TRUTH_TABLE)


# ---------------- 2. 开关关闭时逐位等于改动前 ----------------


SAMPLES_FOR_EQUIVALENCE = [
    a for a, _, _ in TRUTH_TABLE
] + [
    "抱歉，我无法回答这个问题。",
    "现有语料中未找到相关条文，无法回答。",
    "现有语料中未找到可支撑该问题的条文。",
    "对方应当承担违约责任",
    "定金和订金是两个不同的法律概念，不能混用。",
    "无法确定",
    "没有相关法条",
    "",
    "   ",
]


def test_legacy_when_switched_off(monkeypatch):
    """`CIVIL_QA_NO_ANSWER_SEMANTIC=0` 时与改动前逐位相同（无回归）。"""
    monkeypatch.setenv(NO_ANSWER_SEMANTIC_ENV, "0")
    assert no_answer_semantic_on() is False
    for text in SAMPLES_FOR_EQUIVALENCE:
        assert is_no_answer_claim(text) == _legacy(text), text


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "", "   "])
def test_switch_on_values(monkeypatch, value):
    monkeypatch.setenv(NO_ANSWER_SEMANTIC_ENV, value)
    assert no_answer_semantic_on() is True


@pytest.mark.parametrize("value", ["0", "false", "no", "off", "FALSE", " off "])
def test_switch_off_values(monkeypatch, value):
    monkeypatch.setenv(NO_ANSWER_SEMANTIC_ENV, value)
    assert no_answer_semantic_on() is False


# ---------------- 3. 只撤销、不新增指控 ----------------


def test_new_true_is_subset_of_old_true():
    """语义判据的 True 集合必须是旧判据 True 集合的子集。

    这条性质是本次改动的安全边界：新判据每一条 True 路径都以「命中旧正则」
    为前提（见 `_semantic_no_answer_claim` 的正则遍历结构），因此不可能凭空
    造出一项旧实现看不见的指控 —— 那会引入全新的打回来源，属于不可归因行为。
    """
    for text in SAMPLES_FOR_EQUIVALENCE:
        if is_no_answer_claim(text):
            assert _legacy(text), text


# ---------------- 4. 出口语义：真拒答仍要 give_up + legitimate_refusal ----------------


def _article(no: int, text: str) -> Article:
    return Article(
        law="中华人民共和国民法典",
        law_abbr="民法典",
        article_no=no,
        article_no_cn=str(no),
        text=text,
    )


class StubRetriever:
    """只实现校验层用到的最小只读接口（与 tests/test_verify.py 同构）。"""

    def __init__(self, arts):
        self.arts = {a.article_no: a for a in arts}
        self.by_no = self.arts
        self.by_id = {a.id: a for a in arts}

    def exists(self, law_abbr: str, no: int) -> bool:
        a = self.arts.get(no)
        return a is not None and a.law_abbr == law_abbr

    def get(self, article_id: str):
        return self.by_id.get(article_id)


ART_510 = _article(510, "合同生效后，当事人就质量、价款或者报酬、履行地点等内容没有约定或者约定不明确的，可以协议补充。")
ART_942 = _article(942, "物业服务人应当按照约定和物业的使用性质，妥善维修、养护、清洁、绿化和经营管理物业服务区域内的业主共有部分。")
ART_1254 = _article(
    1254,
    "禁止从建筑物中抛掷物品。从建筑物中抛掷物品或者从建筑物上坠落的物品造成他人损害的，"
    "由侵权人依法承担侵权责任；经调查难以确定具体侵权人的，除能够证明自己不是侵权人的外，"
    "由可能加害的建筑物使用人给予补偿。物业服务企业等建筑物管理人应当采取必要的安全保障措施防止前款规定情形的发生。",
)


@pytest.fixture
def retriever():
    return StubRetriever([ART_510, ART_942, ART_1254])


def test_legitimate_refusal_still_gives_up(retriever):
    """检索后确无依据的真拒答：仍是 give_up + legitimate_refusal。"""
    v = Verifier(retriever, VerifyConfig())
    res = v.verify(
        "现有语料中未找到相关条文，无法回答。", evidence_ids=set(), ever_searched=True
    )
    assert res.status == "give_up"
    assert res.step == "no_answer"
    assert "legitimate_refusal" in res.checks


def test_refusal_without_search_still_pushed_back(retriever):
    """未检索即拒答：仍然是 retry，不是 give_up（该出口语义未变）。"""
    v = Verifier(retriever, VerifyConfig())
    res = v.verify("抱歉，我无法回答。", evidence_ids=set(), ever_searched=False)
    assert res.status == "retry"
    assert res.step == "no_answer"


def test_t51_shaped_answer_is_not_pushed_back_as_no_answer(retriever):
    """T51 形态：条件句 + 引用，必须走完判定树，不能被 no_answer 拦在第二步。"""
    v = Verifier(retriever, VerifyConfig())
    ans = (
        "如果高空抛物无法查明侵权人，物业在未采取必要安全保障措施的情况下，需要承担相应的侵权责任。\n\n"
        "根据《民法典》第1254条，物业服务企业等建筑物管理人应当采取必要的安全保障措施。"
        '<ref id="《民法典》#第1254条"/>'
    )
    res = v.verify(ans, evidence_ids={"《民法典》#第1254条"}, ever_searched=True)
    assert res.step != "no_answer"
    assert "no_answer_claim" not in res.checks
    assert res.status == "pass"


def test_substantive_answer_mentioning_corpus_is_not_refusal():
    """反例：606 字的订金/定金实体作答提到「检索语料」，不许判成拒答。

    这条来自真实轨迹抽检（`logs/eval/**`）。它是「语料自指」这一族的存在理由
    与边界证据：提到语料 ≠ 声称无答案，仍须过「短 / 无引用 / 无规范性论断」
    三道收口。
    """
    ans = (
        "定金和订金是两个不同的法律概念，不能混用。\n\n"
        "结论：定金在《民法典》中有明确的法律定义和担保效力，适用法定的“定金罚则”；"
        "订金在现有检索语料中没有直接的法律条文依据，不能自动适用定金的双倍返还等法定后果。"
        "\n\n具体区别如下：\n1. 法律性质不同。定金是担保方式，订金是预付款。\n"
        "2. 法律后果不同。定金适用定金罚则，订金一般只能要求返还。"
    )
    assert len(ans) > NO_ANSWER_MAX_CHARS
    assert is_no_answer_claim(ans) is False


# ---------------- 5. 条件句豁免 / 系统自指 / 剩余风险 ----------------


@pytest.mark.parametrize(
    "answer",
    [
        "若无法确定侵权人，由可能加害的建筑物使用人给予补偿。",
        "如果无法查明抛物人，物业应当承担相应责任。",
        "假如对方未找到遗嘱原件，可以提供其他证据。",
        "一旦无法确定责任人，应当先向物业主张。",
        "由于没有找到书面约定，按照交易习惯确定。",
        "倘若未检索到相关条文，可按合同目的解释。",
        "未找到具体抛物人的，由可能加害的建筑物使用人补偿。",
        "无法确定侵权人时，由可能加害的建筑物使用人补偿。",
    ],
)
def test_conditional_clauses_are_exempt(answer):
    """假设/因果语气描述的是案件条件，不是「库里有/没有」的断言。"""
    assert is_no_answer_claim(answer) is False


def test_system_self_ref_is_flagged_at_any_length():
    """「本系统 + 拒答动作/库内对象」是出口声明，与答案长度无关。

    这条守的是 give_up 模板本身（`verdict.py` ② 里的 113 字模板）：它是
    「经检索，现行语料…中未找到…条文…本系统不对此问题作答」，靠第 ① 步
    判 True，不能依赖长度收口（模板长度会随语料法名列表增长）。
    """
    template = (
        "经检索，现行语料（《民法典》及已收录单行法）中未找到可直接支撑该问题的条文。"
        "为避免给出无依据的回答，本系统不对此问题作答。建议补充事实细节，或咨询执业律师。"
    )
    assert len(template) < NO_ANSWER_MAX_CHARS  # 模板本身就该被识别，不靠长度兜底
    assert is_no_answer_claim(template) is True

    # 长的实质论证 + 末尾「本系统 + 语料」的出口声明：长度不该救它。
    long_answer = "《民法典》第1254条规定了高空抛物的责任分配。" * 20 + "本系统在现行语料中未找到支持该问题的条文。"
    assert len(long_answer) > NO_ANSWER_MAX_CHARS
    assert is_no_answer_claim(long_answer) is True


def test_pure_answer_refusal_without_legacy_hit_stays_false():
    """**剩余风险留档**：「本系统不对此问题作答」单说不含任何旧模式，判 False。

    这是「新判据只撤销、不新增」这条性质的直接推论：旧实现里
    `NO_ANSWER_PATTERNS` 没有「不作答」这一支，所以单说这句话的答案从来
    不会被 ② 拦。本次修 bug 不去扩张指控面，这类答案仍然落 ⑤ 零引用分支
    （`no_citation` 打回，retry 后仍不合格则 `retry_exhausted`），
    只是归因不是 `legitimate_refusal`。要收口它须另开一票（改模式表会
    破坏上面的子集性质，不在本次范围内）。
    """
    assert _legacy("本系统不对此问题作答。") is False
    assert is_no_answer_claim("本系统不对此问题作答。") is False


def test_bare_system_mention_is_not_a_refusal():
    """只有「本系统」而没有库内对象/拒答动作时不算拒答（防新造指控）。

    反例形态：「本系统认为未找到具体侵权人时应由…补偿」是在陈述规则。
    """
    ans = "本系统认为未找到具体侵权人时应由可能加害的建筑物使用人补偿。"
    assert is_no_answer_claim(ans) is False


@pytest.mark.parametrize(
    "answer",
    [
        "抱歉，我无法回答这个问题。",
        "对不起，无法确定相关条文。",
        "现有语料中未找到可支撑该问题的条文。",
    ],
)
def test_short_refusal_forms_still_detected(answer):
    """实测去重后仅剩的真拒答短形态，必须继续被识别。"""
    assert is_no_answer_claim(answer) is True


def test_remaining_risk_long_refusal_is_documented():
    """**剩余风险留档（负结论）**：长 + 带引用 + 含拒答字样的答案不再判拒答。

    这是刻意的取舍，不是遗漏：实测 157 次 no_answer 打回里，>120 字的有 131 次、
    带引用的有 124 次，全部是实质作答；长形态的真拒答在全量轨迹里出现 0 次。
    若将来出现「长篇讨论 + 末尾声明无答案」的形态，它不会走 `legitimate_refusal`，
    而是落到 ④ 锚定/零引用分支（该分支仍会打回，不会静默放行）——代价是
    refusal 归因退化为 `verification_failed`，不会变成错误答案出口。
    """
    ans = (
        "关于高空抛物，《民法典》第1254条规定由侵权人承担责任；"
        '经调查难以确定具体侵权人的，由可能加害的建筑物使用人给予补偿。<ref id="《民法典》#第1254条"/>'
        "此外，《民法典》第942条规定物业服务人负有维护物业服务区域内基本秩序的义务，"
        "未采取必要安全保障措施的应当承担相应的侵权责任。<ref id=\"《民法典》#第942条\"/>"
        "但就本问题而言，现有语料中未找到可直接支撑的条文。"
    )
    assert len(ans) > NO_ANSWER_MAX_CHARS
    assert is_no_answer_claim(ans) is False
