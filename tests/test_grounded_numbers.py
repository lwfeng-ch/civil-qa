"""Synthetic provenance examples, never derived from evaluation cases."""

from types import SimpleNamespace

import pytest

from app.verify.anchor import NUM_RE, AnchorReport, check_numbers
from app.verify.fact_numbers import reconcile
from app.verify.grounded_numbers import reconcile_numbers


@pytest.mark.parametrize(
    "suffix",
    ["但实际没给钱。", "但上述情况是假的。", "是否属实还不清楚。", "其实未支付。", "或3000元。", "我又支付了800元。"],
)
def test_disputed_or_multiple(suffix):
    assert run("我支付了200元，" + suffix, "你支付了200元。").missing_numbers


def test_legal_role():
    assert run("我支付了300元。", "你支付了300元，这是最低赔款。").missing_numbers


def run(q, a, text=""):
    src = {"sample": text} if text else {}
    report = AnchorReport(missing_numbers=check_numbers(a, [], exempt_question_numbers=False))
    if src:
        report.ok = [SimpleNamespace(ref=SimpleNamespace(id="sample", start=a.index("《"), raw="《示例》第9条"))]
    reconcile(a, q, report, src, NUM_RE)
    reconcile_numbers(a, q, report, src, NUM_RE)
    return report


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("我交了1.25万定金，卖家反悔了怎么办？", "你已支付12500元定金。"),
        ("我付了定金2700块钱。", "您实际交付的定金为2700元。"),
        ("我转账820元，尚未收到东西。", "据你描述，你转账了820块。"),
        ("我付了1.8万元房租。", "你支付了18000元租金。"),
        ("我儿子今年11岁，怎么处理？", "您的儿子目前11周岁。"),
        ("我的孩子现在9岁。", "你孩子的年龄为9周岁。"),
        ("我现在23周岁。", "你今年23岁。"),
        ("我买了一台电脑，合同总价是2.9万。", "合同总价为29000元。"),
        ("我借入1.6万元。", "你借入了16000元。"),
        ("我离婚已经7年了，怎么办？", "您已离婚7年。"),
        ("双方分居了8个月。", "双方已分居8个月。"),
        ("我付了2100元押金。", "你支付的押金是2100元，后续需要核实合同。"),
        ("我实付52.35元货款。", "你已支付了52.35元货款。"),
        ("我女儿今年7岁。", "据您所述，您女儿7周岁。"),
        ("我付了1万块钱。", "你已支付10000元。"),
        ("我付了650块，能要求退款吗？", "你已支付650元。"),
        ("我给了1.35万彩礼，是否可以返还？", "您支付了13500元彩礼。"),
    ],
)
def test_positive(question, answer):
    result = run(question, answer)
    assert not result.missing_numbers and result.fact_number_count == 1


@pytest.mark.parametrize(
    "answer",
    [
        "你应当支付3200元。",
        "赔偿额为3200元。",
        "建议你支付3200元。",
        "你支付了3200元吗？",
        "对方支付了3200元。",
        "你收到了3200元。",
        "你的退款为3200元。",
        "你支付了3200元定金。",
        "你的法定支付上限为3200元。",
        "你支付了3200元以上。",
        "你支付了3200万元。",
        "你实际支付3201元。",
        "你支付了-3200元。",
        "你支付了3200元×2。",
        "若你支付了3200元。",
        "假设属实，你支付了3200元。",
        "按规定，你支付3200元。",
        "按此计算，你支付3200元。",
        "结论是你应付3200元。",
        "至于对方，你支付的赔偿款为3200元。",
        "你支付了3200元，属于法定上限。",
        "你支付了3200元，还是500元？",
        "你支付了3200\n元。",
        "你尚未支付3200元。",
    ],
)
def test_no_other_use(answer):
    assert run("我付了3200元。", answer).missing_numbers


@pytest.mark.parametrize("answer", ["你支付3200元。", "你交付3200元。", "你付3200元，事情就能解决。"])
def test_imperatives_lose_the_fact_exemption(answer):
    assert run("我付了3200元。", answer).missing_numbers


def test_ambiguous_offer_is_not_proof_of_payment():
    assert run("我支付3200元，可以吗？", "你已支付3200元。").missing_numbers


@pytest.mark.parametrize(
    "q",
    [
        "我要付3200元。",
        "我支付了3200元吗？",
        "需要支付3200元吗？",
        "我应付3200元。",
        "我没付3200元。",
        "假如我付了3200元。",
        "假设这样，我付了3200元。",
        "我付了3200元左右。",
        "我付了3200元，还是3300元？",
        "我付了3200元。更正，是3000元。",
        "我付了3200元。不是3200元，是320元。",
        "我付了-3200元。",
        "你支付了3200元。",
        "我付了定金3200元，能否主张双倍？",
        "我付了13200元。",
        "我付了3200元至3500元。",
        "我付了3200元，其实还没有付。",
        "我付了3200元，尚未付款。",
        "我付了3200元，或者是3300元。",
        "我付了3200元，以上说法不实。",
    ],
)
def test_no_uncertain_fact(q):
    assert run(q, "你支付了3200元。").missing_numbers


@pytest.mark.parametrize(
    ("q", "a"),
    [
        ("我女儿11岁。", "你儿子11岁。"),
        ("我女儿11岁。", "你今年11岁。"),
        ("我女儿11岁。", "法定门槛为11周岁。"),
        ("我借入880元。", "你借出880元。"),
        ("我支付500元订金。", "你支付500元定金。"),
        ("我离婚2年。", "诉讼时效为2年。"),
        ("我离婚2年。", "你结婚2年。"),
        ("我已分居60天。", "你已分居2个月。"),
        ("我付了500元定金。", "你支付500元违约金。"),
        ("我花了2.34万。", "你支付23400元。"),
        ("我付了500元。", "你支付500元，应当双倍返还。"),
    ],
)
def test_role_drift(q, a):
    assert run(q, a).missing_numbers


def test_repeated_number_does_not_license_conclusion():
    r = run("我交了定金670元。", "法定上限为670元。保证金最高金额500元。你支付了670元定金。")
    assert r.missing_numbers == ["670元", "500元"] and r.fact_number_count == 1
    r = run("我交了定金670元。", "你支付了670元定金。法定上限为670元。")
    assert r.missing_numbers == ["670元"] and r.fact_number_count == 1
    r = run("我付了720元。", "你提到：“我付了720元”。你应支付720元。")
    assert r.missing_numbers == ["720元"] and r.fact_number_count == 1


@pytest.mark.parametrize(
    ("a", "text"),
    [
        ("据《示例》第9条，特别给付为本金的3倍。", "特别给付为本金的三倍。"),
        ("按《示例》第9条，最低金额为500元。", "有明确约定的，最低金额为五百元。"),
    ],
)
def test_exact_rule(a, text):
    r = run("", a, text)
    assert not r.missing_numbers and r.source_number_count == 1


@pytest.mark.parametrize(
    "a",
    [
        "据《示例》第9条，最低金额为500元。",
        "据《示例》第9条，最高金额为550元。",
        "据《示例》第9条，最高金额为五分之500元。",
        "据《示例》第9条。最高金额为500元。",
        "据《示例》第9条，最高金额为500万元。",
        "据《示例》第9条，最高金额为500元至600元。",
    ],
)
def test_wrong_rule(a):
    assert run("", a, "最高金额为五百元。").missing_numbers


@pytest.mark.parametrize("question, answer, rejected", [
    ("我付了520元，实际转账了620元。", "你支付了520元。", ["520元"]),
    ("我付了520元，实际付了620元。", "您提到：“实际付了620元”。", ["620元"]),
    ("我付了520元，实付六百二十元。", "您提到：“我付了520元”。", ["520元"]),
    ("我付了520元，实际支付金额为620元。", "您提到：“实际支付金额为620元”。", ["620元"]),
    ("我付了520元，实际金额为620元。", "你支付了520元。", ["520元"]),
    ("我付了520元，实际付款620元。", "您提到：“实际付款620元”。", ["620元"]),
    ("我付了520元，但实际支付了620元。", "您提到：“但实际支付了620元”。", ["620元"]),
    ("我支付了520元钱，实际付了620元。", "您提到：“我支付了520元钱”。", ["520元"]),
    ("我支付了520元钱，实际付了620元。", "已付620元。", ["620元"]),
    ("我付了520元，实际付了620元。合同总价8000元。", "合同总价为8000元。", []),
    ("我付了520元，我实际付了620元。对方付了750元。", "对方支付了750元。", []),
    ("我付了520元定金，实际付了620元定金。另付800元。", "你支付了520元定金。", ["520元"]),
    ("我付了520元，实际交付了0.052万元。", "你支付了520元。", []),
    ("我付了520元，实际付款0.052万元。", "你支付了520元。", []),
    ("我付了520元，对方实际付款620元。", "你支付了520元。", []),
    ("我付了520元房租，支付了620元定金。", "你支付了520元租金。", []),
])
def test_payment_conflict_is_checked_before_both_fact_routes(monkeypatch, question, answer, rejected):
    from app.verify.anchor import run_anchor

    for flag in ("FAIR", "FOCUSED", "GROUNDED"):
        monkeypatch.setenv("CIVIL_QA_" + flag, "1")
    report = run_anchor(answer, None, set(), question=question)
    assert report.missing_numbers == rejected
    assert report.fact_number_count == int(not rejected)
