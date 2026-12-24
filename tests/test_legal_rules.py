"""目录只信本地已登记法源，非法定义须在参与判定之前报错。"""
from dataclasses import replace

import pytest

from app.corpus.parser import Article


def _example():
    from app.verify.legal_rules import Branch, Fact, Rule

    return Rule(
        "example", "1", "中华人民共和国民法典", 679, "自然人之间的借款合同，自贷款人提供借款时成立。",
        ("借款",), "合同成立", "自然人之间", ("提供借款",), ("非自然人",), "待专业审校",
        (Fact("paid", "已提供", "未提供"),), (Branch("成立", ("paid",), (), "已成立", "未成立"),),
    )


def test_validate_catalog_rejects_collisions_and_invalid_branches():
    from app.verify.legal_rules import validate_catalog

    rule = _example()
    validate_catalog((rule,))
    fact, branch = rule.facts[0], rule.branches[0]
    invalid = [
        (rule, rule), (rule, replace(rule, id="other")), (replace(rule, version=" "),),
        (replace(rule, article_no=0),), (replace(rule, review="已审校"),), (replace(rule, conditions=()),),
        (replace(rule, facts=(fact, fact)),), (replace(rule, facts=(replace(fact, yes="["),)),),
        (replace(rule, facts=(), branches=()),), (replace(rule, branches=()),),
        (replace(rule, branches=(replace(branch, require=("other",)),)),),
        (replace(rule, branches=(replace(branch, exclude=("paid",)),)),),
        (replace(rule, branches=(replace(branch, negative=branch.positive),)),),
        (replace(rule, branches=(branch, replace(branch, claim="反面", positive=branch.negative,
                                                  negative=branch.positive))),),
    ]
    for rules in invalid:
        with pytest.raises(ValueError, match="example|other"):
            validate_catalog(rules)


def test_matches_source_requires_exact_identity_status_and_all_text():
    from app.verify.legal_rules import matches_source

    rule = _example()
    art = Article("中华人民共和国民法典", "民法典", 679, "第六百七十九条", "自然人之间的借款合同，\n自贷款人提供借款时成立。")
    assert matches_source(rule, art)
    for fields in ({"status": ""}, {"status": "已废止"}, {"law": "其他法"}, {"law_abbr": "其他法"},
                   {"article_no": 678}, {"text": art.text + "新款"}):
        assert not matches_source(rule, replace(art, **fields))
    assert not matches_source(rule, None)


def test_legacy_catalog_preserves_source_order_and_first_paragraph_check():
    from app.verify.consultation_facts import matches_rule
    from app.verify.legal_rules import catalog, matches_source
    from tests.test_consultation_review import article

    rules = catalog(trial=False)
    assert [r.article_no for r in rules] == [677, 718, 726, 1217, 1176, 184]
    assert all(matches_source(r, article(r.article_no)) for r in rules)
    original = article(1176)
    for prior in (original.text.splitlines()[0], original.text.replace("第一千一百九十八条", "第一千一百九十九条")):
        assert matches_rule(1176, prior)
        assert not matches_source(rules[4], replace(original, text=prior))


def test_evidence_factory_preserves_status_without_changing_rendered_content():
    from app.loop.evidence import Evidence
    from tests.test_consultation_review import article

    art = article(1176)
    legacy = Evidence(art.id, art.law, art.article_no, art.article_no_cn, art.text, "问题", 1, 1.0, "bm25")
    assert legacy.status == ""
    for status in ("现行有效", "已废止", ""):
        evidence = Evidence.from_article(replace(art, status=status), "问题", 1, 1.0, "bm25")
        assert evidence.status == status
        assert evidence.render() == legacy.render()


def test_cli_lists_and_explains_without_access_to_an_index(capsys, monkeypatch, tmp_path):
    import json
    from scripts.legal_rules import main

    monkeypatch.chdir(tmp_path)
    assert main(["list", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == len({r["id"] for r in rows}) == 10
    assert all(r["review"] == "待专业审校" and r["scope"] and r["conditions"] and r["exceptions"] for r in rows)
    ids = {r["article_no"]: r["id"] for r in rows}
    assert main(["explain", ids[1176], "--json"]) == 0
    legacy = json.loads(capsys.readouterr().out)
    assert "活动组织者" in legacy["rule"]["text"] and legacy["scope"]
    assert main(["explain", ids[679], "--turn", "双方都是自然人。", "--turn", "我已收到借款。", "--json"]) == 0
    # Windows 默认以 GBK 写管道，JSON 接收端按 UTF-8 读时仍须还原所有中文字段。
    raw = capsys.readouterr().out.encode("gbk")
    decisions = json.loads(raw)["decisions"]
    assert decisions[0]["state"] == "支持"
    assert {hit["turn"] for hit in decisions[0]["evidence"]} == {1, 2}
    assert main(["explain", "missing", "--json"]) != 0
    assert json.loads(capsys.readouterr().out)["error"]
    assert not list(tmp_path.iterdir())


def test_cli_audit_current_corpus(index_ready, capsys):
    import json
    from scripts.legal_rules import main

    assert main(["audit", "--json"]) == 0
    checked = json.loads(capsys.readouterr().out)
    assert len(checked) == 10 and all(not row["error"] for row in checked)


def test_cli_audit_detects_duplicate_missing_invalid_and_second_paragraph_drift(tmp_path, capsys):
    import json
    from scripts.legal_rules import main
    from tests.test_consultation_review import article

    corpus = tmp_path / "articles.jsonl"
    items = [article(n).to_dict() for n in (1176, 718, 718, 726, 1217, 677)]
    items[0]["text"] = items[0]["text"].replace("第一千一百九十八条", "第一千一百九十九条")
    items[3].pop("status")
    items[4]["status"] = "已废止"
    items[5]["id"] = "错误标识"
    corpus.write_text("\n".join(json.dumps(item) for item in items), encoding="utf-8")
    original = corpus.read_bytes()
    assert main(["audit", "--corpus", str(corpus), "--json"]) != 0
    result = json.loads(capsys.readouterr().out)
    problems = {r["article_no"]: r["error"] for r in result}
    for number, reason in [(1176, "原文"), (718, "重复"), (726, "状态"), (1217, "状态"), (677, "标识"), (184, "缺失")]:
        assert reason in problems[number]
    assert corpus.read_bytes() == original
    corpus.write_text("{invalid", encoding="utf-8")
    assert main(["audit", "--corpus", str(corpus), "--json"]) != 0
    assert "1" in json.loads(capsys.readouterr().out)["error"]
