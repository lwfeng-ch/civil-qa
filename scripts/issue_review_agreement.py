"""Compute agreement from two complete, independently scored four-arm review sheets."""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
from hashlib import sha256
import json
from pathlib import Path
import random
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import issue_blind_review as review

CONTROL_SHA = "a5fb693b9cdcb9f2a0acb7d94bb22181f83c87e1d961732977ec09c66cce66cb"
SEED = 20261231
DRAWS = 10_000
TITLES = review.HEAD[4:7]


def dimension(categories, left, right):
    index = {value: i for i, value in enumerate(categories)}
    matrix = [[0] * len(index) for _ in index]
    for a, b in zip(left, right, strict=True):
        matrix[index[a]][index[b]] += 1
    counts_a = [sum(row) for row in matrix]
    counts_b = [sum(col) for col in zip(*matrix, strict=True)]
    matched = sum(matrix[i][i] for i in range(len(index)))
    n = len(left)
    # Work in counts to avoid floating-point degeneracy when both raters use a single category.
    expected = sum(a * b for a, b in zip(counts_a, counts_b, strict=True))
    kappa = None if expected == n*n else (matched*n - expected) / (n*n - expected)
    return dict(categories=categories, counts_a=counts_a, counts_b=counts_b, matrix=matrix,
                matched=matched, agreement=matched/n, kappa=kappa)


def draw_rates(clusters):
    """Keep all turns and conditions of each sampled question together, including repeated draws."""
    rng = random.Random(SEED)
    for _ in range(DRAWS):
        sample = [rng.choice(clusters) for _ in clusters]
        n = sum(size for size, _ in sample)
        yield tuple(sum(matches[i] for _, matches in sample) / n for i in range(len(TITLES)))


def bounds(values):
    ordered = sorted(values)
    return [ordered[DRAWS // 40 - 1], ordered[39 * DRAWS // 40 - 1]]


def referral_reasons(left, right):
    reasons = []
    for title, a, b in zip(TITLES, left, right, strict=True):
        if a != b:
            reasons.append(title + "分歧")
        if "无法判断" in (a, b):
            reasons.append(title + "无法判断")
    if "有" in (left[2], right[2]):
        reasons.append("关键错误报告")
    return reasons


def compare(items, sheets, payloads):
    a, b = [review.read_labels(raw, items, sheet) for raw, sheet in zip(payloads, sheets, strict=True)]
    if not items or a.keys() != b.keys() or a.keys() != items.keys():
        raise ValueError("Incomplete paired reviews")
    codes_a, codes_b = [{key: code for code, key in sheet.items()} for sheet in sheets]
    keys = sorted(items)
    grouped: dict[str, list] = defaultdict(list)
    queue = []
    for key in keys:
        grouped[key[0]].append(key)
        reasons = referral_reasons(a[key], b[key])
        if reasons:
            queue.append(dict(code_a=codes_a[key], code_b=codes_b[key], reasons=reasons))
    clusters = [(len(rows), tuple(sum(a[k][i] == b[k][i] for k in rows) for i in range(len(TITLES))))
                for rows in grouped.values()]
    draws = list(draw_rates(clusters))
    dimensions = {}
    for i, title in enumerate(TITLES):
        metric = dimension(sorted(review.ALLOWED[i]), [a[k][i] for k in keys], [b[k][i] for k in keys])
        metric["cluster_interval_95"] = bounds(row[i] for row in draws)
        dimensions[title] = metric
    # Mapping order follows the experimental design. Publish only the shuffled blind-code order.
    queue.sort(key=lambda entry: entry["code_a"])
    return dict(n=len(keys), clusters=len(clusters), seed=SEED, draws=DRAWS, dimensions=dimensions,
                matrix_axes="甲为行，乙为列。矩阵与两位评阅者的计数共用 categories 顺序。",
                review_count=len(queue), review_required=queue)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare", required=True, type=Path, nargs=2, metavar=("甲.csv", "乙.csv"))
    args = parser.parse_args(argv)
    try:
        items, fingerprint = review.inventory()
        sheets = review.make_sheets(items)
        raw = (review.DEST / "仅组织者-对照.json").read_bytes()
        expected = json.dumps(dict(report_sha=fingerprint, sheets=sheets), ensure_ascii=False, indent=2).encode()
        if sha256(raw).hexdigest() != CONTROL_SHA or raw != expected:
            parser.error("原始报告或盲码映射与封存材料不一致")
        result = compare(items, sheets, [p.read_bytes() for p in args.compare])
    except (OSError, ValueError, KeyError, TypeError, csv.Error):
        parser.error("请核对封存材料和甲乙两份完整初评，检查盲码、列名、原文、标签与理由")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
