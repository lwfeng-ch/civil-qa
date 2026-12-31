from scripts.issue_attribution_probes import ARMS, excerpt, observe, pairs, probes


def test_source_and_negative_controls():
    a, b = "《示例法》#第1条", "《示例法》#第2条"
    docs = {a: "寄存人可以随时领取交付保管的物品。", b: "承租人应当按照约定的期限支付租金。"}
    rows, omitted = pairs(docs)
    assert len(rows) == 2 and not omitted
    assert excerpt("依本法第十条可以解除既有合同。") is None
    variants = list(probes(*rows[0]))
    assert len(variants) == 6
    for arm in ARMS:
        assert not observe(variants[0][2], docs, ARMS[arm])["rejected"]
    assert observe(variants[1][2], docs, ARMS["逐句"])["rejected"]
    assert observe(variants[3][2], docs, ARMS["逐句"])["rejected"]
    assert not observe(variants[3][2], docs, ARMS["段内"])["rejected"]
    assert observe(variants[-1][2], docs, ARMS["段内"])["rejected"]
