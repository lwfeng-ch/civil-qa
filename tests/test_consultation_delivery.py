"""固定真实排序、服务中断与网络预算，所有传输仅到假客户端。"""

import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier
from types import SimpleNamespace

import pytest

from app import consultation as c, net
from app.config import Config, NvidiaConfig
from app.corpus.parser import Article
from app.guard.breaker import ServiceDegraded
from app.loop.driver import OpenAIDriver, Runtime
from app.loop.engine import Engine
from app.loop.evidence import EvidencePool
from app.loop.fc import FCDriver, FCFallback
from app.loop.gemini import GeminiDriver
from app.loop.pipeline import FixedPipeline
from app.loop.protocol import Decision
from app.nvidia import NvidiaClient
from app.retrieval.hybrid import Retriever, SearchHit

ENV = "CIVIL_QA_CONSULTATION"
MODES = (Engine, FixedPipeline)


def article(no, text="依据原文", law="民法典", status="现行有效"):
    return Article(law, law, no, str(no), text, status=status)


class Search:
    def __init__(self, rows):
        self.rows = rows
        self.articles = {a.id: a for row in rows for a in row}
        self.calls = 0

    def search(self, *args, **kwargs):
        row = self.rows[self.calls]
        self.calls += 1
        return [SearchHit(a, 1 / rank, "bm25") for rank, a in enumerate(row, 1)]

    def get(self, key):
        return self.articles.get(key)

    def exists(self, law, no):
        return f"《{law}》#第{no}条" in self.articles


class Script:
    def __init__(self, mode, failure=None):
        self.plan = mode is Engine
        self.failure = failure
        self.calls = []

    def decide(self, messages, runtime):
        self.calls.append(runtime.deadline_ts)
        if self.plan:
            self.plan = False
            return Decision("submit_plan", {"queries": ["租期届满", "房屋押金"]})
        if self.failure:
            raise self.failure
        return Decision("", valid=False, transport_error=True, error="HTTP 503 private-text")


@pytest.fixture
def clock(monkeypatch):
    fake = SimpleNamespace(now=100.0, waits=[])

    def wait(seconds):
        fake.waits.append(seconds)
        fake.now += seconds

    monkeypatch.setattr(time, "time", lambda: fake.now)
    monkeypatch.setattr(time, "sleep", wait)
    return fake


def test_first_per_query_then_rrf_and_stable_ties():
    from app.loop.degraded import select_evidence

    valid = {str(n): article(n) for n in range(1, 6)}
    ranks = [["5", "1", "1", "3"], ["4", "3", "2"], ["5", "2", "3"]]
    assert select_evidence(ranks, valid, ()) == ["5", "4", "3"]
    assert select_evidence([["5", "4"], ["5", "3"]], valid, ()) == ["5", "4", "3"]
    assert select_evidence([["1"], ["3"], ["2"], ["4"]], valid, ()) == ["1", "3", "2"]
    assert select_evidence([], valid, ()) == []


def test_remedy_and_transition_only_from_prior_retrieval():
    from app.loop.degraded import select_evidence

    remedy = article(236, "妨害物权或者可能妨害物权的，权利人可以请求排除妨害或者消除危险。")
    form = article(1136, "打印遗嘱应当有两个以上见证人在场见证。")
    timing = article(15, "民法典施行前，遗嘱人以打印方式立的遗嘱，其效力发生争议。", "时间效力规定")
    valid = {a.id: a for a in [article(272), article(286), article(942), remedy, form, timing]}
    a, b, d, *extra = valid
    ranks = [[a, *extra], [b], [d]]
    assert select_evidence(ranks, valid, ("邻居把公共走廊封了，挡住采光，怎么办？",)) == [a, b, remedy.id]
    held = select_evidence(ranks, valid, ("父亲在2019年立了打印遗嘱。", "还没处理，效力如何？"))
    assert len(held) == 3 and {form.id, timing.id} <= set(held)
    assert timing.id not in select_evidence(ranks, valid, ("2003年立打印遗嘱", "更正：实际是2022年才立的。"))
    assert select_evidence(ranks, valid, ("邻居没有影响通风采光。",)) == [a, b, d]


@pytest.mark.parametrize("mode", MODES)
def test_rankings_preserved_before_merging_and_fault_is_safe(monkeypatch, clock, mode):
    monkeypatch.setenv(ENV, "evidence")
    a, b, d, low = [article(n) for n in (90, 80, 70, 1)]
    search = Search([[a, low, b, d], [b, d, a]])
    qa = mode(Config(), search, Script(mode))
    if mode is FixedPipeline:
        monkeypatch.setattr(qa, "_expand_queries", lambda *args: ["租期届满", "房屋押金"])
    events = []
    res = qa.run("房东能扣我押金吗", on_event=events.append)
    assert res.status == "degraded" and res.gate in {"transport_failure", "llm_error"}
    assert [x.article_id for x in res.citations] == [a.id, b.id, d.id]
    assert all(res.answer.count(x.id) == 1 for x in (a, b, d))
    assert low.id not in res.answer and low.id in res.evidence_ids
    assert "证据不足" not in res.answer and "补充" not in res.answer and "private-text" not in res.answer
    assert [e["status"] for e in events if e.get("event") == "final"] == ["degraded"]
    assert search.calls == 2 and c.current() is None


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("empty", [True, False])
def test_raised_timeout_with_no_usable_evidence(monkeypatch, mode, empty):
    monkeypatch.setenv(ENV, "evidence")
    rows = [] if empty else [article(1, status="已废止"), article(2), article(3), article(4, " ")]
    search = Search([rows] * 4)
    if rows:
        search.articles[rows[1].id] = article(2, "被篡改的条文")
        search.articles.pop(rows[2].id)
    res = mode(Config(), search, Script(mode, TimeoutError("private-text"))).run("租房押金")
    assert res.status == "degraded" and not res.citations and "未取得" in res.answer
    assert "private-text" not in res.gate_reason + res.answer


@pytest.mark.parametrize("mode", MODES)
def test_breaker_is_not_a_transport_failure(monkeypatch, mode):
    monkeypatch.setenv(ENV, "evidence")
    qa = mode(Config(), Search([[]] * 4), Script(mode, ServiceDegraded()))
    with pytest.raises(ServiceDegraded):
        qa.run("租房押金")
    assert c.current() is None


@pytest.mark.parametrize("mode", MODES)
def test_expiry_during_first_query_keeps_completed_hits(monkeypatch, clock, mode):
    monkeypatch.setenv(ENV, "deadline")
    cfg = Config()
    cfg.loop.wall_time_s = 0.2
    driver = Script(mode)
    search = Search([[article(90), article(1)], []])
    original = search.search

    def delayed(*args, **kwargs):
        clock.now += 0.21
        return original(*args, **kwargs)

    search.search = delayed
    qa = mode(cfg, search, driver)
    if mode is FixedPipeline:
        monkeypatch.setattr(qa, "_expand_queries", lambda *args: ["租房", "押金"])
    res = qa.run("租房押金")
    assert res.status == "degraded" and res.gate == "wall_time"
    assert search.calls == 1 and driver.calls == ([100.2] if mode is Engine else [])
    assert [x.article_no for x in res.citations] == [1, 90]
    assert not clock.waits


@pytest.mark.parametrize("mode", MODES)
def test_generation_retries_share_deadline(monkeypatch, clock, mode):
    monkeypatch.setenv(ENV, "deadline")
    cfg = Config()
    cfg.loop.wall_time_s = 0.1
    driver = Script(mode)
    res = mode(cfg, Search([[]] * 4), driver).run("租房押金")
    assert driver.calls and set(driver.calls) == {100.1}
    assert sum(clock.waits) <= 0.1 and res.status == "degraded"


@contextmanager
def fake_http(timeout, sent, clock, *, network=False, delay=0):
    def post(*args, **kwargs):
        sent.append((timeout, clock.now))
        clock.now += delay
        if network:
            raise ConnectionError("socket closed")
        return SimpleNamespace(status_code=429, text="throttled", headers={"retry-after": "9"})

    yield SimpleNamespace(post=post)


@pytest.mark.parametrize("network", [True, False])
@pytest.mark.parametrize("endpoint", ["embeddings", "rerank"])
def test_nvidia_caps_send_and_both_retry_paths(monkeypatch, clock, network, endpoint):
    monkeypatch.setenv(ENV, "deadline")
    sent = []
    monkeypatch.setattr(net, "new_client", lambda timeout: fake_http(timeout, sent, clock, network=network))
    client = NvidiaClient(NvidiaConfig(api_key="fake", timeout_s=0.1))
    with c.context("测试", deadline_ts=100.25), pytest.raises(TimeoutError):
        client._post("https://invalid/" + endpoint, {}, timeout=9)
    assert sent == [(0.1, 100.0)] and clock.waits == [0.25]


def test_nvidia_expired_batch_threads_do_not_send(monkeypatch, clock):
    monkeypatch.setenv(ENV, "deadline")
    sent = []
    monkeypatch.setattr(net, "new_client", lambda timeout: fake_http(timeout, sent, clock))
    client = NvidiaClient(NvidiaConfig(api_key="fake", embed_batch=1, embed_concurrency=2))
    with c.context("测试", deadline_ts=99), pytest.raises(TimeoutError):
        client.embed(["一", "二"])
    assert not sent and not clock.waits


@pytest.mark.parametrize("kind", ["openai", "gemini", "fc"])
def test_generation_subsecond_ceiling(monkeypatch, clock, kind):
    monkeypatch.setenv(ENV, "deadline")
    sent = []
    monkeypatch.setattr(net, "new_client", lambda timeout: fake_http(timeout, sent, clock, delay=0.25))
    driver = (GeminiDriver if kind == "gemini" else OpenAIDriver)("https://invalid", "model", "fake")
    if kind == "fc":
        driver = FCDriver(driver)
    with c.context("租房押金", deadline_ts=100.25):
        result = driver.decide([{"role": "user", "content": "租房押金"}], Runtime("租房押金", EvidencePool(), 1, 100.25))
    assert sent == [(0.25, 100.0)] and result.transport_error and not clock.waits


@pytest.mark.parametrize("failure", [FCFallback, ConnectionError])
@pytest.mark.parametrize("delay", [0.125, 0.25])
def test_fc_fallback_never_restarts_clock(monkeypatch, clock, failure, delay):
    monkeypatch.setenv(ENV, "deadline")
    inner = Script(FixedPipeline)

    def fail(*args):
        clock.now += delay
        raise failure("unavailable")

    with c.context("问题", deadline_ts=100.25):
        result = FCDriver(inner, transport=fail).decide([], Runtime("问题", EvidencePool(), 1, 100.25))
    assert result.transport_error and inner.calls == ([] if delay == 0.25 else [100.25])


def test_concurrent_requests_use_separate_deadlines(monkeypatch, clock):
    monkeypatch.setenv(ENV, "deadline")
    barrier = Barrier(2)

    def one(ts):
        with c.context(str(ts), deadline_ts=ts):
            barrier.wait(timeout=2)
            return c.deadline(), c.user_turns("")

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert list(workers.map(one, [99, 110])) == [(99, ("99",)), (110, ("110",))]
    assert c.current() is None


def test_expired_query_does_not_set_client_cooldown(monkeypatch, clock):
    monkeypatch.setenv(ENV, "deadline")
    cfg = Config()
    cfg.corpus.index_dir = "tests/_tmp/qa-p0/alpha-in-memory"
    cfg.retrieval.rerank_candidates = 1
    retriever = Retriever(cfg, articles=[article(1, "租房押金")])
    calls = []

    def vector(*args, **kwargs):
        calls.append("vector")
        if len(calls) == 1:
            clock.now += 1
            raise TimeoutError
        return []

    def rerank(query, hits, want):
        calls.append("rerank")
        return hits

    retriever.vector = SimpleNamespace(search=vector)
    retriever.reranker = SimpleNamespace(rerank=rerank)
    with c.context("租房押金", deadline_ts=101):
        assert retriever._search("租房押金", top_k=1)
    assert calls == ["vector"] and not retriever._vector_down_until
    with c.context("租房押金", deadline_ts=102):
        assert retriever._search("租房押金", top_k=1)
    assert calls == ["vector", "vector", "rerank"]


@pytest.mark.parametrize("feature", ["facts", "plan"])
@pytest.mark.parametrize("failure", [TimeoutError, RuntimeError])
def test_non_delivery_features_keep_pipeline_failure_semantics(monkeypatch, feature, failure):
    monkeypatch.setenv(ENV, feature)
    qa = FixedPipeline(Config(), Search([[]] * 4), Script(FixedPipeline, failure("private-text")))
    res = qa.run("租房押金")
    assert res.status == "degraded" and res.gate == "llm_error"
    assert "模型服务暂时不可用" in res.answer and "private-text" not in res.answer + res.gate_reason


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("feature", ["evidence", "deadline"])
def test_http_timeout_without_raw_exception(monkeypatch, mode, feature):
    from httpx import ReadTimeout

    monkeypatch.setenv(ENV, feature)
    qa = mode(Config(), Search([[article(9)]] * 4), Script(mode, ReadTimeout("private-text")))
    res = qa.run("租房押金")
    assert res.status == "degraded" and [x.article_no for x in res.citations] == [9]
    assert "超时" in res.answer and "private-text" not in res.answer + res.gate_reason


@pytest.mark.parametrize("mode", MODES)
def test_disabled_and_invalid_values_keep_baseline(monkeypatch, clock, mode):
    outputs = []
    for value in [None, "off", "plan,unknown", "deadline,deadline", "all,facts"]:
        if value is None:
            monkeypatch.delenv(ENV, raising=False)
        else:
            monkeypatch.setenv(ENV, value)
        clock.now = 100.0
        driver = Script(mode)
        res = mode(Config(), Search([[article(4), article(2), article(1), article(3)]] * 4), driver).run("租房押金")
        outputs.append((res.status, res.gate, res.answer, res.citations, res.tokens, res.checks, driver.calls))
    assert all(result == outputs[0] for result in outputs)
    if mode is Engine:
        assert [x.article_no for x in outputs[0][3]] == [1, 2, 3]
    else:
        assert outputs[0][0] == "give_up" and outputs[0][-1] == [0, 0]


@pytest.mark.parametrize("kind", ["openai", "gemini", "fc", "nvidia"])
@pytest.mark.parametrize("feature,delay", [("deadline", 0.125), ("deadline", 0.25), ("off", 0.125)])
def test_timeout_after_client_startup(monkeypatch, clock, kind, feature, delay):
    monkeypatch.setenv(ENV, feature)
    sent = []

    @contextmanager
    def client(timeout):
        clock.now += delay

        def post(url, **kwargs):
            sent.append((timeout, kwargs.get("timeout")))
            return SimpleNamespace(status_code=200, json=lambda: {})

        yield SimpleNamespace(post=post)

    monkeypatch.setattr(net, "new_client", client)
    runtime = Runtime("问", EvidencePool(), 1, 100.25)
    driver = OpenAIDriver("https://invalid", "model", "fake", max_retries=1)
    with c.context("问", deadline_ts=runtime.deadline_ts):
        if kind == "openai":
            driver.decide([], runtime)
        else:
            if kind == "gemini":
                def send():
                    return GeminiDriver("https://invalid", "model", "fake")._http_send({}, deadline_ts=100.25)
            elif kind == "fc":
                def send():
                    return FCDriver(driver)._http_send([], deadline_ts=100.25)
            else:
                def send():
                    return NvidiaClient(NvidiaConfig(api_key="fake"))._post("https://invalid/embeddings", {})
            if delay == 0.25:
                with pytest.raises(TimeoutError):
                    send()
            else:
                send()
    if feature == "off":
        assert len(sent) == 1 and sent[0][1] is None
    else:
        assert sent == ([] if delay == 0.25 else [(0.25, 0.125)])


def test_only_process_prefixes_are_filtered(monkeypatch):
    monkeypatch.setenv(ENV, "facts")
    keep = ["［更正］房东说过不同意。", "［事实］是七个月前提出。", "［租约补充］无其他约定。"]
    drop = ["  ［验收反馈］补一条", "［检索结果］无异议。", "［交卷依据分配］", "［协议纠偏］请重试"]
    with c.context("当前", [{"role": "user", "content": t} for t in keep + drop]):
        assert c.user_turns("当前") == (*keep, "当前")
    assert all(c.is_process_message(t) for t in drop)
    assert not any(c.is_process_message(t) for t in keep)


@pytest.mark.parametrize("turns,protect", [
    (("父亲在2018年立了打印遗嘱，2021年去世。", "［更正］去世时间是2023年。"), True),
    (("2019年签署的打印遗嘱。", "更正：父亲是2022年死亡，遗嘱有效吗？"), True),
    (("2018年立了打印遗嘱，2023年过世。", "更正：立遗嘱时间实际是2022年。"), False),
    (("2022年立了打印遗嘱。", "更正：订立时间其实是2018年。", "更正：去世年份为2024年。"), True),
    (("父亲2022年立了打印遗嘱。", "更正：母亲2018年去世。"), False),
    (("父亲2018年立了打印遗嘱后于2023年去世。", "更正：去世的是2024年。"), True),
    (("父亲于2023年去世但2018年已经签署打印遗嘱。",), True),
    (("父亲于2023年去世，打印遗嘱是2018年立的。", "更正：他2022年立遗嘱后于2024年去世。"), False),
])
def test_will_date_and_death_date_are_distinct(turns, protect):
    from app.loop.degraded import select_evidence

    timing = article(15, "民法典施行前，遗嘱人以打印方式立的遗嘱。", "时间效力规定")
    valid = {a.id: a for a in [article(1), article(2), article(3), timing]}
    a, b, d, key = valid
    result = select_evidence([[a, key], [b], [d]], valid, turns)
    assert (key in result) is protect


@pytest.mark.parametrize("question,expected", [
    ("好意同乘、自甘风险、紧急救助的责任一样吗？", [1217, 1176, 184]),
    ("受助人、无偿搭乘、自甘风险和文体活动分别如何判断？", [184, 1217, 1176]),
    ("只问自甘风险和文体活动。", [1217, 184, 182]),
    ("只问排水设施维护。", [1217, 184, 182]),
])
def test_multiple_topics_follow_current_question_only(question, expected):
    from app.loop.degraded import select_evidence

    ride = article(1217, "非营运机动车发生交通事故造成无偿搭乘人损害，属于该机动车一方责任的，应当减轻其赔偿责任，但是机动车使用人有故意或者重大过失的除外。")
    sport = article(1176, "自愿参加具有一定风险的文体活动，因其他参加者的行为受到损害的，受害人不得请求其他参加者承担侵权责任；但是，其他参加者对损害的发生有故意或者重大过失的除外。")
    aid = article(184, "因自愿实施紧急救助行为造成受助人损害的，救助人不承担民事责任。")
    other = article(182)
    valid = {a.id: a for a in (ride, sport, aid, other)}
    ranks = [[ride.id], [aid.id, sport.id], [aid.id, other.id], [other.id, aid.id]]
    ids = select_evidence(ranks, valid, ("此前问过自甘风险、好意同乘、紧急救助。", question))
    assert [valid[k].article_no for k in ids] == expected


@pytest.mark.parametrize("bad", ["missing", "wrong_law", "wrong_text", "obsolete"])
def test_multiple_topics_require_authenticated_direct_basis(bad):
    from app.loop.degraded import select_evidence

    text = "出租人知道或者应当知道承租人转租，但是在六个月内未提出异议的，视为出租人同意转租。"
    sublet = article(718, "其他规则" if bad == "wrong_text" else text,
                     law="合同法" if bad == "wrong_law" else "民法典", status="废止" if bad == "obsolete" else "现行有效")
    loan = article(677, "借款人提前返还借款的，除当事人另有约定外，应当按照实际借款的期间计算利息。")
    heads = [article(n) for n in (1, 2, 3)]
    valid = {a.id: a for a in [*heads, loan, sublet]}
    if bad == "missing":
        valid.pop(sublet.id)
    ranks = [[heads[0].id, sublet.id], [heads[1].id, loan.id], [heads[2].id]]
    assert select_evidence(ranks, valid, ("转租和提前还款各看什么规定？",)) == [loan.id, heads[0].id, heads[1].id]
