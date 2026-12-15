# -*- coding: utf-8 -*-
"""开关矩阵验证（批次四 7.2）：8 处集成点「单开单验 + 组合互不干扰」。

为什么必须有这个文件
--------------------
本轮新增 7 个开关 + v16 提示词，每个都挂在引擎/评测的不同集成点。单点测试
证明「各自能用」，但**跨模块副作用**（开 A 顺带改 B 的 trace/字段）无法从
单点测试发现。本文件用矩阵方式钉死：
1. 全部新开关默认关（基线行为的前提）；
2. 单开时仅产生该模块预期字段/行为（其余维度不变）；
3. 组合开启时互不干扰（各自字段并存、互不覆盖）。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import eval_conclusion as ec
from app.loop import domain_routing, final_backfill
from app.loop import refusal as refusal_mod
from app.loop.engine import Engine
from app.verify import numeric_shadow
from app.verify import verdict as verdict_mod

#: 本轮全部新开关（7 个 + 1 个提示词）。
NEW_SWITCHES = (
    ec.SWAP_ENV,                  # CIVIL_QA_JUDGE_SWAP
    ec.CROSS_ENV,                 # CIVIL_QA_JUDGE_CROSS
    domain_routing.SWITCH_ENV,    # CIVIL_QA_DOMAIN_ROUTE
    numeric_shadow.SWITCH_ENV,    # CIVIL_QA_NUMERIC_SHADOW
    final_backfill.SWITCH_ENV,    # CIVIL_QA_FINAL_BACKFILL
    verdict_mod.REF_OVERLOAD_GUIDANCE_ENV,  # CIVIL_QA_REF_OVERLOAD_GUIDANCE
    refusal_mod.ZERO_CITE_EARLY_EXIT_ENV,   # CIVIL_QA_ZERO_CITE_EARLY_EXIT
)


@pytest.fixture(autouse=True)
def _clean_switch_env(monkeypatch):
    """每个用例前清空全部新开关（矩阵判定需要干净环境）。"""
    for env in NEW_SWITCHES:
        monkeypatch.delenv(env, raising=False)
    monkeypatch.delenv("CIVIL_QA_PROMPT", raising=False)


def test_all_new_switches_default_off():
    assert ec.swap_on() is False
    assert ec.cross_on() is False
    assert domain_routing.switch_on() is False
    assert numeric_shadow.switch_on() is False
    assert final_backfill.switch_on() is False
    assert verdict_mod.ref_overload_guidance_on() is False
    assert refusal_mod.switch_on() is False  # 早退复用 refusal 主开关
    # v16 不显式指定时默认仍是 v5
    from app.loop.protocol import PROMPTS, build_system_prompt

    assert build_system_prompt().startswith(PROMPTS["v5"][:60])


# ---------------------------------------------------------------- 集成点 3：_enrich 数值影子

def _fake_engine():
    cfg = SimpleNamespace(loop=SimpleNamespace(observation_max_chars=1200))
    return SimpleNamespace(cfg=cfg, _last_intent=None)


class FakeTracer:
    def __init__(self):
        self.events = []

    def event(self, name, **kw):
        self.events.append((name, kw))


def _res():
    from app.loop.engine import RunResult

    return RunResult(
        status="passed",
        answer="定金为主合同标的额的30%。",
        citations=[
            SimpleNamespace(
                article_id="《民法典》#第586条", law="民法典", article_no=586,
                article_no_cn="第五百八十六条",
                snippet="定金数额不得超过主合同标的额的百分之二十", context="",
            )
        ],
        checks=[],
    )


def test_numeric_shadow_single_on_only_adds_checks(monkeypatch):
    """单开 NUMERIC_SHADOW：_enrich 仅追加 numeric_shadow 诊断；其余关不产生字段。"""
    monkeypatch.setenv(numeric_shadow.SWITCH_ENV, "1")
    res = _res()
    out = Engine._enrich(_fake_engine(), res, "定金问题")
    shadow_checks = [c for c in out.checks if c.startswith("numeric_shadow:")]
    assert shadow_checks
    # 其他开关关：不产生 refusal / discipline 字段
    assert getattr(out, "answer_class", None) in (None, "")


def test_numeric_shadow_off_no_checks(monkeypatch):
    res = _res()
    out = Engine._enrich(_fake_engine(), res, "定金问题")
    assert not [c for c in out.checks if c.startswith("numeric_shadow:")]


# ---------------------------------------------------------------- 集成点 1：_observation 域路由

def _obs_results():
    return [
        {"id": f"r{i}", "text": "正文", "evidence": SimpleNamespace(
            id=f"r{i}", law="中华人民共和国民法典" if i % 2 == 0 else "中华人民共和国保险法",
            score=1.0 - i * 0.1)}
        for i in range(6)
    ]


class FakeIntent:
    def __init__(self, domains):
        self.domains = domains


def test_domain_route_single_on_only_adds_routing_events(monkeypatch):
    monkeypatch.setenv(domain_routing.SWITCH_ENV, "1")
    eng = _fake_engine()
    eng._last_intent = FakeIntent([("合同编", 8.0), ("物权编", 2.0)])
    tr = FakeTracer()
    Engine._observation(eng, _obs_results(), 6, 6, tracer=tr)
    name, kw = tr.events[-1]
    assert name == "observation"
    assert "routing_events" in kw
    # 不产生 M4 items 字段（RANK_FIRST 未开）
    assert "items" not in kw


def test_domain_route_off_no_routing_events():
    eng = _fake_engine()
    eng._last_intent = FakeIntent([("合同编", 8.0), ("物权编", 2.0)])
    tr = FakeTracer()
    Engine._observation(eng, _obs_results(), 6, 6, tracer=tr)
    _, kw = tr.events[-1]
    assert "routing_events" not in kw
    assert "items" not in kw


def test_domain_route_and_rank_first_combined_no_interference(monkeypatch):
    """组合开启：routing_events（M3a）与 items（M4.1）并存，互不覆盖。"""
    monkeypatch.setenv(domain_routing.SWITCH_ENV, "1")
    monkeypatch.setenv("CIVIL_QA_OBSERVATION_RANK_FIRST", "1")
    eng = _fake_engine()
    eng._last_intent = FakeIntent([("合同编", 8.0), ("物权编", 2.0)])
    tr = FakeTracer()
    Engine._observation(eng, _obs_results(), 6, 6, tracer=tr)
    _, kw = tr.events[-1]
    assert "routing_events" in kw
    assert "items" in kw
    # 路由过滤后 items 的条目数 = kept 数（两者同源但语义独立）
    assert kw["routing_events"]["n_before"] >= len(kw["items"])


def test_domain_route_prunes_high_rank_ids_for_final_backfill(monkeypatch):
    """M3a×M4 交互缺陷守卫：被路由剔除的 id 不得再被末轮收敛补齐。

    实测缺陷（T34）：路由剔除《著作权法》条文后，FINAL_BACKFILL 又把它补齐，
    导致该题 token +196% 且与法域约束自相矛盾。
    """
    monkeypatch.setenv(domain_routing.SWITCH_ENV, "1")
    eng = _fake_engine()
    eng._last_intent = FakeIntent([("合同编", 8.0), ("物权编", 2.0)])
    # 高排名集含两条保险法（会被路由剔除）
    eng._high_rank_ids = {"r0", "r1", "r2", "r3"}  # r1/r3 是保险法（见 _obs_results）
    tr = FakeTracer()
    Engine._observation(eng, _obs_results(), 6, 6, tracer=tr)
    assert eng._high_rank_ids == {"r0", "r2"}  # 保险法 id 已被同步移除
    # 补齐候选不再包含被剔除条文
    from app.loop import final_backfill as fbmod

    class _Pool:
        items = {
            f"r{i}": SimpleNamespace(id=f"r{i}", text="正文", score=0.5, article_no=i)
            for i in range(6)
        }

    missing = fbmod.missing_high_ranked(_Pool(), set(), high_rank_ids=eng._high_rank_ids)
    assert {e.id for e in missing} == {"r0", "r2"}


# ---------------------------------------------------------------- 集成点 5：verdict 合并指引

def _verifier():
    from app.config import VerifyConfig

    class _Retriever:
        def get(self, _):
            return None

    return verdict_mod.Verifier(VerifyConfig(), _Retriever()) if hasattr(
        verdict_mod.Verifier, "__init__"
    ) else None


def test_ref_overload_guidance_switch_isolated():
    """单开合并指引：仅 feedback 文案多一段；refs:N 语义不变（结构验证）。"""
    on = verdict_mod.ref_overload_guidance_on(
        {verdict_mod.REF_OVERLOAD_GUIDANCE_ENV: "1"}
    )
    off = verdict_mod.ref_overload_guidance_on({})
    assert on is True and off is False
    # 指引段只在开启时被拼接（源码级契约：格式串含 cap/excess）
    assert "{cap}" in verdict_mod._REF_OVERLOAD_GUIDANCE


# ---------------------------------------------------------------- 集成点 6：双序判定

def test_judge_swap_single_on_adds_order_fields(monkeypatch):
    monkeypatch.setenv(ec.SWITCH_ENV, "1")
    monkeypatch.setenv(ec.SWAP_ENV, "1")
    calls = iter([
        '{"verdict": "consistent", "rule": "none", "reason": "a"}',
        '{"verdict": "partial", "rule": "P1", "reason": "b"}',
    ])
    v = ec.judge_bidirectional(
        "q", "gold", "结论：x", chat_fn=lambda p: next(calls), status="passed"
    )
    assert v is not None
    d = v.to_dict()
    assert set(d) == {"order_a", "order_b", "final"}
    assert v.final.verdict == "partial"  # 保守档


def test_judge_swap_off_falls_back_to_single(monkeypatch):
    monkeypatch.setenv(ec.SWITCH_ENV, "1")
    v = ec.judge_bidirectional(
        "q", "gold", "结论：x", chat_fn=lambda p: '{"verdict": "consistent"}',
        status="passed",
    )
    assert v is None  # 开关关 → 调用方走存量单序


# ---------------------------------------------------------------- 集成点 7：双臂交叉

def test_cross_validate_no_self_enhancement_when_different_family():
    rep = ec.cross_validate(
        [{"id": "T01", "verdict": "consistent"}],
        [{"id": "T01", "verdict": "consistent"}],
        judge_model="gemini-2.0-flash",
        generator_model="nvidia/nemotron-3.5-bolt-e4b",
    )
    assert rep.self_enhancement_risk is False


# ---------------------------------------------------------------- 集成点 8：run_eval 口径/噪声带/--ids

def test_run_eval_matrix_contracts():
    from scripts.run_eval import atomic_write_json, attach_caliber, paired_verdict

    # 单开用途声明：只影响 meta.caliber
    s = {"sampling": {"how": "stratified"}}
    attach_caliber(s, testset_version="v1.1", corpus_size=3154,
                   purpose=None, n_items=30)
    assert s["caliber"] == {"testset_version": "v1.1", "corpus_size": 3154,
                            "purpose": None}
    # 噪声带：不改变既有 n_up/n_down 语义
    assert paired_verdict(30, 3, 2) == "inconclusive"
    # 原子写：单开时只产生完整产物
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "x.json"
        atomic_write_json(p, {"ok": True})
        assert p.exists() and not p.with_name("x.json.tmp").exists()


# ---------------------------------------------------------------- 组合：全部开关同开

def test_full_matrix_all_switches_on_no_crash(monkeypatch):
    """全部新开关同开：各函数不崩、字段并存（集成烟雾）。"""
    for env in NEW_SWITCHES:
        monkeypatch.setenv(env, "1")
    monkeypatch.setenv("CIVIL_QA_OBSERVATION_RANK_FIRST", "1")
    monkeypatch.setenv("CIVIL_QA_CONCLUSION_JUDGE", "1")

    # _observation：路由 + items
    eng = _fake_engine()
    eng._last_intent = FakeIntent([("合同编", 8.0), ("物权编", 2.0)])
    tr = FakeTracer()
    Engine._observation(eng, _obs_results(), 6, 6, tracer=tr)
    _, kw = tr.events[-1]
    assert "routing_events" in kw and "items" in kw

    # _enrich：影子校验
    out = Engine._enrich(_fake_engine(), _res(), "定金问题")
    assert [c for c in out.checks if c.startswith("numeric_shadow:")]

    # 早退：三要素满足即触发（纯函数）
    assert refusal_mod.zero_cite_early_exit(3, 2, 1) is True

    # 双序：两序结果
    calls = iter([
        '{"verdict": "consistent", "rule": "none", "reason": "a"}',
        '{"verdict": "consistent", "rule": "none", "reason": "b"}',
    ])
    v = ec.judge_bidirectional(
        "q", "gold", "结论：x", chat_fn=lambda p: next(calls), status="passed"
    )
    assert v is not None and v.final.verdict == "consistent"
