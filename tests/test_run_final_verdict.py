# -*- coding: utf-8 -*-
"""最终裁决报告生成器（M6，任务 6.4）回归守卫。

覆盖 tasks.md 6.3 / 6.4 的验收条件：
- 时间戳晚于产物 → 退出码 2（预注册时间戳核验）；
- 判据逐项核对与构造产物一致；
- metric_missing 显式呈现（不静默跳过）；
- 报告含判据逐项表与量化依据引用；
- 只读消费（不修改任何输入产物）；
- 预注册 schema 可验证 + 字段名与产物契约同源。
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.run_final_verdict import (  # noqa: E402
    FinalVerdictReport,

    build_final_verdict,
    run_final_verdict,
)


def _write(path: Path, obj: dict) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _fixture(tmp_path: Path):
    criteria = {
        "experiment_id": "test-exp",
        "criteria": [
            {"metric": "gold_cover_rate", "threshold": 0.24, "caliber": "v1",
             "scope": "full_100", "op": ">=", "rationale": "基线 0.19 + 预期收益"},
            {"metric": "completion_rate", "threshold": 0.94, "caliber": "v1.1",
             "scope": "full_100", "op": ">=", "rationale": "DFX 红线"},
            {"metric": "conclusion_consistency_rate", "threshold": 0.80,
             "caliber": "v1.1", "scope": "judge_artifact", "op": ">=",
             "rationale": "spec 5.6.1 规则 7"},
            {"metric": "not_exist_metric", "threshold": 1.0, "caliber": "x",
             "scope": "x", "op": ">=", "rationale": "构造缺失"},
            {"metric": "disease_zero_uninformative_give_up", "threshold": 0.0,
             "caliber": "disease_set", "scope": "disease_set", "op": "<=",
             "rationale": "定向病题零无信息量"},
        ],
        "sample": {"n": 100, "how": "full", "seed": 20261123,
                   "dims": ["category", "level"]},
    }
    ev = {
        "summary": {"gold_cover_rate": 0.26, "completion_rate": 0.95},
        "rows": [
            {"id": "T35", "status": "give_up",
             "checks": ["retry_exhausted", "REF_OVERLIMIT_UNCONVERGED"]},
            {"id": "T61", "status": "give_up", "checks": ["retry_exhausted"]},
            {"id": "T01", "status": "passed", "checks": []},
        ],
    }
    jd = {"summary": {"conclusion_consistency_rate": 0.82}, "cross_validation": {}}
    cp, ep, jp = tmp_path / "crit.json", tmp_path / "eval.json", tmp_path / "judge.json"
    _write(cp, criteria)
    time.sleep(0.05)
    _write(ep, ev)
    _write(jp, jd)
    # 显式拉开时间差（预注册时间戳核验用取整秒；0.05s 不足 1 秒会相等）
    now = time.time()
    os.utime(cp, (now - 100, now - 100))
    os.utime(ep, (now - 50, now - 50))
    return cp, ep, jp, criteria, ev, jd


def test_timestamp_inversion_returns_2(tmp_path):
    cp, ep, jp, *_ = _fixture(tmp_path)
    # eval 比 criteria 早 → 预注册时间戳核验失败（显式拉开 10 秒）
    c_mtime = cp.stat().st_mtime
    earlier = c_mtime - 10
    os.utime(ep, (earlier, earlier))
    assert run_final_verdict(cp, ep, jp) == 2


def test_criteria_missing_returns_2(tmp_path):
    cp, ep, jp, *_ = _fixture(tmp_path)
    assert run_final_verdict(tmp_path / "nope.json", ep, jp) == 2


def test_schema_invalid_returns_2(tmp_path):
    cp, ep, jp, *_ = _fixture(tmp_path)
    _write(cp, {"criteria": []})  # 缺 experiment_id
    # 时间戳倒置防不住 schema 问题时，应先过时间戳再判 schema
    time.sleep(0.02)
    _write(ep, {"summary": {}, "rows": []})
    assert run_final_verdict(cp, ep, jp) == 2


def test_criteria_itemized_verdict(tmp_path):
    cp, ep, jp, *_ = _fixture(tmp_path)
    rep = build_final_verdict(cp, ep, jp)
    assert isinstance(rep, FinalVerdictReport)
    by = {r.metric: r for r in rep.rows}
    assert by["gold_cover_rate"].status == "passed"
    assert by["completion_rate"].status == "passed"
    assert by["conclusion_consistency_rate"].status == "passed"
    assert by["not_exist_metric"].status == "metric_missing"
    # 全量产物（无 sampling.how=disease_set）→ 病题判据 scope 不适用（不参与判定）
    assert by["disease_zero_uninformative_give_up"].status == "caliber_mismatch"


def test_report_markdown_contains_criteria_table(tmp_path):
    cp, ep, jp, *_ = _fixture(tmp_path)
    rep = build_final_verdict(cp, ep, jp)
    md = rep.to_markdown()
    for m in ("gold_cover_rate", "completion_rate", "conclusion_consistency_rate",
              "not_exist_metric", "disease_zero_uninformative_give_up"):
        assert m in md
    assert "metric_missing" in md
    assert "evidence_level" not in md or "实测" in md  # 证据分级列
    assert "预注册判据" in md


def test_report_json_contract(tmp_path):
    cp, ep, jp, *_ = _fixture(tmp_path)
    d = build_final_verdict(cp, ep, jp).to_dict()
    assert set(d) == {"experiment_id", "meta", "summary", "rows"}
    assert d["meta"]["criteria_mtime"] < d["meta"]["eval_mtime"]
    assert set(d["summary"]) >= {
        "n_criteria", "n_passed", "n_failed", "n_metric_missing",
        "n_caliber_mismatch", "verdict"
    }
    # 无 failed、有 mismatch/missing → verdict 降级为 incomplete（优先报 mismatch）
    assert d["summary"]["verdict"].startswith("incomplete")


def test_output_files_written(tmp_path):
    cp, ep, jp, *_ = _fixture(tmp_path)
    prefix = tmp_path / "verdict"
    rc = run_final_verdict(cp, ep, jp, out_prefix=prefix)
    assert rc == 0
    assert prefix.with_suffix(".json").exists()
    assert prefix.with_suffix(".md").exists()
    payload = json.loads(prefix.with_suffix(".json").read_text(encoding="utf-8"))
    assert payload["experiment_id"] == "test-exp"


def test_readonly_consumption(tmp_path):
    """只读消费：裁决前后输入产物逐字节不变。"""
    cp, ep, jp, *_ = _fixture(tmp_path)
    before = {p: p.read_bytes() for p in (cp, ep, jp)}
    run_final_verdict(cp, ep, jp, out_prefix=tmp_path / "v")
    for p, b in before.items():
        assert p.read_bytes() == b


def test_delta_criteria(tmp_path):
    crit = {
        "experiment_id": "delta-exp",
        "criteria": [
            {"metric": "citation_precision", "threshold": 0.05, "caliber": "v1",
             "scope": "full_100", "op": "delta>=", "baseline": 0.30,
             "rationale": "相对基线 +0.05"},
        ],
        "sample": {"n": 100},
    }
    ev = {"summary": {"citation_precision": 0.362}, "rows": []}
    jd = {"summary": {}, "rows": []}
    cp, ep, jp = tmp_path / "c.json", tmp_path / "e.json", tmp_path / "j.json"
    _write(cp, crit)
    time.sleep(0.02)
    _write(ep, ev)
    _write(jp, jd)
    rep = build_final_verdict(cp, ep, jp)
    row = rep.rows[0]
    assert row.measured == pytest.approx(0.362)
    assert row.passed is True  # 0.362 - 0.30 = 0.062 >= 0.05


# ---------------------------------------------------------------- 6.3 schema

def test_preregister_schema_valid():
    """预注册 schema 与首份判据文档均为合法 JSON，字段完整。"""
    schema_p = ROOT / "docs/preregister/criteria.schema.json"
    doc_p = ROOT / "docs/preregister/final-verdict-qa_quality_repair.json"
    schema = json.loads(schema_p.read_text(encoding="utf-8"))
    doc = json.loads(doc_p.read_text(encoding="utf-8"))
    assert schema["required"] == ["experiment_id", "criteria", "sample"]
    item = schema["properties"]["criteria"]["items"]
    assert set(item["required"]) == {"metric", "threshold", "caliber", "scope"}
    # 文档字段与 schema 同源
    assert doc["experiment_id"]
    for c in doc["criteria"]:
        assert {"metric", "threshold", "caliber", "scope"} <= set(c)
        assert c["op"] in (">=", "<=", "delta>=")


def test_preregister_criteria_field_names_match_artifacts():
    """判据字段名与跑批产物契约同源（metric_missing 风险前置消除）。"""
    doc = json.loads(
        (ROOT / "docs/preregister/final-verdict-qa_quality_repair.json")
        .read_text(encoding="utf-8")
    )
    metrics = {c["metric"] for c in doc["criteria"]}
    # 已知产物字段（eval summary / judge summary / 计算字段）
    known = {
        "gold_cover_rate", "completion_rate", "citation_precision",
        "citation_precision_v11", "gold_cover_required_rate",
        "conclusion_consistency_rate", "tokens_per_item_ratio",
        "disease_zero_uninformative_give_up",
    }
    assert metrics <= known