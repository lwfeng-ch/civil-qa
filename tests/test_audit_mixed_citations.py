from hashlib import sha256

import pytest

from scripts import audit_mixed_citations as audit

A, B, C = [f"《示例法》#第{n}条" for n in range(1, 4)]
RA, RB = [key.replace("#", "") for key in (A, B)]
DOCS = {A: "寄存人可以随时领取交付保管的物品。", B: "承租人应当按照约定的期限支付租金。", C: "保密条文。"}


def test_positive_control_preserves_both_quotes():
    draft = audit.joint_draft(A, B, DOCS)
    assert draft == f"依{RA}与{RB}，寄存人可以随时领取交付保管的物品，承租人应当按照约定的期限支付租金。"
    with pytest.raises(ValueError):
        audit.joint_draft(A, B, dict(DOCS, **{A: "过短"}))


@pytest.mark.parametrize(("body", "expected"), [
    (f"依{RA}与{RB}，寄存人可以随时领取交付保管的物品。", 1),
    (f"依{RA}与{RA}，寄存人可以随时领取交付保管的物品。", 0),
    (f"依{RA}。根据{RB}。", 0),
    (f"依{RA}；根据{RB}。", 0),
    (f"依{RA}。\n根据{RB}。", 0),
])
def test_distinct_local_references_only(body, expected):
    assert audit.multiple_count(body, {A, B}) == expected
    assert audit.multiple_count(body, {A}) == 0


def test_per_turn_scope_and_exclusion(monkeypatch):
    def detector(answer, docs, accepted):
        assert answer == f"依{RA}与{RB}，寄存人可以随时领取交付保管的物品。"
        assert set(docs) == accepted == {A, B}
        return [{"reason": "mixed_weak"}]

    monkeypatch.setattr(audit.issue_evidence, "mixed_findings", detector, raising=False)
    detail = dict(status="passed", answer=f"依{RA}与{RB}，寄存人可以随时领取交付保管的物品。", citations=[A, B])
    item = audit.turn_summary(detail, DOCS)
    assert item["flagged"] and item["has_multiple"] and "answer" not in item
    for status in ("give_up", "passed"):
        result = audit.turn_summary(dict(status=status, citations=[]), DOCS)
        assert not result["included"] and result["flagged"] is None
    with pytest.raises(ValueError):
        audit.turn_summary(detail, {A: DOCS[A]})


def test_immutable_inputs(tmp_path):
    path = tmp_path / "example"
    path.write_bytes(b"fixed")
    digest = sha256(b"fixed").hexdigest()
    assert audit.checked(path, digest) == b"fixed"
    path.write_bytes(b"drift")
    with pytest.raises(ValueError):
        audit.checked(path, digest)
