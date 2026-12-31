import pytest

from app.loop.issue_paragraph import reconcile


A, B = "《示例法》#第1条", "《示例法》#第2条"
RA, RB = A.replace("#", ""), B.replace("#", "")
RULE = "寄存人可以随时领取保管物"


def test_keeps_only_local_candidate_and_preserves_order():
    found = [dict(reason="unseen", cited=[B]), dict(reason="uncited", candidates=[A], clause=2)]
    ans = f"具体办理依{RA}。{RULE}。"
    kept, linked = reconcile(ans, found)
    assert kept == found[:1] and linked == found[1:]
    assert found[1] == dict(reason="uncited", candidates=[A], clause=2)


@pytest.mark.parametrize(("answer", "clause", "linked"), [
    (f"{RULE}。相关条件见{RA}。", 1, True),
    (f"据{RA}。其他说明。进一步说明。{RULE}。", 4, True),
    (f"据{RA}。其他说明。进一步说明。事实经过。{RULE}。", 5, False),
    (f"据{RA}。\n{RULE}。", 2, False),
    (f"据{RA}。据{RB}。{RULE}。", 3, False),
    (f"据{RA}。{RULE}。据{RB}。", 2, False),
    (f"据{RA}和{RB}。{RULE}。", 2, False),
    (f"据{RA}；{RULE}。", 2, True),
    (f"据{RA}。{RULE}。", 10, False),
])
def test_bounded_scope(answer, clause, linked):
    finding = dict(reason="uncited", candidates=[A], clause=clause)
    kept, matched = reconcile(answer, [finding])
    assert (kept, matched) == (([], [finding]) if linked else ([finding], []))
