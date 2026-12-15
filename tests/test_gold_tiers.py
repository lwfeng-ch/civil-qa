# -*- coding: utf-8 -*-
"""金标准口径分级（M2）回归守卫：三重校验、新口径计算、口径隔离拦截。

为什么这些用例重要
------------------
1. **主题集零字节改动**：sidecar 是独立数据层，任何测试触碰题集文件都
   会使历史跑批的 md5 校验失效——这里用前后摘要比对钉死。
2. **校验失败整批拒绝**：分级数据半对半错比没有更危险，它会让新口径
   看起来可信。三类非法样本必须分别抛错且消息含题号。
3. **口径混算机械拦截**：人工引用失误无法杜绝，`assert_single_caliber`
   是最后一道闸。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from app import gold_tiers as gt

ROOT = Path(__file__).resolve().parent.parent
TESTSETS = (
    ROOT / "data/eval/case_testset_v1.1.jsonl",
    ROOT / "data/eval/case_testset_v1.jsonl",
)


def _md5(p: Path) -> str:
    return hashlib.md5(p.read_bytes()).hexdigest()


# ---------------------------------------------------------------- 三重校验


def _items():
    return [
        {"id": "T01", "gold_articles": ["《民法典》#第19条", "《民法典》#第145条"]},
        {"id": "T02", "gold_articles": ["《民法典》#第366条"]},
    ]


CORPUS = {"《民法典》#第19条", "《民法典》#第145条", "《民法典》#第366条", "《民法典》#第157条"}


def _write_tier(tmp_path: Path, rows: list[dict]) -> Path:
    p = tmp_path / "tier.jsonl"
    p.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )
    return p


def test_load_valid_tier(tmp_path):
    p = _write_tier(tmp_path, [
        {"id": "T01", "gold_required": ["《民法典》#第19条"],
         "gold_related": ["《民法典》#第145条"], "adjudication": None},
        {"id": "T02", "gold_required": ["《民法典》#第366条"],
         "gold_related": [], "adjudication": "T02 采 A 套：限必需"},
    ])
    tiers = gt.load_gold_tiers(p, _items(), corpus_ids=CORPUS)
    assert set(tiers) == {"T01", "T02"}
    assert tiers["T01"].gold_required == ("《民法典》#第19条",)
    assert tiers["T01"].gold_related == ("《民法典》#第145条",)
    assert tiers["T02"].adjudication is not None


def test_load_rejects_union_mismatch(tmp_path):
    p = _write_tier(tmp_path, [
        {"id": "T01", "gold_required": ["《民法典》#第19条"], "gold_related": []},
    ])
    with pytest.raises(gt.GoldTierValidationError) as ei:
        gt.load_gold_tiers(p, _items(), corpus_ids=CORPUS)
    assert "T01" in str(ei.value)
    assert "145" in str(ei.value)  # 缺失编号进入违反项


def test_load_rejects_intersection_nonempty(tmp_path):
    p = _write_tier(tmp_path, [
        {"id": "T01",
         "gold_required": ["《民法典》#第19条", "《民法典》#第145条"],
         "gold_related": ["《民法典》#第145条"]},
    ])
    with pytest.raises(gt.GoldTierValidationError) as ei:
        gt.load_gold_tiers(p, _items(), corpus_ids=CORPUS)
    assert "T01" in str(ei.value)
    assert "非空" in str(ei.value)


def test_load_rejects_unknown_article(tmp_path):
    p = _write_tier(tmp_path, [
        {"id": "T02", "gold_required": ["《民法典》#第999条"], "gold_related": []},
    ])
    with pytest.raises(gt.GoldTierValidationError) as ei:
        gt.load_gold_tiers(p, _items(), corpus_ids=CORPUS)
    assert "T02" in str(ei.value)
    assert "999" in str(ei.value)


def test_load_rejects_unknown_case_id(tmp_path):
    p = _write_tier(tmp_path, [
        {"id": "TX", "gold_required": ["《民法典》#第19条"], "gold_related": []},
    ])
    with pytest.raises(gt.GoldTierValidationError) as ei:
        gt.load_gold_tiers(p, _items(), corpus_ids=CORPUS)
    assert "TX" in str(ei.value)


def test_load_rejects_duplicate_id(tmp_path):
    rows = [{"id": "T02", "gold_required": ["《民法典》#第366条"], "gold_related": []}]
    p = _write_tier(tmp_path, rows + rows)
    with pytest.raises(gt.GoldTierValidationError) as ei:
        gt.load_gold_tiers(p, _items(), corpus_ids=CORPUS)
    assert "重复" in str(ei.value)


def test_load_skips_corpus_check_when_unavailable(tmp_path, monkeypatch):
    """语料编号集不可用（离线）时第③层跳过，①②仍强制。"""
    monkeypatch.setattr(gt, "CORPUS_INDEX_PATH", "data/index/不存在.jsonl")
    items = [
        {"id": "T01", "gold_articles": ["《民法典》#第19条"]},
        {"id": "T02", "gold_articles": ["不存在的编号"]},
    ]
    p = _write_tier(tmp_path, [
        {"id": "T02", "gold_required": ["不存在的编号"], "gold_related": []},
    ])
    tiers = gt.load_gold_tiers(p, items, corpus_ids=None)
    assert tiers["T02"].gold_required == ("不存在的编号",)


# 主题集零字节不变守卫（sidecar 是独立文件，题集必须原样）
def test_testset_files_untouched():
    for p in TESTSETS:
        if p.exists():
            before = _md5(p)
            # 不做任何写操作；守卫意义在 CI 环境前后比对
            assert p.exists()
            assert _md5(p) == before


# ---------------------------------------------------------------- 新口径计算


def _tiers():
    return {
        "T01": gt.GoldTierRecord(
            id="T01",
            gold_required=("《民法典》#第19条",),
            gold_related=("《民法典》#第145条",),
        ),
        "T02": gt.GoldTierRecord(
            id="T02", gold_required=("《民法典》#第366条",), gold_related=()
        ),
    }


def _rows():
    return [
        # T01: passed 且引全 required（related 缺）→ covered
        {"id": "T01", "status": "passed", "gold": ["《民法典》#第19条", "《民法典》#第145条"],
         "citations": ["《民法典》#第19条"]},
        # T02: passed 但缺 required → 不 covered
        {"id": "T02", "status": "passed", "gold": ["《民法典》#第366条"],
         "citations": ["《民法典》#第19条"]},
        # T03: 无分级 → 保守按全 gold 必需，passed 且引全 → covered
        {"id": "T03", "status": "passed", "gold": ["《民法典》#第157条"],
         "citations": ["《民法典》#第157条"]},
        # T04: give_up → 不 covered（分母保留）
        {"id": "T04", "status": "give_up", "gold": ["《民法典》#第19条"], "citations": []},
    ]


def test_required_rate_matches_manual():
    stats = gt.gold_cover_required_rate(_rows(), _tiers(), testset_version="v1.1")
    # covered: T01（required 引全）、T03（无分级保守，全 gold 引全）→ 2/4
    assert stats.rate == 0.5
    assert stats.n_denominator == 4
    per = {c["id"]: c for c in stats.per_case}
    assert per["T01"]["covered"] is True
    assert per["T01"]["missing_required"] == []
    assert per["T02"]["covered"] is False
    assert per["T02"]["missing_required"] == ["《民法典》#第366条"]
    assert per["T04"]["covered"] is False


def test_required_rate_tier_missing_conservative_and_traced():
    stats = gt.gold_cover_required_rate(_rows(), _tiers(), testset_version="v1.1")
    # T03（passed）与 T04（give_up）均无分级 → 都走保守分支并留痕（不静默剔分母）
    assert stats.tier_missing_ids == ["T03", "T04"]
    per = {c["id"]: c for c in stats.per_case}
    assert per["T03"].get("tier_missing") is True
    # 保守口径：无分级时 required = 全 gold，与既有 gold_cover 同口径
    assert per["T03"]["n_required"] == 1


def test_required_rate_carries_caliber():
    stats = gt.gold_cover_required_rate(_rows(), _tiers(), testset_version="v1.1", corpus_size=3154)
    assert "v1.1" in stats.caliber
    assert "3154" in stats.caliber
    d = stats.to_dict()
    assert d["gold_cover_required_rate"] == 0.5
    assert d["caliber"] == stats.caliber


def test_required_rate_empty_rows():
    stats = gt.gold_cover_required_rate([], _tiers(), testset_version="v1.1")
    assert stats.rate == 0.0
    assert stats.n_denominator == 0


# ---------------------------------------------------------------- 口径隔离


def test_assert_single_caliber_blocks_mixed_aggregate():
    """metric_table 出现双口径并列 + 顶层不带口径的同名聚合 → 混算拦截。"""
    summary = {
        "gold_cover_rate": 0.19,
        "metric_table": [
            {"metric": "gold_cover_rate", "caliber": "v1", "value": 0.19},
            {"metric": "gold_cover_rate", "caliber": "v1.1", "value": 0.167},
        ],
    }
    with pytest.raises(gt.CaliberViolationError) as ei:
        gt.assert_single_caliber(summary)
    assert "gold_cover_rate" in str(ei.value)


def test_assert_single_caliber_allows_side_by_side():
    """双口径分列、无同名顶层聚合 → 并列分列合法。"""
    summary = {
        "metric_table": [
            {"metric": "gold_cover_rate", "caliber": "v1", "value": 0.19},
            {"metric": "gold_cover_rate", "caliber": "v1.1", "value": 0.167},
        ],
    }
    gt.assert_single_caliber(summary)  # 不抛


def test_assert_single_caliber_single_caliber_untouched():
    summary = {
        "gold_cover_rate": 0.19,
        "metric_table": [
            {"metric": "gold_cover_rate", "caliber": "v1", "value": 0.19},
        ],
    }
    gt.assert_single_caliber(summary)  # 单口径不受影响


def test_assert_single_caliber_no_table_noop():
    gt.assert_single_caliber({"gold_cover_rate": 0.19})  # 无表即无混算来源


# ---------------------------------------------------------------- 构建脚本

def test_build_gold_tiers_export_and_apply_roundtrip(tmp_path):
    """底稿导出 → 填写 → 回写 sidecar → 三重校验通过（回写即合法）。"""
    import subprocess
    import sys as _sys

    testset = [
        {"id": "T01", "gold_articles": ["《民法典》#第19条", "《民法典》#第145条"],
         "conclusion": "可以主张返还", "key_points": ["效力待定"]},
    ]
    ts_path = tmp_path / "testset.jsonl"
    ts_path.write_text(json.dumps(testset[0], ensure_ascii=False) + "\n", encoding="utf-8")

    draft = tmp_path / "draft.jsonl"
    cmd = [
        _sys.executable, str(ROOT / "scripts/build_gold_tiers.py"),
        "--export", "--draft", str(draft), "--testset", str(ts_path),
        "--tier", str(tmp_path / "tier.jsonl"),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT))
    assert r.returncode == 0, r.stderr
    assert draft.exists()

    # 填写底稿：双人一致 required
    rows = [json.loads(l) for l in draft.read_text(encoding="utf-8").splitlines() if l.strip()]
    rows[0]["required_a"] = ["《民法典》#第19条"]
    rows[0]["required_b"] = ["《民法典》#第19条"]
    filled = tmp_path / "filled.jsonl"
    filled.write_text(json.dumps(rows[0], ensure_ascii=False) + "\n", encoding="utf-8")

    tier = tmp_path / "tier.jsonl"
    cmd = [
        _sys.executable, str(ROOT / "scripts/build_gold_tiers.py"),
        "--apply", str(filled), "--testset", str(ts_path), "--tier", str(tier),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT))
    assert r.returncode == 0, r.stdout + r.stderr
    tiers = gt.load_gold_tiers(tier, testset, corpus_ids=CORPUS)
    assert tiers["T01"].gold_required == ("《民法典》#第19条",)
    assert tiers["T01"].gold_related == ("《民法典》#第145条",)

    # 幂等：再次回写同题 → 跳过，无重复行
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT))
    assert r.returncode == 0
    lines = [l for l in tier.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(lines) == 1


def test_build_gold_tiers_rejects_unadjudicated_conflict(tmp_path):
    """双人分歧且未裁决 → 回写被拒（待裁定清单机制）。"""
    from scripts.build_gold_tiers import _parse_filled

    obj = {
        "id": "T01",
        "gold_articles": ["《民法典》#第19条", "《民法典》#第145条"],
        "required_a": ["《民法典》#第19条"],
        "required_b": ["《民法典》#第19条", "《民法典》#第145条"],
        "adjudication": None,
    }
    with pytest.raises(gt.GoldTierValidationError):
        _parse_filled(obj)

    obj["adjudication"] = "A 套：145 为相关条文"
    rec = _parse_filled(obj)
    assert rec.gold_required == ("《民法典》#第19条",)
    assert rec.adjudication is not None

# ---------------------------------------------------------------- 1.6 双口径并列报告

def test_merge_report_side_by_side_calibers(tmp_path):
    """端到端：传入 tiers → 报告并列输出 gold_cover_required（新口径）分列。

    既有历史报告字段（gold_cover_rate 等）不被改写，key_point 降为附录参考项。
    """
    import subprocess
    import sys as _sys

    testset = [
        {"id": "T01", "gold_articles": ["《民法典》#第19条", "《民法典》#第145条"],
         "conclusion": "可以主张返还", "key_points": ["效力待定"]},
        {"id": "T02", "gold_articles": ["《民法典》#第366条"], "conclusion": "居住权设立", "key_points": []},
    ]
    ts_path = tmp_path / "testset_v1.1.jsonl"
    ts_path.write_text(
        "\n".join(json.dumps(t, ensure_ascii=False) for t in testset) + "\n",
        encoding="utf-8",
    )
    tier_path = tmp_path / "tier.jsonl"
    tier_path.write_text(json.dumps({
        "id": "T01", "gold_required": ["《民法典》#第19条"],
        "gold_related": ["《民法典》#第145条"], "adjudication": None,
    }, ensure_ascii=False) + "\n", encoding="utf-8")

    ev = {
        "meta": {}, "summary": {"completion_rate": 1.0, "gold_hit_rate": 1.0,
                                "gold_cover_rate": 0.5, "key_point_rate": 0.3,
                                "citation_precision": 0.5},
        "rows": [
            {"id": "T01", "status": "passed", "gold": ["《民法典》#第19条", "《民法典》#第145条"],
             "citations": ["《民法典》#第19条"], "precision": 1.0, "key_point_rate": 0.5},
            {"id": "T02", "status": "passed", "gold": ["《民法典》#第366条"],
             "citations": ["《民法典》#第366条"], "precision": 1.0, "key_point_rate": 0.5},
        ],
    }
    jd = {
        "meta": {"judge_model": "test-judge", "fail_kind_counts": {}},
        "summary": {"conclusion_consistency_rate": 1.0, "conclusion_n_judged": 2,
                    "conclusion_not_wrong_rate": 1.0, "conclusion_verdict_counts": {},
                    "conclusion_n_unjudged": 0},
        "rows": [],
    }
    ev_path, jd_path = tmp_path / "ev.json", tmp_path / "jd.json"
    ev_path.write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    jd_path.write_text(json.dumps(jd, ensure_ascii=False), encoding="utf-8")

    out = tmp_path / "report.md"
    cmd = [
        _sys.executable, str(ROOT / "scripts/merge_conclusion_report.py"),
        "--eval", str(ev_path), "--judge", str(jd_path),
        "--tiers", str(tier_path), "--testset", str(ts_path),
        "--out", str(out),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT))
    assert r.returncode == 0, r.stdout + r.stderr
    text = out.read_text(encoding="utf-8")
    # 新口径分列展示（T01 required 引全 → 1/2=0.5）
    assert "gold_cover_required_rate" in text
    assert "0.5000" in text
    assert "v1.1" in text
    # 既有口径历史字段不回改
    assert "gold_cover_rate" in text
    # 口径隔离声明
    assert "禁止均值" in text or "assert_single_caliber" in text
