"""Read-only audit of the sealed issue-level validation candidate. Never invoke the application."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
BASE = "reports/2026-12-31-争点验证集"
REGISTRATION = "docs/preregister/2026-12-31-争点验证集候选.md"
INDEX = "data/local-hybrid/index/articles.jsonl"
CORPUS_SHA = "8ecbc854ed92cb8b0ba235d4b47dc1841fe014077cae5ec58dd16ce88894bc7b"
CASES = "data/cases/cases.jsonl"
PROMPTS = f"{BASE}/inputs/questions.jsonl"
KEYS = f"{BASE}/organizer/issues.jsonl"
SEAL = f"{BASE}/seal.json"
EXPECTED_SHA = "d6d71fab4969b37313a7199ba2b52cae8f70eb534957a0aef999755f62f2d238"
DESIGN = {"single": 8, "multi": 8, "counter": 4, "clarify": 4}
REF = re.compile(r"《[^》]+》#第[0-9]+条")


def require(ok, code):
    if not ok:
        raise ValueError(code)


def sha(raw):
    return sha256(raw).hexdigest()


def json_rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def inventory(root):
    history = {path.relative_to(root).as_posix() for path in (root / "data/eval").rglob("*")
               if path.is_file() and path.suffix.lower() in (".jsonl", ".csv")}
    return history | {INDEX, CASES, PROMPTS, KEYS, REGISTRATION}


def verify_seal(root, path, expected_sha, files):
    raw = path.read_bytes()
    require(sha(raw) == expected_sha, "seal-drift")
    seal = json.loads(raw)
    require(set(seal["files"]) == files, "file-inventory")
    for name, fingerprint in seal["files"].items():
        require(sha((root / name).read_bytes()) == fingerprint, "source-drift")
    return seal


def history(root):
    ids, refs, samples = set(), set(), set()
    # Read only benchmark identifiers, questions and references. Nothing from previous answers is used.
    for path in (root / "data/eval").glob("*.jsonl"):
        for row in json_rows(path):
            ids.add(row["id"])
            refs.update(row["gold_articles"])
            turns = row.get("turns", [])
            samples.update(turns)
            samples.update((row.get("question", ""), "".join(turns)))
    with (root / "data/eval/case_testset_v1.csv").open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            ids.add(row["题号"])
            samples.add(row["问题"])
            refs.update(REF.findall(row["标准条号"]))
    for row in json_rows(root / CASES):
        ids.add(row["case_id"])
        samples.update((row["title"], row["gist"]))
    return ids, refs, samples - {""}


def normalized(value):
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())


def profile(value):
    text = normalized(value)
    return text, {text[i:i + 3] for i in range(len(text) - 2)}


def scan(items, existing):
    # Do not compare a multi-turn prompt to its own joined form.
    past = [profile(text) for text in existing]
    max_jaccard = max_overlap = 0.0
    comparisons = 0
    for item in items:
        turns = item["turns"]
        family = [profile(s) for s in sorted(set(turns + ["".join(turns)]))]
        for text, grams in family:
            for other, prev in past:
                comparisons += 1
                short = min(len(grams), len(prev))
                shared = len(grams & prev)
                union = len(grams) + len(prev) - shared
                require(text != other, "normalized-duplicate")
                require(min(len(text), len(other)) < 12 or (text not in other and other not in text), "nested")
                if union:
                    require(shared * 100 < 30 * union, "jaccard")
                    max_jaccard = max(max_jaccard, shared / union)
                if short >= 10:
                    require(shared * 100 < 65 * short, "overlap")
                    max_overlap = max(max_overlap, shared / short)
        past.extend(family)
    return dict(comparisons=comparisons, max_jaccard=round(max_jaccard, 6),
                max_overlap=round(max_overlap, 6))


def validate_turn(turn, corpus):
    issues = turn["issues"]
    require(isinstance(issues, list) and issues, "issues")
    refs = set()
    for pos, issue in enumerate(issues, 1):
        require(issue["issue_id"] == f"I{pos}", "issue-order")
        for k in ("required_point", "disallowed_claim"):
            require(isinstance(issue[k], str) and issue[k].strip(), "criterion")
        groups = issue["acceptable_sets"]
        require(isinstance(groups, list) and groups, "groups")
        seen = set()
        for group in groups:
            require(isinstance(group, list) and group and len(group) == len(set(group)), "group")
            require(frozenset(group) not in seen, "repeated-group")
            seen.add(frozenset(group))
            refs.update(group)
    quotes = turn["source_quotes"]
    require(isinstance(quotes, dict) and set(quotes) == refs, "reference-links")
    for ref, excerpt in quotes.items():
        require(REF.fullmatch(ref) and ref in corpus and isinstance(excerpt, str)
                and 8 <= len(excerpt.strip()) <= 90 and excerpt in corpus[ref], "excerpt")
    return refs


def validate_case(item, key, corpus):
    require(set(item) == {"id", "question", "turns"}, "unblinded-fields")
    require(re.fullmatch(r"H[A-F0-9]{10}", item["id"]) and item["id"] == key["id"], "case-order")
    require(re.fullmatch(r"F[A-F0-9]{10}", key["family_id"]), "family_id")
    category = key["stratum"]
    require(category in DESIGN and normalized(key["scenario"]), "scenario")
    turns = item["turns"]
    require(isinstance(turns, list) and len(turns) == len(key["turns"]) == (2 if category == "multi" else 1),
            "turn-count")
    require(item["question"] == turns[0] and len(set(map(normalized, turns))) == len(turns), "questions")
    refs = set()
    for n, (text, turn) in enumerate(zip(turns, key["turns"], strict=True), 1):
        require(normalized(text) and not REF.search(text), "question")
        require(type(turn["turn_id"]) is int and turn["turn_id"] == n
                and turn["prompt_sha256"] == sha(text.encode()), "turn-id")
        require(turn["expected_action"] == ("clarify" if category == "clarify" else "answer")
                and turn["carry_forward"] is False, "action")
        refs.update(validate_turn(turn, corpus))
    return refs


def validate_records(items, labels, corpus, past_ids, past_refs):
    require(len(items) == len(labels), "orphan")
    for key in ("id", "family_id", "scenario"):
        require(len({normalized(row[key]) for row in labels}) == len(labels), key)
    used: set[str] = set()
    for item, label in zip(items, labels, strict=True):
        require(item["id"] not in past_ids and label["family_id"] not in past_ids, "old_id")
        refs = validate_case(item, label, corpus)
        require(not refs & past_refs, "old_ref")
        require(not refs & used, "refs")
        used.update(refs)
    return used


def summarize(root, items, labels):
    require(Counter(k["stratum"] for k in labels) == DESIGN, "strata")
    require(sha((root / INDEX).read_bytes()) == CORPUS_SHA, "corpus-drift")
    corpus = {row["id"]: row["text"] for row in json_rows(root / INDEX)}
    past_ids, past_refs, existing = history(root)
    used = validate_records(items, labels, corpus, past_ids, past_refs)
    turns = [t for label in labels for t in label["turns"]]
    issues = [i for t in turns for i in t["issues"]]
    return dict(families=len(labels), cases=len(items), strata=DESIGN, turns=len(turns), issues=len(issues),
                multi_issue_turns=sum(len(t["issues"]) > 1 for t in turns),
                alternative_issues=sum(len(i["acceptable_sets"]) > 1 for i in issues),
                required_joint_sets=sum(len(g) > 1 for i in issues for g in i["acceptable_sets"]),
                candidate_references=len(used), historical_references=len(past_refs),
                reference_overlap=len(past_refs & used), historical_texts=len(existing),
                review_status="pending_independent_review", **scan(items, existing))


def check(root=ROOT):
    seal = verify_seal(root, root / SEAL, EXPECTED_SHA, inventory(root))
    result = summarize(root, json_rows(root / PROMPTS), json_rows(root / KEYS))
    require(result == seal["summary"], "audit-drift")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", required=True, help="校验封存材料，仅输出聚合数据")
    parser.parse_args()
    try:
        result = check()
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError) as exc:
        parser.error(f"候选材料未通过封存校验（{type(exc).__name__}），请组织者核对输入与指纹。")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
