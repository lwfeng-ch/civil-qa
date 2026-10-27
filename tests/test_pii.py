from app.security.pii import mask


def test_mask_phone():
    out, kinds = mask("我手机13800138000，随时联系")
    assert out == "我手机[手机号]，随时联系"
    assert kinds == ["手机号"]


def test_mask_id_card_with_valid_checksum():
    # 11010519491231002X 是校验位合法的样例号
    out, kinds = mask("身份证11010519491231002X请核对")
    assert "[身份证号]" in out
    assert "11010519491231002X" not in out
    assert "身份证号" in kinds


def test_mask_amount_is_not_phone():
    out, _ = mask("借款本金13500000000元，到期未还")
    assert out == "借款本金13500000000元，到期未还"


def test_mask_case_number_untouched():
    out, _ = mask("案号（2021）京0105民初12345号")
    assert out == "案号（2021）京0105民初12345号"


def test_bank_card_not_misjudged_as_id_card():
    out, kinds = mask("卡号622202123456789012")
    assert out == "卡号[银行卡号]"
    assert kinds == ["银行卡号"]


def test_mask_email_and_plain_text():
    out, kinds = mask("邮箱 zhangsan@example.com")
    assert out == "邮箱 [邮箱]"
    assert kinds == ["邮箱"]
    assert mask("房东不退押金怎么办？") == ("房东不退押金怎么办？", [])


def test_mask_does_not_leak_original_in_types():
    out, kinds = mask("13800138000")
    assert out == "[手机号]"
    assert all(not k.isdigit() for k in kinds)
