"""Tests use synthetic facts and local corpus rules, never evaluation items."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.verify.anchor import NUM_RE
from app.verify.grounded_money import check_money, guidance

DEPOSIT = "我买了车，总价8万元，实际交付了2万元定金，卖方拒绝交货，我能要求双倍返还4万元吗？"
FRAUD = "我花了69.95元买了外套，商家以次充好，存在欺诈，如何赔偿？"
CAP, PENALTY, CONSUMER = "《民法典》#第586条", "《民法典》#第587条", "《消费者权益保护法》#第55条"


@pytest.fixture(scope="module")
def laws():
    source = Path(__file__).resolve().parents[1] / "data/local-hybrid/index/articles.jsonl"
    if not source.exists():
        pytest.skip("local hybrid corpus unavailable")
    return {
        a["id"]: a["text"]
        for a in map(json.loads, source.read_bytes().splitlines())
        if a["id"] in (CAP, PENALTY, CONSUMER)
    }


@pytest.mark.parametrize("suffix", ["更正，刚才的价格不对。", "实际上没付款。", "其实未支付。", "实际已退款。"])
def test_retracted_payment(laws, suffix):
    assert not guidance("我花了300元购买了假货，" + suffix, laws)


@pytest.mark.parametrize(
    "q, parts",
    [
        (DEPOSIT, ("80000元×20%=16000元", "16000元×2=32000元", "20000元-16000元=4000元", "32000元+4000元=36000元")),
        (DEPOSIT.replace("2万元", "1万元"), ("10000元×2=20000元",)),
        (DEPOSIT.replace("2万元", "1.6万元"), ("16000元×2=32000元",)),
        ("我订了一台机器，总价15100元，交了2500元定金。卖方拒绝发货，能双倍返还吗？", ("2500元×2=5000元",)),
        (FRAUD, ("69.95元×3=209.85元", "500元")),
        (FRAUD.replace("69.95元", "200.01元"), ("200.01元×3=600.03元",)),
        ("我购买了鞋子，实付520元，发现是假货，能要求增加赔偿吗？", ("520元×3=1560元",)),
    ],
)
def test_conditional_proof_is_recomputed_and_masks_only_numbers(laws, q, parts):
    proof = guidance(q, laws)
    assert proof and all(x in proof for x in parts)
    answer = "需要核实事实。\n" + proof + "\n还应保留凭证。"
    masked, count, error = check_money(answer, q, laws)
    assert not error and count == len(NUM_RE.findall(proof)) > 0
    assert len(answer) == len(masked) and not NUM_RE.search(masked)
    assert masked.startswith("需要核实事实。") and masked.endswith("还应保留凭证。")
    assert "《" in masked and "条" in masked


@pytest.mark.parametrize(
    "q",
    [
        DEPOSIT.replace("定金", "订金"),
        DEPOSIT.replace("实际交付了", "约定支付"),
        DEPOSIT.replace("实际交付了", "未实际交付"),
        DEPOSIT.replace("实际交付了", "假设我交了"),
        DEPOSIT.replace("总价8万元", "总价不明"),
        DEPOSIT.replace("8万元", "1.01元"),
        DEPOSIT.replace("卖方拒绝交货", "还付了100元押金"),
        DEPOSIT.replace("8万元", "8万元左右"),
        DEPOSIT.replace("实际交付了", "对方实际交付了"),
        DEPOSIT.replace("卖方拒绝交货", "是我反悔"),
        FRAUD.replace("我花了", "如果我花了"),
        FRAUD.replace("69.95元", "69.955元"),
        FRAUD.replace("外套", "食品"),
        FRAUD.replace("我花了", "我打算花"),
        FRAUD.replace("我花了", "我的损失是"),
        FRAUD.replace("外套", "外套，另付17元运费"),
        FRAUD.replace("69.95元", "0元"),
        FRAUD.replace("外套", "外套，后来发现没有欺诈"),
        "我花了450元购买皮鞋，质量有问题如何退换？",
        "有人说消费欺诈赔500元，是真的吗？",
    ],
)
def test_unsupported_or_ambiguous_is_not_licensed(laws, q):
    assert guidance(q, laws) == ""
    answer = "必须返还500元。"
    assert check_money(answer, q, laws)[:2] == (answer, 0)


@pytest.mark.parametrize(
    "q, old, new",
    [
        (DEPOSIT, "32000元+4000元=36000元", "32000元+4000元=40000元"),
        (DEPOSIT, "16000元×2=32000元", "20000元×2=40000元"),
        (DEPOSIT, "80000元×20%=16000元", "80000元×25%=20000元"),
        (DEPOSIT, "收受方", "给付方"),
        (DEPOSIT, "不能实现", "能实现"),
        (FRAUD, "500元", "400元"),
        (FRAUD, "×3=", "×2="),
        (FRAUD, "增加赔偿", "赔偿总额"),
    ],
)
def test_tampered_statement_fails(laws, q, old, new):
    proof = guidance(q, laws)
    assert old in proof
    changed = proof.replace(old, new)
    masked, count, feedback = check_money(changed, q, laws)
    assert masked == changed and not count and feedback


@pytest.mark.parametrize("q, key", [(DEPOSIT, CAP), (DEPOSIT, PENALTY), (FRAUD, CONSUMER)])
def test_requires_actual_articles_and_body_reference(q, key, laws):
    proof = guidance(q, laws)
    for other in ({k: v for k, v in laws.items() if k != key}, dict(laws, **{key: "此条没有相关规则"})):
        assert not guidance(q, other)
        assert check_money(proof, q, other)[:2] == (proof, 0)
    no_cite = proof.replace(key.replace("#", ""), "")
    assert check_money(no_cite, q, laws)[:2] == (no_cite, 0)


def test_no_global_exemption_or_negated_proof(laws):
    proof = guidance(FRAUD, laws)
    for text in ("不应采信以下内容：" + proof, proof + proof, proof + "因此赔偿总额为500元。"):
        assert check_money(text, FRAUD, laws)[:2] == (text, 0)
    ans = proof + "必须在10日内起诉。"
    masked, count, _ = check_money(ans, FRAUD, laws)
    assert count and masked.endswith("必须在10日内起诉。")
    assert check_money("我只退价款69.95元。", FRAUD, laws)[1] == 0
    assert check_money("与赔偿无关。", FRAUD, laws) == ("与赔偿无关。", 0, "")


@pytest.mark.parametrize(
    "q, answer",
    [
        (DEPOSIT, "卖方必须双倍返还40000元。"),
        (DEPOSIT, "可要求双倍返还4万元。"),
        (DEPOSIT, "定金上限为2万元。"),
        (DEPOSIT, "如果对方违约，可以按全部实交额翻倍。"),
        (FRAUD, "商家增加赔偿为69.95元。"),
        (FRAUD, "假设存在欺诈，增加赔偿5000元。"),
    ],
)
def test_explicit_unsupported_summary_cannot_borrow_question_values(laws, q, answer):
    masked, count, error = check_money(answer, q, laws)
    assert masked == answer and count == 0 and error


def test_quoted_question_is_not_a_calculation(laws):
    text = "你问能否双倍返还4万元？还需确认合同目的是否能实现。"
    assert check_money(text, DEPOSIT, laws) == (text, 0, "")


@pytest.mark.parametrize(
    "question",
    [
        "我花了300元买了东西，但没有欺诈。",
        "我花了300元买了东西，但没 有欺诈。",
        "我花了300元买了东西，却不是假货。",
        "我花了300元买了东西，卖家是假货的受害人，另付五十元。",
        "我花了300元买了东西，有人说是食品假货。",
        "我花了300元买了东西，检查发现并无欺诈。",
        "我花了300元买了东西，怀疑售假，另有20元检测费。",
    ],
)
def test_unsupported_consumer_questions_have_no_guidance(laws, question):
    assert not guidance(question, laws)


@pytest.mark.parametrize("q, old, new", [
    (DEPOSIT, "36000元", "36000.00元"),
    (DEPOSIT, "元×20%=", "元 × 20% ＝ "),
    (DEPOSIT, "元+4000元", "元\t+\t4000.0元"),
    (FRAUD.replace("69.95", "69.9"), "69.9元", "69.90元"),
])
def test_equivalent_money_notation_retains_offsets(laws, monkeypatch, q, old, new):
    proof = guidance(q, laws)
    variant = proof.replace(old, new)
    assert variant != proof
    tail = "尚需确认是否超过10日。"
    answer = variant + tail
    monkeypatch.delenv("CIVIL_QA_MONEY_FORMAT", raising=False)
    assert check_money(answer, q, laws)[:2] == (answer, 0)
    monkeypatch.setenv("CIVIL_QA_MONEY_FORMAT", "1")
    masked, count, error = check_money(answer, q, laws)
    assert not error and count == len(NUM_RE.findall(proof)) > 0
    assert len(masked) == len(answer) and masked[len(variant):] == tail
    assert not NUM_RE.search(masked[:len(variant)])


@pytest.mark.parametrize("old, new", [
    ("36000元", "36000.01元"), ("36000元", "36000.000元"), ("36000元", "36 000元"),
    ("元×2=", "元 × 3＝"), ("×20%", "× 21%"), ("×20%", "×\n20%"),
    ("合同目的不能实现", "合同目的能实现"), ("第587条", "第588条"),
])
def test_format_never_changes_values_sources_or_conditions(laws, monkeypatch, old, new):
    monkeypatch.setenv("CIVIL_QA_MONEY_FORMAT", "1")
    proof = guidance(DEPOSIT, laws)
    assert old in proof
    answer = proof.replace(old, new).replace("=", "＝")
    masked, count, error = check_money(answer, DEPOSIT, laws)
    assert error and not count and masked == answer


@pytest.mark.parametrize("q, statement", [
    (DEPOSIT, "即使仍能实现合同目的，也应照此给付。"),
    (DEPOSIT, "即便合同目的仍然能够实现，也可以要求双倍返还。"),
    (DEPOSIT, "即使未实际交付定金，仍应按上述金额返还。"),
    (FRAUD, "即使经营者没有欺诈行为，也可主张增加赔偿。"),
    (FRAUD, "即使不构成欺诈，也可照此计算。"),
])
def test_explicit_conflict_before_or_after_proof(laws, monkeypatch, q, statement):
    proof = guidance(q, laws)
    for answer in (statement + proof, proof + statement):
        monkeypatch.delenv("CIVIL_QA_MONEY_CONFLICT", raising=False)
        assert check_money(answer, q, laws)[1] > 0
        monkeypatch.setenv("CIVIL_QA_MONEY_CONFLICT", "1")
        masked, count, error = check_money(answer, q, laws)
        assert error and not count and masked == answer


@pytest.mark.parametrize("q, statement", [
    (DEPOSIT, "若仍能实现合同目的，不能据此要求双倍返还。"),
    (DEPOSIT, "若仍能实现合同目的，不应照此给付。"),
    (DEPOSIT, "合同目的仍能实现的，可以另行主张违约损失。"),
    (FRAUD, "即使不构成欺诈，也可以要求退货。"),
    (FRAUD, "若没有欺诈行为，不应主张增加赔偿。"),
    (FRAUD, "请核实经营者是否构成欺诈。"),
])
def test_proof_allows_cautions_and_distinct_claims(laws, monkeypatch, q, statement):
    monkeypatch.setenv("CIVIL_QA_MONEY_CONFLICT", "1")
    answer = guidance(q, laws) + statement
    _, count, error = check_money(answer, q, laws)
    assert count and not error
