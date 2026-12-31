"""Use miniature synthetic fixtures only. Ordinary tests must never open held-out questions."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from scripts import check_issue_holdout as h


@pytest.fixture
def sample():
    text = "一组用于合成测试的独特字符序列"
    evidence = "示例规则原文连续片段"
    ref = "《样例》#第1条"
    entry = dict(id="H0123456789", question=text, turns=[text])
    issue = dict(issue_id="I1", required_point="逐项说明", disallowed_claim="不可推定",
                 acceptable_sets=[[ref]])
    turn = dict(turn_id=1, prompt_sha256=sha256(text.encode()).hexdigest(),
                expected_action="answer", carry_forward=False, issues=[issue], source_quotes={ref: evidence})
    key = dict(id=entry["id"], family_id="F0123456789", scenario="测试", stratum="single", turns=[turn])
    return entry, key, {ref: "原文中有" + evidence}


def test_no_reference_fields_or_prompt_drift(sample):
    entry, key, corpus = sample
    assert h.validate_case(entry, key, corpus) == set(corpus)
    with pytest.raises(ValueError):
        h.validate_case(dict(entry, gold_articles=[]), key, corpus)
    with pytest.raises(ValueError):
        h.validate_case(dict(entry, question="换题", turns=["换题"]), key, corpus)


@pytest.mark.parametrize("target,value", [
    ("turn_id", True), ("expected_action", "clarify"), ("carry_forward", True),
    ("issues", []), ("source_quotes", {}), ("source_quotes", {"《样例》#第1条": "虚构的完整条文引句"}),
    ("source_quotes", {"《样例》#第1条": "示例"}), ("prompt_sha256", "0" * 64),
])
def test_reject_misaligned_turns_and_sources(sample, target, value):
    entry, key, corpus = sample
    key["turns"][0][target] = value
    with pytest.raises(ValueError):
        h.validate_case(entry, key, corpus)


@pytest.mark.parametrize("groups", [[], [[]], [["错位"]], [["错位"], ["错位"]]])
def test_reject_missing_duplicate_or_dangling_support(sample, groups):
    entry, key, corpus = sample
    key["turns"][0]["issues"][0]["acceptable_sets"] = groups
    with pytest.raises(ValueError):
        h.validate_case(entry, key, corpus)


def test_distinct_alternative_groups(sample):
    entry, key, corpus = sample
    t = key["turns"][0]
    extra = "《样例》#第2条"
    t["source_quotes"][extra] = corpus[extra] = "第二个备选条文完整原文"
    t["issues"][0]["acceptable_sets"].append([extra])
    assert h.validate_case(entry, key, corpus) == set(corpus)


@pytest.mark.parametrize("field", ["id", "family_id", "scenario", "refs", "old_ref", "old_id"])
def test_cross_family_conflicts(sample, field):
    entry, key, corpus = sample
    case2, key2 = deepcopy((entry, key))
    case2["id"] = key2["id"] = "H9876543210"
    key2.update(family_id="F9876543210", scenario="测试二")
    refs = set()
    ids = set()
    if field == "old_ref":
        refs = set(corpus)
    elif field == "old_id":
        ids.add(entry["id"])
    elif field == "id":
        key2["id"] = case2["id"] = entry["id"]
    elif field != "refs":
        key2[field] = key[field]
    with pytest.raises(ValueError, match=field):
        h.validate_records([entry, case2], [key, key2], corpus, ids, refs)


@pytest.mark.parametrize("a,b", [
    ("ＡＢＣ，甲！", "abc甲"),
    ("甲乙丙丁戊己庚辛壬癸子丑", "一二三四五六甲乙丙丁戊己庚辛壬癸子丑七八九十"),
    ("甲乙丙丁戊己庚辛壬癸子丑", "甲乙丙丁戊己庚辛壬癸子寅"),
])
def test_detect_aliases_and_nested_text(a, b):
    with pytest.raises(ValueError):
        h.scan([{"turns": [a]}], [b])
    with pytest.raises(ValueError):
        h.scan([{"turns": [a]}, {"turns": [b]}], [])


def test_scan_cross_turn_and_within_family():
    item = dict(turns=["甲乙丙丁", "戊己庚辛"])
    assert h.scan([item], ["明天中午的计划是什么"])["max_jaccard"] == 0
    with pytest.raises(ValueError):
        h.scan([item], ["甲乙丙丁戊己庚辛"])


def test_manifest_anchor_and_file_binding(tmp_path):
    p = tmp_path / "test.json"
    p.write_text("frozen", encoding="utf-8")
    seal = tmp_path / "seal.json"
    raw = json.dumps(dict(files={p.name: sha256(p.read_bytes()).hexdigest()}, summary={})).encode()
    seal.write_bytes(raw)
    fingerprint = sha256(raw).hexdigest()
    assert h.verify_seal(tmp_path, seal, fingerprint, {p.name})["summary"] == {}
    p.write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError):
        h.verify_seal(tmp_path, seal, fingerprint, {p.name})
    seal.write_bytes(raw.replace(b"{}", b'{"tampered":true}'))
    with pytest.raises(ValueError):
        h.verify_seal(tmp_path, seal, fingerprint, {p.name})
