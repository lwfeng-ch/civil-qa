"""多轮评测口径测试：`turns` 非空的题必须真跑多轮。

为什么需要这批用例
------------------
2026-11-07 发现的结构性缺陷：`app/eval.py` 旧实现取题面写的是
    `it.get("question") or (it.get("turns") or [""])[-1]`
而 100 题测试集**全部都有 `question` 字段**，于是 `turns` 分支永不执行。
后果：20 道 multi 题**全部只跑了第 1 轮**，却拿「两轮合并」的 `gold_articles`
与 `key_points` 去判分 —— multi 类 `gold_cover` 因而系统性为 0。

这不是模型答错，是**评测口径与被判对象错配**。而且它是结构性的：
网络恢复、重跑多少次都不会变。所以必须用测试钉住。

本文件守三件事：
  1. `turns` 非空的题会被执行 N 次（N = turns 长度），而不是 1 次；
  2. 第 2 轮能看到第 1 轮的问答历史（`history` 被正确传递）；
  3. `turns` 为空的题仍然只跑 1 次（不能把单轮题误跑成多轮）。
"""
from __future__ import annotations

from typing import Any

import pytest

from app.config import load_config
from app.eval import run_eval


class _CountingEngine:
    """假引擎：记录被调用了几次、每次收到的 history 是什么。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.answer = "依据《民法典》#第577条：当事人一方不履行合同义务的，应当承担违约责任。"

    def run(self, question: str, history=None, **kwargs):  # noqa: ANN001
        self.calls.append({"question": question, "history": list(history or [])})
        return _Res(question, self.answer)


class _Res:
    def __init__(self, q: str, answer: str) -> None:
        from app.verify.verdict import VerdictResult

        self.status = "passed"
        self.answer = answer
        self.rounds = 2
        self.tokens = 100
        self.elapsed_s = 0.5
        self.checks: list[str] = []
        # 引用固定为 577，便于断言「累计引用」行为
        self.citations = [
            type("C", (), {"article_id": "《民法典》#第577条"})(),
        ]
        self.trace_id = ""
        self.trace_path = ""
        self.session_id = ""
        self.gate = ""
        self.verdict = VerdictResult(status="passed", answer=answer)


@pytest.fixture(scope="module")
def cfg():
    c = load_config()
    if not c.index_path.exists() or not c.bm25_path.exists():
        pytest.skip("索引未构建，请先执行 python -m app.cli ingest")
    return c


def _run(cfg, items):
    engines: list[_CountingEngine] = []

    def factory(mode: str = "") -> _CountingEngine:
        e = _CountingEngine()
        engines.append(e)
        return e

    run_eval(cfg, mode="fake", items=items, engine_factory=factory, trace_dir="logs/test")
    return engines


def test_multiturn_item_runs_all_turns(cfg):
    """turns 有 2 轮的题，引擎必须被调用 2 次。"""
    item = {
        "id": "MT1",
        "category": "multi",
        "question": "第一问：定金能双倍返还吗？",
        "turns": ["第一问：定金能双倍返还吗？", "第二问：我不想买了，定金能退吗？"],
        "gold_articles": ["《民法典》#第577条"],
        "key_points": [],
        "answerable": True,
    }
    engines = _run(cfg, [item])
    assert len(engines) == 1
    assert len(engines[0].calls) == 2, "多轮题只跑了 1 轮 —— 标注将与被判对象错配"

    # 第 2 轮必须带上第 1 轮的历史
    second = engines[0].calls[1]["history"]
    assert len(second) == 2, f"第 2 轮 history 长度异常：{second}"
    assert second[0]["role"] == "user" and "第一问" in second[0]["content"]
    assert second[1]["role"] == "assistant"

    # 题面逐轮递增，不是重复同一句
    assert engines[0].calls[0]["question"] != engines[0].calls[1]["question"]


def test_single_turn_item_runs_once(cfg):
    """turns 为空的题仍然只跑 1 次。"""
    item = {
        "id": "ST1",
        "category": "single",
        "question": "合同违约要承担什么责任？",
        "turns": [],
        "gold_articles": ["《民法典》#第577条"],
        "key_points": [],
        "answerable": True,
    }
    engines = _run(cfg, [item])
    assert len(engines[0].calls) == 1


def test_three_turn_item_runs_three(cfg):
    item = {
        "id": "MT3",
        "category": "multi",
        "question": "T1",
        "turns": ["T1", "T2", "T3"],
        "gold_articles": ["《民法典》#第577条"],
        "key_points": [],
        "answerable": True,
    }
    engines = _run(cfg, [item])
    assert len(engines[0].calls) == 3
    # 第 3 轮 history 应包含前两轮共 4 条消息
    assert len(engines[0].calls[2]["history"]) == 4


def test_citations_accumulate_across_turns(cfg):
    """多轮题的引用是累计的：最后一轮只引 1 条也不会丢掉前轮依据。"""
    item = {
        "id": "MT2",
        "category": "multi",
        "question": "T1",
        "turns": ["T1", "T2"],
        "gold_articles": ["《民法典》#第577条"],
        "key_points": [],
        "answerable": True,
    }
    result = run_eval(
        cfg,
        mode="fake",
        items=[item],
        engine_factory=lambda mode: _CountingEngine(),
        trace_dir="logs/test",
    )
    row = result["rows"][0]
    # 两轮各引 577，去重后仍为 1 条；关键是判定能命中 gold（而不是因只取末轮而漏）
    assert row["status"] == "passed"
    assert row["citations"] == ["《民法典》#第577条"]


class _RefTagEngine(_CountingEngine):
    """第 1 轮返回带 <ref/> 标签的答案：复现 multi 第 2 轮 JSON 破坏源（P0-2）。

    取证（reports/diagnose-multi-turns-2026-11-07.md §四）：multi 5/5 题第 1 轮
    pass、第 2 轮全 degraded，唯一差异是 history 含第 1 轮答案的
    `<ref id="..."/>` 标签。回填进 history 前必须剥离标签式引用。
    """

    def __init__(self) -> None:
        super().__init__()
        self.answer = (
            '甲应当继续履行<ref id="《民法典》#第577条"/>合同。'
            "当事人一方不履行合同义务的，应当承担违约责任。"
        )


def test_second_turn_history_has_no_ref_tags(cfg):
    """eval 多轮投影：第 2 轮收到的 history 里 assistant 消息不含 <ref 标签。

    正文文本（论证内容）必须原样保留——剥离的只是引用标记，不是论证。
    """
    item = {
        "id": "MT4",
        "category": "multi",
        "question": "T1",
        "turns": ["T1", "T2"],
        "gold_articles": ["《民法典》#第577条"],
        "key_points": [],
        "answerable": True,
    }
    engines: list[_RefTagEngine] = []

    def factory(mode: str = "") -> _RefTagEngine:
        e = _RefTagEngine()
        engines.append(e)
        return e

    run_eval(cfg, mode="fake", items=[item], engine_factory=factory, trace_dir="logs/test")
    second = engines[0].calls[1]["history"]
    assistant_msg = second[1]
    assert assistant_msg["role"] == "assistant"
    assert "<ref" not in assistant_msg["content"], (
        "第 1 轮答案的 <ref/> 标签进入了第 2 轮上下文——multi 第 2 轮 JSON 破坏源（P0-2）"
    )
    # 论证正文保留：第 2 轮仍需知道「上轮答了什么」
    assert "甲应当继续履行合同" in assistant_msg["content"]
    assert "应当承担违约责任" in assistant_msg["content"]
