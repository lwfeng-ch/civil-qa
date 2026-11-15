# -*- coding: utf-8 -*-
'''分级拒答的反事实守卫：默认关；关掉时 RunResult.to_dict() 逐位等于改动前。

核心口径（交接文档 §3.6.1）：status 是流程结局，answer_class 是答案等级，两套判据。
正确拒答（超范围 / 检索后确无依据）必须标 is_correct_refusal=True，不许当缺陷去修。
'''
from __future__ import annotations

from app.loop import discipline, refusal
from app.loop.engine import Engine, RunResult

LEGACY_KEYS = {
    'status', 'answer', 'citations', 'rounds', 'tokens', 'elapsed_s', 'gate',
    'gate_reason', 'attempts', 'evidence_ids', 'checks', 'trace_path',
    'session_id', 'trace_id',
}


def _both_off(monkeypatch):
    monkeypatch.delenv(discipline.SWITCH_ENV, raising=False)
    monkeypatch.delenv(refusal.SWITCH_ENV, raising=False)


def test_switch_defaults_off():
    assert refusal.switch_on({}) is False
    assert refusal.switch_on({refusal.SWITCH_ENV: '1'}) is True


def test_seven_answer_classes():
    assert len(refusal.ANSWER_CLASSES) == 7
    assert set(refusal.ANSWER_CLASSES) == {
        refusal.ANSWERABLE,
        refusal.PARTIALLY,
        refusal.INSUFFICIENT,
        refusal.OUT_OF_SCOPE,
        refusal.VERIFICATION_FAILED,
        refusal.EXECUTION_DEGRADED,
        refusal.MAX_ITERATIONS,
    }


def test_out_of_scope_is_a_correct_refusal():
    info = refusal.classify('blocked', ['scope:刑事法律问题'])
    assert info.answer_class == refusal.OUT_OF_SCOPE
    assert info.reason_code == refusal.CODE_SCOPE
    assert info.is_correct_refusal is True


def test_legitimate_refusal_is_a_correct_refusal():
    info = refusal.classify('give_up', ['legitimate_refusal'])
    assert info.answer_class == refusal.INSUFFICIENT
    assert info.reason_code == refusal.CODE_EMPTY_EVIDENCE
    assert info.is_correct_refusal is True


def test_verification_failures_are_not_correct_refusals():
    exhausted = refusal.classify('give_up', ['retry_exhausted'])
    repeated = refusal.classify('give_up', ['repeated_answer'])
    assert exhausted.answer_class == refusal.VERIFICATION_FAILED
    assert repeated.answer_class == refusal.VERIFICATION_FAILED
    assert exhausted.reason_code != repeated.reason_code
    assert exhausted.is_correct_refusal is False
    assert repeated.is_correct_refusal is False


def test_passed_maps_to_answerable_or_partial():
    assert refusal.classify('passed').answer_class == refusal.ANSWERABLE
    partial = refusal.classify('passed', [], coverage={'status': 'partially_covered'})
    assert partial.answer_class == refusal.PARTIALLY


def test_degraded_splits_resource_from_upstream():
    turns = refusal.classify('degraded', ['gate:max_turns'], 'max_turns')
    assert turns.answer_class == refusal.MAX_ITERATIONS
    transport = refusal.classify('degraded', ['gate:transport_failure'], 'transport_failure')
    assert transport.answer_class == refusal.EXECUTION_DEGRADED
    protocol = refusal.classify('degraded', ['gate:protocol_failure'], 'protocol_failure')
    assert protocol.reason_code == refusal.CODE_PROTOCOL


def test_reason_codes_are_machine_readable():
    codes = {
        refusal.classify('blocked', ['scope:x']).reason_code,
        refusal.classify('passed').reason_code,
        refusal.classify('give_up', ['legitimate_refusal']).reason_code,
        refusal.classify('give_up', ['retry_exhausted']).reason_code,
        refusal.classify('degraded', [], 'transport_failure').reason_code,
    }
    for code in codes:
        assert code == code.upper()
        assert ' ' not in code
        assert code.isascii()


def test_to_dict_is_bit_identical_when_off(monkeypatch):
    _both_off(monkeypatch)
    res = RunResult(status='passed', answer='x')
    assert set(res.to_dict()) == LEGACY_KEYS


def test_enrich_is_noop_when_off(monkeypatch):
    _both_off(monkeypatch)
    engine = Engine.__new__(Engine)
    res = RunResult(status='passed', answer='定金应当双倍返还')
    out = engine._enrich(res, '定金和订金有什么区别？')
    assert out is res
    assert out.answer_frame == {}
    assert out.coverage == {}
    assert out.answer_class == ''
    assert out.reason_code == ''
    assert out.checks == []
    assert set(out.to_dict()) == LEGACY_KEYS


def test_enrich_fills_tiers_when_on(monkeypatch):
    monkeypatch.setenv(discipline.SWITCH_ENV, '1')
    monkeypatch.setenv(refusal.SWITCH_ENV, '1')
    engine = Engine.__new__(Engine)
    res = RunResult(
        status='blocked',
        answer='该问题超出本系统的民事法律咨询范围。',
        checks=['scope:刑事法律问题'],
    )
    engine._enrich(res, '偷东西判几年？')
    assert res.answer_class == refusal.OUT_OF_SCOPE
    assert res.reason_code == refusal.CODE_SCOPE
    d = res.to_dict()
    assert d['answer_class'] == refusal.OUT_OF_SCOPE
    assert d['reason_code'] == refusal.CODE_SCOPE
    assert d['answer_frame']['answer_type']
    assert d['coverage']['status']


def test_enrich_logs_reason_code(monkeypatch, caplog):
    monkeypatch.delenv(discipline.SWITCH_ENV, raising=False)
    monkeypatch.setenv(refusal.SWITCH_ENV, '1')
    engine = Engine.__new__(Engine)
    res = RunResult(status='degraded', answer='x', gate='max_turns', checks=['gate:max_turns'])
    with caplog.at_level('INFO', logger='app.loop.engine'):
        engine._enrich(res, '问题')
    joined = ' '.join(rec.getMessage() for rec in caplog.records)
    assert 'answer_class=max_iterations_reached' in joined
    assert 'reason_code=' in joined
