# -*- coding: utf-8 -*-
"""配对噪声带判定与口径声明（M6）回归守卫。

覆盖 tasks.md 6.1 / 6.2 的验收条件：
- 四档噪声带逐例断言（含边界 1/2 题）；n=0 → inconclusive；
- 既有配对统计字段（n_up/n_down/n_same）不回归；
- 全量无 purpose / 非法 purpose 被拦截；
- 病题跑批标注 disease_set；
- 原子写（模拟中断不产生半截正式文件）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.run_eval import (  # noqa: E402
    CaliberViolationError,
    atomic_write_json,
    attach_caliber,
    paired_verdict,
)


# ---------------------------------------------------------------- 6.2 噪声带

def test_paired_verdict_improved():
    assert paired_verdict(30, 3, 3) == "improved"    # diff=+3 ≥ band2
    assert paired_verdict(30, 2, 2) == "improved"    # diff=+2 恰达 band
    assert paired_verdict(100, 7, 7, band=5) == "improved"


def test_paired_verdict_degraded():
    assert paired_verdict(30, 3, 0) == "degraded"    # diff=-3
    assert paired_verdict(30, 2, 0) == "degraded"    # diff=-2 恰达 band


def test_paired_verdict_inconclusive_within_band():
    """30 题档差值 <2 题不判定（噪声带）。"""
    assert paired_verdict(30, 1, 1) == "inconclusive"   # diff=0
    assert paired_verdict(30, 2, 1) == "inconclusive"   # diff=+1 < 2
    assert paired_verdict(30, 3, 1) == "inconclusive"   # diff=-1
    assert paired_verdict(30, 0, 0) == "inconclusive"


def test_paired_verdict_n_zero():
    assert paired_verdict(0, 0, 0) == "inconclusive"
    assert paired_verdict(-1, 0, 0) == "inconclusive"


def test_paired_verdict_four_tier_bands():
    """四档 12/30/48/100 各自噪声带由调用方传入。"""
    assert paired_verdict(12, 2, 2, band=2) == "improved"
    assert paired_verdict(30, 2, 2, band=2) == "improved"
    assert paired_verdict(48, 4, 4, band=3) == "improved"
    assert paired_verdict(48, 3, 3, band=3) == "improved"   # diff=3 恰达 band3
    assert paired_verdict(100, 9, 9, band=5) == "improved"
    assert paired_verdict(100, 6, 6, band=5) == "improved"  # diff=6 ≥5


def test_paired_verdict_deterministic():
    for args in ((30, 4, 3), (30, 4, 0), (0, 0, 0), (12, 2, 1)):
        assert paired_verdict(*args) == paired_verdict(*args)


# ---------------------------------------------------------------- 6.1 口径声明

def test_attach_caliber_full_requires_purpose():
    with pytest.raises(CaliberViolationError):
        attach_caliber({}, testset_version="v1.1", corpus_size=3154,
                       purpose=None, n_items=100)
    with pytest.raises(CaliberViolationError):
        attach_caliber({}, testset_version="v1.1", corpus_size=3154,
                       purpose="disease_set", n_items=100)
    with pytest.raises(CaliberViolationError):
        attach_caliber({}, testset_version="v1.1", corpus_size=3154,
                       purpose="random_purpose", n_items=100)


def test_attach_caliber_full_three_valid_purposes():
    for purpose in ("final_verdict", "paper_number", "protocol_acceptance"):
        s = {}
        attach_caliber(s, testset_version="v1.1", corpus_size=3154,
                       purpose=purpose, n_items=100)
        assert s["caliber"]["purpose"] == purpose
        assert s["caliber"]["testset_version"] == "v1.1"
        assert s["caliber"]["corpus_size"] == 3154


def test_attach_caliber_stratified_no_purpose_required():
    """非全量（如 30 题分层）不强制声明 purpose。"""
    s = {"sampling": {"how": "stratified"}}
    attach_caliber(s, testset_version="v1.1", corpus_size=3154, purpose=None, n_items=30)
    assert s["caliber"]["purpose"] is None


def test_attach_caliber_disease_set_auto_label():
    """病题定向自动标注 disease_set（不占分层配额）。"""
    s = {"sampling": {"how": "disease_set"}}
    attach_caliber(s, testset_version="v1.1", corpus_size=3154, purpose=None, n_items=6)
    assert s["caliber"]["purpose"] == "disease_set"


# ---------------------------------------------------------------- 6.1 原子写

def test_atomic_write_json_complete(tmp_path):
    target = tmp_path / "out.json"
    atomic_write_json(target, {"a": 1})
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 1}
    # 无残留 .tmp 文件
    assert not (tmp_path / "out.json.tmp").exists()


def test_atomic_write_json_replaces_existing(tmp_path):
    target = tmp_path / "out.json"
    target.write_text('{"old": true}', encoding="utf-8")
    atomic_write_json(target, {"new": True})
    assert json.loads(target.read_text(encoding="utf-8")) == {"new": True}


def test_atomic_write_no_half_file_on_failure(tmp_path, monkeypatch):
    """模拟写入中断：正式文件不被半截内容覆盖（临时文件机制保证）。"""
    target = tmp_path / "out.json"
    target.write_text('{"complete": true}', encoding="utf-8")

    original = Path.write_text

    def _boom(self, *a, **kw):
        if self.name.endswith(".tmp"):
            original(self, '{"half": ', encoding="utf-8")
            raise OSError("simulated disk full")
        return original(self, *a, **kw)

    monkeypatch.setattr(Path, "write_text", _boom)
    with pytest.raises(OSError):
        atomic_write_json(target, {"new": True})
    # 正式文件保持完整旧内容（未产生半截正式文件）
    assert json.loads(target.read_text(encoding="utf-8")) == {"complete": True}