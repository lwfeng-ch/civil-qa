"""双模式对照：固定流水线 vs Agent Loop。

这是开题报告承诺的实验三。要证明的不是「Loop 更好」，而是「两者差异可被测量」。
因此测试重点不在指标高低，而在**对照是否公平**：

1. 两种模式共用同一个 Retriever —— 否则测出的是检索差异，不是编排差异；
2. 两种模式共用同一个 Verifier / 同一套验收规则 —— 流水线不能绕过锚定检查；
3. 两者输出结构兼容 —— 否则评测层要写分支，指标口径会分叉。
"""
from __future__ import annotations

import pytest

from app.config import load_config
from app.loop.driver import FakeDriver
from app.loop.engine import Engine
from app.loop.pipeline import FixedPipeline
from app.retrieval.hybrid import Retriever


@pytest.fixture(scope="module")
def cfg():
    c = load_config()
    # 索引是 gitignore 的：干净克隆里没有 data/index/articles.jsonl，
    # `Retriever(cfg)` 会直接抛 FileNotFoundError，让本模块 6 个用例全部 ERROR。
    #
    # 这不是「测试失败」，是「环境缺前置」——同一个仓库里 test_engine.py /
    # test_degrade.py / test_retrieval.py / test_multiturn_eval.py 都在各自的
    # cfg fixture 里做了同样的事（pytest.skip 而不是让 Retriever 崩）。
    # 本文件此前漏了这道守卫，于是 `git clone → pytest` 这条验收线在干净克隆里是红的。
    if not c.index_path.exists() or not c.bm25_path.exists():
        pytest.skip("索引未构建，请先执行 python -m app.cli ingest")
    c.retrieval.vector_enabled = False
    c.retrieval.rerank_enabled = False
    c.loop.max_turns = 4
    c.loop.wall_time_s = 30
    return c


@pytest.fixture(scope="module")
def retriever(cfg):
    return Retriever(cfg)


def _run_pipeline(cfg, retriever, question, tmp_path):
    return FixedPipeline(cfg, retriever=retriever, driver=FakeDriver(mode="normal")).run(
        question, trace_dir=str(tmp_path), trace_source="test"
    )


def _run_loop(cfg, retriever, question, tmp_path):
    return Engine(cfg, retriever=retriever, driver=FakeDriver(mode="normal")).run(
        question, trace_dir=str(tmp_path), trace_source="test"
    )


def test_pipeline_and_loop_are_interchangeable(cfg, retriever, tmp_path):
    """两者的返回结构必须兼容，评测层才能不写分支。"""
    q = "定金和订金有什么区别？"
    p = _run_pipeline(cfg, retriever, q, tmp_path)
    l = _run_loop(cfg, retriever, q, tmp_path)  # noqa: E741

    for field in ("status", "answer", "citations", "rounds", "tokens", "elapsed_s", "checks"):
        assert hasattr(p, field), f"流水线缺字段 {field}"
        assert hasattr(l, field), f"Loop 缺字段 {field}"

    # to_dict 是评测与监控层的消费入口，key 集合必须一致
    assert set(p.to_dict()) >= set(l.to_dict()) - {"mode"}


def test_pipeline_runs_single_generation(cfg, retriever, tmp_path):
    """固定流水线的轮次必须恒为 1 或 2（首答 + 至多一次重写），不能像 Loop 那样多轮。"""
    p = _run_pipeline(cfg, retriever, "定金和订金有什么区别？", tmp_path)
    assert p.rounds <= FixedPipeline.MAX_RETRY + 1
    assert p.mode == "pipeline"


def test_pipeline_shares_retriever(cfg, retriever, tmp_path):
    """共用检索层：流水线必须真的检索到条文，不能退化成不检索。"""
    p = _run_pipeline(cfg, retriever, "房东不退押金怎么办？", tmp_path)
    assert p.evidence_ids, "流水线没有拿到任何证据——对照失去意义"
    assert isinstance(p.evidence_ids, list)


@pytest.mark.parametrize("prior,applicability", [(False, "0"), (True, "1"), (False, "1")])
def test_pipeline_uses_same_prior_and_original_question(cfg, retriever, tmp_path, monkeypatch, prior, applicability):
    from app.loop import pipeline

    q = "房东不退押金怎么办？"
    calls = []
    original = pipeline.search_recorded

    def record(*args, **kwargs):
        calls.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(cfg.retrieval, "domain_prior", prior)
    monkeypatch.setenv("CIVIL_QA_APPLICABILITY", applicability)
    monkeypatch.setattr(pipeline, "search_recorded", record)
    _run_pipeline(cfg, retriever, q, tmp_path)
    assert calls
    assert all(c.get("use_domain_prior") is prior and c.get("question") == q for c in calls)


def test_pipeline_still_enforces_verifier(cfg, retriever, tmp_path):
    """流水线不能绕过验收：悬空引用必须被拦下并降级，而不是直接输出。"""
    p = _run_pipeline(cfg, retriever, "定金和订金有什么区别？", tmp_path)
    # 无论通过还是降级，都必然经过验收并留下 checks
    assert p.checks or p.status in {"blocked", "degraded"}


def test_scope_guard_identical_in_both(cfg, retriever, tmp_path):
    """超范围拦截是前置逻辑，两种模式必须一致——否则差异来自防线而不是编排。"""
    q = "醉驾判几年？"  # 刑事，超范围
    p = _run_pipeline(cfg, retriever, q, tmp_path)
    l = _run_loop(cfg, retriever, q, tmp_path)  # noqa: E741
    assert p.status == l.status == "blocked"
    assert p.checks == l.checks


def test_pipeline_writes_separate_trace_tag(cfg, retriever, tmp_path, monkeypatch):
    """轨迹里要能区分模式，否则跑完两轮后无法分组统计。

    注意 conftest 会设 CIVIL_QA_TRACE_DIR 把轨迹整体重定向到 tests/_tmp，
    所以这里先清掉该变量，确保轨迹落到本用例的 tmp_path。
    """
    import json

    monkeypatch.delenv("CIVIL_QA_TRACE_DIR", raising=False)
    _run_pipeline(cfg, retriever, "定金和订金有什么区别？", tmp_path)
    files = list(tmp_path.glob("traces*.jsonl"))
    assert files, f"未生成轨迹文件，tmp_path 内容：{list(tmp_path.iterdir())}"
    rows = [json.loads(line) for f in files for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
    starts = [r for r in rows if r["event"] == "start"]
    assert starts and starts[0].get("mode") == "pipeline"
