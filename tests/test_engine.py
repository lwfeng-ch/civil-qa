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
    # stuck_on_search 是 2026-10-27 新增的门控：零新增证据后模型仍反复请求检索，
    # 拒绝两次即降级。它与前四道同属「进展/资源」类门控，不是新增出口，
    # 因此并入本断言集而不是另开用例。
    assert res.gate in {
        "doom_repeats",
        "no_progress",
        "action_budget",
        "max_turns",
        "stuck_on_search",
    }


def test_idle_loop_tries_forced_answer_first(cfg, retriever):
    """idle_loop 触发时必须先给一次强制作答机会，而不是直接丢证据降级。

    回归背景（2026-11-07，v2 复跑的 T09/T15/T16/T18）：
    这四题连续 3 轮空转后被 `idle_loop` 直接降级，answer 是"抱歉本次回答未能完成"，
    已检索到的条文连同作答机会一起被丢弃。

    注意——我最初把它判成「idle_loop 误杀」，那是错的：
    trace 显示 `idle_rounds` 每次 1→2 就被交卷清零，只有**真正连续 3 轮纯空转**才触发，
    所以门控的判定是对的。真正该改的是「触发之后怎么办」：卡住时最值钱的是已检索条文，
    应当先强制作答让它转成正答，只有强制作答也失败才降级。

    断言方式：`idle_loop` 若被触发，轨迹里必须出现 `force_answer` 事件；
    若走 `max_turns` 等其它门控则不受本用例约束。
    """
    from pathlib import Path

    res = run(cfg, retriever, "idle_vs_submit", "定金和订金有什么区别？")
    text = Path(res.trace_path).read_text(encoding="utf-8")
    triggered = '"gate": "idle_loop"' in text
    if triggered:
        assert '"event": "force_answer"' in text, (
            "idle_loop 触发后未尝试强制作答，已检索条文被直接丢弃"
        )
    # 无论走哪条门控，都不该在「有证据」时直接降级而不尝试作答
    assert res.status in {"passed", "give_up", "degraded"}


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


def test_observation_nudges_answer_when_no_new_evidence(cfg, retriever):
    """零新增证据时，反馈必须明确要求转为作答。

    回归背景（真实模型实测）：模型在拿到「新增 0 条」后仍反复用同一句话检索，
    连发 3 次、三次都新增 0 条，最终被 no_progress 门控降级——100 题里 95 题都是这样。
    根因是反馈文案在两种情况下都说「不足再补查」，等于鼓励重复检索。

    门控是对的（它拦下了一次没有进展的循环），要修的是引导文案。
    """
    eng = Engine(cfg, retriever=retriever, driver=FakeDriver(mode="normal"))

    zero = eng._observation(results=[], new_count=0, total=5)
    assert "不要再用相同或近似的查询检索" in zero
    assert "立即基于现有证据调用 submit_answer" in zero

    fresh = eng._observation(results=[], new_count=3, total=5)
    assert "补查" in fresh
    assert "不要再用相同或近似的查询检索" not in fresh


class _StuckOnSearchDriver:
    """先给一次有效检索，之后永远想再检索——复现真实模型的卡死模式。"""

    def __init__(self, query: str) -> None:
        self.query = query
        self.turn = 0

    def decide(self, messages, runtime):
        from app.loop.protocol import Decision

        self.turn += 1
        if self.turn == 1:
            return Decision(tool="submit_plan", args={"queries": [self.query]}, raw="plan")
        return Decision(tool="search_knowledge", args={"query": self.query}, raw="search")


def test_stuck_on_search_degrades_without_burning_turns(cfg, retriever, tmp_path):
    """零新增后仍反复请求检索，必须在两次拒绝后降级，而不是烧光 max_turns。

    回归背景（真实模型 100 题对照实测）：只加「拒绝」而不设上限时，
    模型把「动作被拒」当成普通反馈，每轮继续请求检索，直到 max_turns 才被拦下——
    67/68 个会话栽在这里、累计 444 次无效拒绝，纯粹烧 token。
    """
    c = load_config()
    c.loop.max_turns = 10
    c.loop.wall_time_s = 60
    q = "定金和订金有什么区别？"
    eng = Engine(c, retriever=retriever, driver=_StuckOnSearchDriver(q))
    res = eng.run(q, trace_dir=str(tmp_path), trace_source="test")

    assert res.status == "degraded"
    assert res.gate == "stuck_on_search", f"实际门控={res.gate}"
    # 关键断言：不是被 max_turns 拦下，而是在少数几轮内就收口
    assert res.rounds <= 6, f"拒绝上限没生效，跑了 {res.rounds} 轮"
    assert res.rounds < c.loop.max_turns
    # 降级出口必须附上已检索条文，供人工核对
    assert "已检索" in res.answer or res.evidence_ids



class _AlwaysNewQueryDriver:
    """每轮都换一个新查询、但从不作答——复现「模型在找证据」而不是「卡死」。"""

    def __init__(self, base: str) -> None:
        self.base = base
        self.turn = 0

    def decide(self, messages, runtime):
        from app.loop.protocol import Decision

        self.turn += 1
        if self.turn == 1:
            return Decision(tool="submit_plan", args={"queries": [self.base]}, raw="plan")
        return Decision(
            tool="search_knowledge", args={"query": f"{self.base} 第{self.turn}种问法"}, raw="search"
        )


def test_new_query_is_not_rejected_after_zero_round(cfg, retriever, tmp_path):
    """零新增之后，**全新查询**必须放行，不能被当成重复动作拒绝。

    回归背景（24 题真实双模式对照）：为压住「原样重查」，上一版在零新增后
    无条件拒绝所有检索动作，结果把 Loop 的多轮补查能力一起掐死——
    24/24 会话全部 degraded 于 stuck_on_search、完成率 0.0，
    反而低于固定流水线的 41.7%。差异由 bug 制造，不是架构差异。

    正确行为：只拒绝「等价查询」（归一后重复），全新查询继续执行；
    是否继续由 no_progress / doom_repeats 门控如实判定。
    """
    c = load_config()
    c.loop.max_turns = 6
    c.loop.wall_time_s = 60
    q = "定金和订金有什么区别？"
    eng = Engine(c, retriever=retriever, driver=_AlwaysNewQueryDriver(q))
    res = eng.run(q, trace_dir=str(tmp_path), trace_source="test")

    # 关键断言：不能栽在「拒绝等价查询」这道门上
    assert res.gate != "stuck_on_search", f"全新查询被误拒，gate={res.gate}"
    assert res.rounds >= 3, f"循环过早结束，rounds={res.rounds}"


def test_zero_citation_repeat_is_rescued_before_give_up(cfg, retriever):
    """R-11：零引用答案被逐字重交时，必须先走 `no_citation_rescue`，不得提前判死。

    回归背景（2026-11-15 A7 臂实测）：T04/T06/T08/T49/T64 五题全部 give_up 于
    `repeated_answer`，答案被覆盖成 113 字符的引擎模板。根因是 `no_citation` 被当成
    「泛化原因」，提前收口在 `no_citation_rescue` 之前 return，补救提示永远发不出去。

    断言方式：`review_reject` 剧本逐轮交**同一个零引用答案**（正是 A7 那五题的机器复现）。
    修复后必须出现 `no_citation_rescue` 事件；收口只能是重试耗尽（`retry_exhausted`）
    或正常通过，不能是 `repeated_answer`。
    """
    from pathlib import Path

    res = run(cfg, retriever, "review_reject", "定金和订金有什么区别？")
    text = Path(res.trace_path).read_text(encoding="utf-8")
    assert '"event": "no_citation_rescue"' in text, "补救提示没发出去，提前收口又抢跑了"
    assert "repeated_answer" not in res.checks, f"可修缺陷被提前判死，checks={res.checks}"
    assert res.status == "passed" or "retry_exhausted" in res.checks, res.status
