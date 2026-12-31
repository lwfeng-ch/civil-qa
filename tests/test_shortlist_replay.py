import pytest

from scripts.replay_ranked_brief import score, compare_block


def test_only_rank_changes_and_kept_order_wins():
    corpus = {"《示例法》#第1条": "押金适用规则。", "《示例法》#第2条": "担保款应当退还。"}
    ordered = list(reversed(corpus))
    assert compare_block("押金", ordered, corpus) == ([ordered[1]], [ordered[0]])
    assert compare_block("押金", ordered[:1], corpus) == ([], [])
    assert compare_block("押金", [], corpus) == ([], [])
    for bad in (ordered * 2, ["missing"]):
        with pytest.raises(ValueError):
            compare_block("押金", bad, corpus)


def test_question_macro_keeps_empty_and_deduplicates_turns():
    rows = [
        dict(gold=["a", "b"], ranked=["a", "a", "b", "c"]),
        dict(gold=["d"], ranked=[]),
        dict(gold=[], ranked=["x"]),
    ]
    actual = score(rows, "ranked")
    assert actual["recall"] == 0.5 and actual["precision"] == pytest.approx(1/3)
    assert actual["hit"] == actual["full"] == 1 and actual["n"] == 2
