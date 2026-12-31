import pytest

from app.loop.grounded_evidence import brief


@pytest.mark.parametrize("disabled", ["FAIR", "GROUNDED", "FOCUSED", None])
def test_same_budget_on_visible_ids_only(monkeypatch, disabled):
    for flag in ("FAIR", "GROUNDED", "FOCUSED"):
        monkeypatch.setenv("CIVIL_QA_" + flag, "1")
    if disabled:
        monkeypatch.delenv("CIVIL_QA_" + disabled)
    monkeypatch.delenv("CIVIL_QA_RANKED_BRIEF", raising=False)
    texts = {
        "无效ID": "押金",
        "《示例法》#第1条": "",
        "《示例法》#第2条": "收款方应当退还担保款。",
        "《示例法》#第3条": "押金应当及时退还。",
    }
    old = brief("押金", texts)
    assert old.endswith("《示例法》第3条（规则）")
    monkeypatch.setenv("CIVIL_QA_RANKED_BRIEF", "1")
    new = brief("押金", texts)
    assert new == (old if disabled else old.replace("第3条", "第2条"))
    assert brief("你好", texts) == ""
    assert brief("押金", {}) == ""
