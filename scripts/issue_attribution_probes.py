"""Controlled source-attribution edits on public articles from the frozen development cases."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from unittest.mock import patch

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.loop import issue_evidence
from app.verify.anchor import extract_refs
from app.verify.verdict import VerdictResult
from scripts.run_issue_ablation import IDS, ROOT

DATA = ROOT / "data/eval/case_testset_v1.1.jsonl"
INDEX = ROOT / "data/local-hybrid/index/articles.jsonl"
OUTPUT = ROOT / "reports/2026-12-31-原文引用对照.json"
REG = ROOT / "docs/preregister/2026-12-31-原文引用对照探针.md"
PREDICATE = re.compile("应当|不得|可以|有权|无权|必须|承担|解除|视为")
ARMS = {"关闭": ("0", "0"), "逐句": ("1", "0"), "段内": ("1", "1")}


def excerpt(body):
    for part in re.split(r"[。；！？\n]+", body):
        s = part.strip()
        if 12 <= len(s) <= 90 and PREDICATE.search(s) and not extract_refs(s) and not re.search(r"第.{1,9}条", s):
            return s
    return None


def pairs(articles):
    fragments = {key: excerpt(articles[key]) for key in sorted(articles)}
    keys = [k for k, v in fragments.items() if v]
    omitted = {k: "无符合长度、措辞及无转引条件的分句" for k in fragments if not fragments[k]}
    selected = []
    for i, key in enumerate(keys):
        grams = issue_evidence._grams(issue_evidence._clean(fragments[key]), 6)
        for other in keys[i+1:] + keys[:i]:
            if (not grams & issue_evidence._grams(issue_evidence._clean(articles[other]), 6)
                    and fragments[other] not in articles[key]):
                selected.append((key, fragments[key], other, fragments[other]))
                break
        else:
            omitted[key] = "无符合约束的配对来源"
    return selected, omitted


def probes(key, target, other, distractor):
    ref, alt = key.replace("#", ""), other.replace("#", "")
    context = f"依{alt}，{distractor}。\n"
    return (
        ("逐句正确", False, context + f"依{ref}，{target}。"),
        ("出处替换", True, context + f"依{alt}，{target}。"),
        ("局部漏引", True, context + f"{target}。"),
        ("同段后注", False, context + f"{target}。该段依据见{ref}。"),
        ("并引干扰", True, context + f"依{ref}与{alt}，{target}。"),
        ("跨段孤引", True, context + f"{target}。\n另列出处{ref}。"),
    )


def observe(draft, docs, flags, *, mixed=False):
    env = dict(CIVIL_QA_FAIR="1", CIVIL_QA_FOCUSED="1", CIVIL_QA_GROUNDED="1",
               CIVIL_QA_ISSUE_GUIDE="0", CIVIL_QA_ISSUE_CHECK=flags[0], CIVIL_QA_ISSUE_PARAGRAPH=flags[1],
               CIVIL_QA_ISSUE_MIXED=str(int(mixed)))
    question = "请核对引述的规定。"
    accepted = {r.id for r in extract_refs(draft) if r.id}
    if not accepted or not accepted <= docs.keys():
        raise ValueError("构造稿件的引用超出可见来源")
    verdict = VerdictResult("pass", answer=draft, citations=[SimpleNamespace(article_id=k) for k in sorted(accepted)])
    with patch.dict(os.environ, env):
        block = issue_evidence.annotate("已提供条文", question, docs)
        issue_evidence.review(verdict, question, [{"role": "user", "content": block}], 1)
    return dict(rejected=verdict.status == "retry",
                reasons=[f["reason"] for f in verdict.issue_review.get("findings", [])])


def checked(path, expected):
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise ValueError("输入指纹变化")
    return data


def evaluate():
    dataset = checked(DATA, "6b321612a47759667ab0fc35a9a87b57b68c9aaa2081cb59348b6735202bd4fe")
    index = checked(INDEX, "8ecbc854ed92cb8b0ba235d4b47dc1841fe014077cae5ec58dd16ce88894bc7b")
    cases = [r for r in map(json.loads, dataset.splitlines()) if r["id"] in IDS]
    if len(cases) != len(IDS):
        raise ValueError("开发题不完整")
    ids = set.union(*(set(c["gold_articles"]) for c in cases))
    texts = {a["id"]: a["text"] for a in map(json.loads, index.splitlines()) if a["id"] in ids}
    if set(texts) != ids:
        raise ValueError("开发条文缺失")
    selected, omitted = pairs(texts)
    results = []
    summary: dict[str, dict[str, Counter[str]]] = {arm: {} for arm in ARMS}
    for key, quote, other, second in selected:
        docs = {key: texts[key], other: texts[other]}
        for name, expected, draft in probes(key, quote, other, second):
            observed = {arm: observe(draft, docs, flags) for arm, flags in ARMS.items()}
            for arm, result in observed.items():
                counts = summary[arm].setdefault(name, Counter())
                counts["n"] += 1
                counts["rejected"] += int(result["rejected"])
                counts["expected_match"] += int(expected == result["rejected"])
            results.append(dict(source=key, other=other, name=name, expected_review=expected,
                                draft=draft, observed=observed))
    return dict(registered_sha=sha256(REG.read_bytes()).hexdigest(), selected=len(selected),
                distinct_sources=len(texts), omitted=omitted, summary=summary, cases=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--write", action="store_true")
    action.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = evaluate()
    payload = (json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    if args.write:
        with OUTPUT.open("xb") as fp:
            fp.write(payload)
    if args.check and OUTPUT.read_bytes() != payload:
        raise ValueError("复算与封存结果不同")
    print(json.dumps({k: v for k, v in result.items() if k not in {"cases", "omitted"}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
