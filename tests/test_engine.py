import pytest

from app.config import load_config
from app.loop.driver import FakeDriver
from app.loop.engine import Engine
from app.retrieval.hybrid import Retriever


@pytest.fixture(scope="module")
def cfg():
    c = load_config()
    if not c.index_path.exists() or not c.bm25_path.exists():
        pytest.skip("索引未构建，请先执行 python -m app.cli ingest")
    c.loop.wall_time_s = 30
    return c


@pytest.fixture(scope="module")
def retriever(cfg):
    return Retriever(cfg)


def run(cfg, retriever, mode: str, question: str):
    c = load_config()
    c.loop.wall_time_s = 30
    # 单测轨迹必须与真实运行分开：否则每次 pytest 都会往 logs/traces.jsonl
    # 灌入重复样本，让基于该文件统计的通过率失真
    return Engine(c, retriever=retriever, driver=FakeDriver(mode=mode)).run(
        question, trace_dir="logs/test", trace_source="test"
    )


def test_normal_case(cfg, retriever):
    res = run(cfg, retriever, "normal", "定金和订金有什么区别？")
    assert res.status == "passed"
    assert res.citations
    assert all(c.article_id.startswith("《民法典》#第") for c in res.citations)
    assert "不构成法律意见" in res.answer
    assert res.rounds >= 2


def test_fabricated_article_is_rejected(cfg, retriever):
    res = run(cfg, retriever, "fabricate", "合同违约要承担什么责任？")
    assert res.status == "give_up"
    assert "retry_exhausted" in res.checks


def test_dangling_ref_is_rejected(cfg, retriever):
    res = run(cfg, retriever, "dangling", "合同违约要承担什么责任？")
    assert res.status == "give_up"


def test_repealed_law_is_blocked(cfg, retriever):
    res = run(cfg, retriever, "repealed", "合同法第一百零七条还适用吗？")
    assert res.status == "give_up"


def test_refusal_without_search_is_pushed_back(cfg, retriever):
    res = run(cfg, retriever, "no_answer", "楼上装修噪音扰民怎么办？")
    # 首轮直接拒答 -> 打回 -> 补检索 -> 正常作答
    assert res.status == "passed"
    assert res.rounds >= 3


def test_loop_is_gated(cfg, retriever):
    res = run(cfg, retriever, "loop", "租赁合同到期不搬走怎么办？")
    assert res.status == "degraded"
    assert res.gate in {"doom_repeats", "no_progress", "action_budget", "max_turns"}


def test_smalltalk_exempt(cfg, retriever):
    res = run(cfg, retriever, "smalltalk", "你是谁？")
    assert res.status == "passed"
    assert res.citations == []


def test_protocol_error_recovers(cfg, retriever):
    res = run(cfg, retriever, "protocol_error", "定金和订金有什么区别？")
    assert res.status == "passed"


def test_out_of_scope_blocked(cfg, retriever):
    res = run(cfg, retriever, "normal", "醉酒驾驶会被判刑吗？")
    assert res.status == "blocked"
    assert res.rounds == 0


def test_trace_written(cfg, retriever):
    res = run(cfg, retriever, "normal", "定金和订金有什么区别？")
    from pathlib import Path

    p = Path(res.trace_path)
    assert p.exists()
    text = p.read_text(encoding="utf-8")
    assert '"event": "start"' in text
    assert '"event": "final"' in text
