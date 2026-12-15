# -*- coding: utf-8 -*-
'''确定性重试收口（retry_stop）的守卫：默认关、阈值下限 2、真值矩阵、复用既有出口。

反事实（每条都可独立变红）：
  - 把 switch_on() 的默认改成 True -> 第一条变红；
  - 把 MIN_STREAK 改成 1 -> 第二条变红（收口会抢在 no_citation_rescue 之前）；
  - 删掉 engine._run 里的 `if retry_stop.switch_on():` 分支 -> 最后一条源码断言变红。
'''
from __future__ import annotations

import inspect

import pytest

from app.loop import engine as engine_mod
from app.loop import refusal, retry_stop


def test_switch_defaults_off():
    assert retry_stop.switch_on({}) is False
    assert retry_stop.switch_on({retry_stop.SWITCH_ENV: '0'}) is False
    for v in ('1', 'true', 'YES', 'on'):
        assert retry_stop.switch_on({retry_stop.SWITCH_ENV: v}) is True, v


def test_threshold_never_below_two():
    '''阈值下限是 2：第 1 次打回必须让补救提示发出去（R-11 教训）。'''
    assert retry_stop.MIN_STREAK == 2
    assert retry_stop.thresholds({}) == (2, 2)
    z, r = retry_stop.thresholds({
        retry_stop.ZERO_CITE_STREAK_ENV: '1',
        retry_stop.REF_OVERLIMIT_STREAK_ENV: '0',
    })
    assert (z, r) == (2, 2)


def test_threshold_env_override_and_fallback():
    z, r = retry_stop.thresholds({
        retry_stop.ZERO_CITE_STREAK_ENV: '3',
        retry_stop.REF_OVERLIMIT_STREAK_ENV: 'x',
    })
    assert (z, r) == (3, 2)


def test_stop_matrix():
    f = retry_stop.stop_reason
    assert f(0, 0) is None
    assert f(1, 0) is None       # 首次零引用不收口
    assert f(0, 1) is None       # 首次超限不收口
    assert f(1, 1) is None
    assert f(2, 0) == refusal.CODE_ZERO_CITATION_UNCONVERGED
    assert f(0, 2) == refusal.CODE_REF_OVERLIMIT_UNCONVERGED
    assert f(2, 2) == refusal.CODE_ZERO_CITATION_UNCONVERGED   # 零引用优先


def test_stop_reason_is_deterministic_and_injectable():
    for args in ((2, 0), (0, 3), (1, 1)):
        assert retry_stop.stop_reason(*args) == retry_stop.stop_reason(*args)
    # 阈值可注入：同一个 (2,0) 在阈值 3 下不收口
    assert retry_stop.stop_reason(2, 0, zero_cite_threshold=3) is None


def test_terminal_answer_is_caliber_consistent():
    ans = retry_stop.terminal_answer(
        refusal.CODE_ZERO_CITATION_UNCONVERGED, ['《民法典》#第577条']
    )
    assert refusal.CODE_ZERO_CITATION_UNCONVERGED in ans
    assert '第577条' in ans          # 附已检索条文清单
    assert '暂不作答' in ans          # 拒答纪律不变
    empty = retry_stop.terminal_answer(refusal.CODE_REF_OVERLIMIT_UNCONVERGED, [])
    assert '实际检索到的条文' not in empty   # 空证据池不编造清单


def test_engine_gate_is_switch_guarded_and_precedes_retry_exhausted():
    src = inspect.getsource(engine_mod.Engine._run)
    assert 'if retry_stop.switch_on():' in src
    assert src.index('retry_stop.stop_reason') < src.index(
        'if attempts >= 1 + self.cfg.loop.verify_max_retries:'
    )


# ---------------------------------------------------------------- 端到端行为（真实引擎）

#: 上面几条是纯函数与源码契约守卫。下面三条**真跑引擎**，因为「收口能省多少轮」
#: 是本改动唯一的收益声明，必须由真实 rounds 数字证明，不能只靠源码里那行 if 的位置。


class _ZeroCiteDriver:
    """永远提交零引用答案，且每轮措辞不同。

    这是 M5 三要素早退门拦不住的形态：`repeated_answers` 恒为 0，
    只有「按打回原因连续计数」才判得出来（见 retry_stop 模块 docstring）。
    """

    def __init__(self) -> None:
        self.turn = 0

    def decide(self, messages, runtime):
        from app.loop.protocol import Decision

        self.turn += 1
        if self.turn == 1:
            return Decision(tool="submit_plan", args={"queries": ["定金和订金有什么区别？"]}, raw="plan")
        return Decision(
            tool="submit_answer",
            args={"answer": f"根据条文，可以主张相应权利（第 {self.turn} 次说明）。"},
            raw="answer",
        )


def _engine_with(driver):
    from app.config import load_config
    from app.loop.engine import Engine
    from app.retrieval.hybrid import Retriever

    c = load_config()
    c.loop.wall_time_s = 60
    return Engine(c, retriever=Retriever(c), driver=driver)


def test_zero_cite_gate_cuts_rounds_to_threshold(index_ready, tmp_path, monkeypatch):
    """开关开：第 2 次零引用打回即收口（改动前要耗到第 4 次 retry_exhausted）。"""
    monkeypatch.setenv(retry_stop.SWITCH_ENV, "1")
    eng = _engine_with(_ZeroCiteDriver())
    res = eng.run("定金和订金有什么区别？", trace_dir=str(tmp_path), trace_source="test")

    assert res.status == "give_up"                    # 拒答纪律不变
    assert "retry_stop" in res.checks
    assert refusal.CODE_ZERO_CITATION_UNCONVERGED in res.checks
    assert res.attempts == retry_stop.DEFAULT_ZERO_CITE_STREAK
    assert "retry_exhausted" not in res.checks


def test_zero_cite_switch_off_keeps_old_path(index_ready, tmp_path, monkeypatch):
    """开关关：行为逐位等于改动前（耗到重试上限，写 retry_exhausted）。"""
    monkeypatch.delenv(retry_stop.SWITCH_ENV, raising=False)
    eng = _engine_with(_ZeroCiteDriver())
    res = eng.run("定金和订金有什么区别？", trace_dir=str(tmp_path), trace_source="test")

    assert res.status == "give_up"
    assert "retry_stop" not in res.checks
    assert "retry_exhausted" in res.checks
    assert res.attempts == 1 + eng.cfg.loop.verify_max_retries


class _OverCiteDriver:
    """每轮都把证据池前 7 条全部列出：复现 too_many_refs 空转形态。"""

    def __init__(self) -> None:
        self.turn = 0

    def decide(self, messages, runtime):
        from app.loop.protocol import Decision

        self.turn += 1
        if self.turn == 1:
            return Decision(
                tool="submit_plan",
                args={"queries": ["定金和订金有什么区别？", "违约责任 定金罚则"]},
                raw="plan",
            )
        items = sorted(runtime.evidence.items.values(), key=lambda x: -x.score)
        tags = "".join(f'<ref id="{e.id}"/>' for e in items[:7])
        return Decision(tool="submit_answer", args={"answer": f"{tags}以上条文与本案相关。"}, raw="answer")


def test_ref_overlimit_gate_cuts_rounds_to_threshold(index_ready, tmp_path, monkeypatch):
    """开关开：第 2 次引用超限打回即收口，落 REF_OVERLIMIT_UNCONVERGED。"""
    monkeypatch.setenv(retry_stop.SWITCH_ENV, "1")
    eng = _engine_with(_OverCiteDriver())
    res = eng.run("定金和订金有什么区别？", trace_dir=str(tmp_path), trace_source="test")

    if res.status == "passed":
        pytest.skip("证据池不足 7 条，构造不出超限形态（环境前置缺失）")
    assert res.status == "give_up"
    assert "retry_stop" in res.checks
    assert refusal.CODE_REF_OVERLIMIT_UNCONVERGED in res.checks
    assert res.attempts == retry_stop.DEFAULT_REF_OVERLIMIT_STREAK
