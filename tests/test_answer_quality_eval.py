"""同题对照只能消费冻结输入，计数以传输边界为准。"""
import importlib
import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

from app.config import Config
from app.observe.context import private_evaluation


@pytest.fixture
def runner():
    name = 'scripts.run_answer_quality'
    assert importlib.util.find_spec(name), '缺少冻结题集的隔离执行入口'
    return importlib.import_module(name)


def test_plan_and_seal(runner, tmp_path):
    public = runner.questions()
    assert len(public) == 9
    assert sum(len(it.get('turns', [1])) for it in public) == 12
    assert [arm for _, arm, _ in runner.plan(public, 'A')].count('guard') == 3
    for group, expected in [('B', {'amount', 'facts'}), ('C', {'facts', 'all'}), ('final', {'off', 'all'})]:
        assert {arm for _, arm, _ in runner.plan(public, group)} == expected
    with pytest.raises(ValueError):
        runner.questions(Path(tmp_path) / 'none', locked=False)
    case = tmp_path / 'empty.jsonl'
    case.write_text('{}\n', encoding='utf-8')
    with pytest.raises(ValueError):
        runner.questions(case, locked=True)


def test_actual_http_attempts(runner, tmp_path):
    cfg = Config()
    url = cfg.llm.base_url + '/chat/completions'
    data = {'model': cfg.llm.model, 'messages': [{'role': 'user', 'content': '脱敏问题'}]}
    received = []

    def reply(request):
        received.append(request.url.path)
        if len(received) == 2:
            raise httpx.ReadTimeout('计时')
        return httpx.Response(429 if len(received) == 1 else 200)

    watch = runner.Requests(cfg, tmp_path)
    with private_evaluation(), watch.capture(), watch.allow('generation', data), httpx.Client(transport=httpx.MockTransport(reply)) as client:
        assert client.post(url, json=data).status_code == 429
        with pytest.raises(httpx.ReadTimeout):
            client.post(url, json=data)
        assert client.post(url, json=data).status_code == 200
    assert len(received) == len(watch.sent) == 3
    assert [r['status'] for r in watch.sent] == [429, 'ReadTimeout', 200]
    assert '脱敏问题' not in str(watch.sent)


@pytest.mark.parametrize('bad', ['https://other.invalid/v1/chat/completions', 'https://integrate.api.nvidia.com/v1/chat/completions'])
def test_swallowed_breach_disables_transport_and_following_item(runner, tmp_path, bad):
    received, started = [], []
    watch = runner.Requests(Config(), tmp_path)
    transport = httpx.MockTransport(lambda req: received.append(req) or httpx.Response(200))
    with private_evaluation(), watch.capture(), httpx.Client(transport=transport) as client:
        with pytest.raises(RuntimeError):
            for i in range(2):
                watch.check()
                started.append(i)
                for url in (bad, Config().llm.base_url + '/chat/completions'):
                    try:
                        client.post(url, json={'messages': [], 'gold_articles': ['不可发送']})
                    except RuntimeError:
                        pass
                watch.check()
    assert started == [0] and not received and not watch.sent
    assert watch.blocked


def test_untrusted_output_path(runner, tmp_path):
    with pytest.raises(ValueError):
        runner.inside(tmp_path, tmp_path / '..' / 'user.db')
    assert runner.inside(tmp_path, tmp_path / 'trace') == tmp_path / 'trace'


def test_offline_collection_with_original_judge(runner, monkeypatch, tmp_path, index_ready):
    import json
    from app import eval as evaluator
    from app.config import load_config
    from app.loop.driver import FakeDriver
    from app.loop.engine import Engine
    from app.observe.context import is_private_evaluation

    cfg = load_config()
    base = FakeDriver(mode='normal')
    base.model = runner.MODEL

    def build(config, mode):
        assert mode == 'normal' and is_private_evaluation()
        return Engine(config, driver=base)

    monkeypatch.setenv('CIVIL_QA_PROMPT', 'v5')
    monkeypatch.setenv('CIVIL_QA_ANSWER_QUALITY', 'off')
    monkeypatch.setenv('CIVIL_QA_TRACE_DIR', str(tmp_path))
    monkeypatch.setattr(evaluator, '_build_engine', build)
    item = runner.questions()[4]
    runner.execute(cfg, tmp_path, [(item, 'off', 1), (item, 'all', 1)])
    rows = [json.loads(line) for line in (tmp_path / 'pairs.jsonl').read_text(encoding='utf-8').splitlines()]
    assert [r['arm'] for r in rows] == ['off', 'all']
    assert all(len(r['turns']) == 2 and r['row']['answer'] == r['turns'][-1]['answer'] for r in rows)
    assert not is_private_evaluation()
    assert all(json.loads(line)['summary']['must_not_kind'] == 'text' for line in
               (tmp_path / 'summary.jsonl').read_text(encoding='utf-8').splitlines())


@pytest.mark.parametrize('key', ['input', 'passages'])
def test_retrieval_boundary(runner, tmp_path, key):
    cfg = Config()
    if key == 'input':
        url = cfg.nvidia.embed_base_url + '/embeddings'
        payload = {'model': cfg.nvidia.embed_model, 'input': ['定金']}
    else:
        url = cfg.nvidia.rerank_url
        payload = {'model': cfg.nvidia.rerank_model, 'passages': [{'text': '定金'}], 'query': {'text': '民法典'}}
    watch = runner.Requests(cfg, tmp_path)
    kind = 'embedding' if key == 'input' else 'rerank'
    with private_evaluation(), watch.capture(), watch.allow(kind, payload), httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200))) as client:
        assert client.post(url, json=payload).status_code == 200
    assert len(watch.sent) == 1


def test_nested_labels_not_transmitted(runner, tmp_path):
    cfg = Config()
    watch = runner.Requests(cfg, tmp_path)
    payload = {'model': cfg.llm.model, 'messages': [{'role': 'user', 'content': '提问', 'key_points': ['禁止']}]}
    with private_evaluation(), watch.capture(), httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200))) as client:
        with pytest.raises(RuntimeError):
            client.post(cfg.llm.base_url + '/chat/completions', json=payload)
    assert watch.blocked and not watch.sent


def test_preflight_configuration_and_paths(runner, tmp_path, frozen):
    cfg = frozen
    assert hasattr(runner, 'preflight')
    runner.preflight(cfg, tmp_path)
    assert Path(cfg.auth.db_path).parent == tmp_path
    assert Path(cfg.observability.db_path).parent == tmp_path
    cfg.security.mask_pii = False
    with pytest.raises(RuntimeError):
        runner.preflight(cfg, tmp_path)
    cfg.security.mask_pii = True
    cfg.nvidia.embed_base_url = 'https://other.invalid'
    with pytest.raises(RuntimeError):
        runner.preflight(cfg, tmp_path)


def test_collection_restores_scope_after_failure(runner, monkeypatch, tmp_path):
    from app import eval as evaluator
    from app.observe.context import is_private_evaluation
    import os

    def breach(*args):
        assert is_private_evaluation()
        raise RuntimeError('故障')

    monkeypatch.setattr(evaluator, '_build_engine', breach)
    monkeypatch.setenv('CIVIL_QA_ANSWER_QUALITY', 'off')
    monkeypatch.setenv('CIVIL_QA_TRACE_DIR', str(tmp_path))
    with pytest.raises(RuntimeError):
        runner.execute(Config(), tmp_path, [(runner.questions()[0], 'all', 1)])
    assert not is_private_evaluation()
    assert os.environ['CIVIL_QA_ANSWER_QUALITY'] == 'off'
    assert os.environ['CIVIL_QA_TRACE_DIR'] == str(tmp_path)


def records(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]


@pytest.fixture
def frozen():
    from app import config
    cfg = Config()
    config._apply(cfg, config.yaml.safe_load(config.DEFAULT_CONFIG.read_text(encoding='utf-8')))
    cfg.observability.enabled = False
    cfg.nvidia.api_key = cfg.llm.api_key = 'offline-test-only'
    return cfg


@pytest.mark.parametrize(('section', 'name', 'value'), [
    ('llm', 'disable_thinking', False), ('llm', 'timeout_s', 1), ('llm', 'top_p', 0.1),
    ('nvidia', 'embed_model', 'other'), ('nvidia', 'rerank_model', 'other'),
    ('retrieval', 'rerank_candidates', 3), ('guard', 'rpm', 101), ('loop', 'verify_max_retries', 8),
])
def test_refuse_drift_before_first_lock(runner, frozen, tmp_path, section, name, value):
    setattr(getattr(frozen, section), name, value)
    with pytest.raises(RuntimeError):
        runner.preflight(frozen, tmp_path)


def test_interruption_retains_denominator(runner, tmp_path, monkeypatch):
    from app import eval as evaluator
    started = []

    def stop(*args):
        started.append(True)
        raise RuntimeError('sensitive detail')

    monkeypatch.setattr(evaluator, '_build_engine', stop)
    jobs = list(runner.plan(runner.questions(), 'A'))
    with pytest.raises(RuntimeError):
        runner.execute(Config(), tmp_path, jobs)
    assert len(started) == 1 and (tmp_path / 'pairs.jsonl').exists()
    pairs = records(tmp_path / 'pairs.jsonl')
    assert [p['state'] for p in pairs] == ['failed'] + ['not_run'] * 8
    assert not any(p['verified'] for p in pairs) and 'sensitive detail' not in str(pairs)
    summary = records(tmp_path / 'summary.jsonl')
    assert len(summary) == 3 and all(s['summary']['n'] == 3 for s in summary)
    assert sum(len(s['not_run']) for s in summary) == 8


def test_final_has_no_duplicate_development_dispatch(runner, tmp_path):
    items = runner.questions()
    earlier = [(it['id'], arm, rep) for phase in 'ABC' for it, arm, rep in runner.plan(items, phase)]
    final = [(it['id'], arm, rep) for it, arm, rep in runner.plan(items, 'final')]
    assert len(set(earlier + final)) == len(earlier + final) == 33
    assert len(final) == 12
    dirs = []
    for phase in 'ABC':
        dest = tmp_path / phase
        dest.mkdir()
        dirs.append(dest)
        jobs = [job for job in earlier if job[0].startswith(phase)]
        runner.append(dest / 'manifest.jsonl', {'lock': 'same', 'phase': phase, 'scheduled': jobs})
        for key, arm, rep in jobs:
            runner.append(dest / 'pairs.jsonl', {'row': {'id': key, 'status': 'passed'}, 'arm': arm, 'rep': rep,
                                                 'state': 'completed', 'verified': True})
    previous = runner.reuse(items, dirs, 'same')
    assert len(previous) == 6 and set(previous).isdisjoint(final)
    with pytest.raises(ValueError):
        runner.reuse(items, dirs, 'different')
    runner.append(dirs[0] / 'pairs.jsonl', records(dirs[0] / 'pairs.jsonl')[0])
    with pytest.raises(ValueError):
        runner.reuse(items, dirs, 'same')


@pytest.mark.parametrize('kind', ['generation', 'embedding', 'rerank'])
def test_unbound_text_cannot_leave(runner, tmp_path, frozen, kind):
    received = []
    watch = runner.Requests(frozen, tmp_path)
    url, (_, model, field) = next((u, info) for u, info in watch.routes.items() if info[0] == kind)
    bad = {'messages': [{'role': 'user', 'content': '参考答案不该传出'}], 'input': ['其他题文'],
           'passages': [{'text': '用户记录'}]}
    with private_evaluation(), watch.capture(), httpx.Client(transport=httpx.MockTransport(
            lambda req: received.append(req) or httpx.Response(200))) as client:
        with pytest.raises(RuntimeError):
            client.post(url, json={'model': model, field: bad[field]})
    assert watch.blocked and not received and not watch.sent


@pytest.mark.parametrize('failure', ['', 'embedding', 'rerank', 'init', 'driver', 'changed_body', 'pii'])
def test_private_nvidia_replay(runner, frozen, monkeypatch, tmp_path, index_ready, failure):
    from app import config, net
    from app.loop.driver import OpenAIDriver
    from app.observe.context import is_private_evaluation
    from app.retrieval.hybrid import Retriever
    import shutil
    import stat
    import sys

    for src in (frozen.index_path, frozen.bm25_path, frozen.vectors_path.with_suffix('.npz')):
        dest = tmp_path / frozen.corpus.index_dir / src.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        dest.chmod(stat.S_IREAD)
    received = []
    monkeypatch.setattr(config, 'ROOT', tmp_path)
    monkeypatch.setattr(config, '_load_dotenv', lambda: None)
    monkeypatch.setattr(config, 'load_config', lambda: frozen)
    monkeypatch.setattr(runner, 'ROOT', tmp_path)
    monkeypatch.setattr('time.sleep', lambda _: None)
    with monkeypatch.context() as init:
        init.delitem(sys.modules, 'app.eval', raising=False)
        cfg = runner.configure(tmp_path)
    if failure == 'init':
        monkeypatch.setattr(Retriever, '_init_vector', lambda *args: None)
    if failure == 'driver':
        monkeypatch.setattr('app.loop.driver.build_driver', lambda cfg: OpenAIDriver(cfg.llm.base_url, cfg.llm.model, cfg.llm.api_key))

    def respond(request):
        payload = json.loads(request.content)
        received.append((request.url.path, is_private_evaluation(), payload))
        if 'input' in payload:
            if failure == 'embedding':
                return httpx.Response(400)
            return httpx.Response(200, json={'data': [{'index': 0, 'embedding': [1.0] * 2048}]})
        if 'passages' in payload:
            if failure == 'rerank':
                return httpx.Response(400)
            return httpx.Response(200, json={'rankings': [{'index': i, 'logit': -i} for i in range(len(payload['passages']))]})
        if len(received) == 1:
            decision = {'tool': 'submit_plan', 'args': {'queries': ['定金返还']}}
        else:
            decision = {'tool': 'submit_answer', 'args': {'answer': '定金的数额受上限限制。《民法典》第586条。'}}
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(decision, ensure_ascii=False)}}]})

    class OfflineClient(httpx.Client):
        def post(self, url, **kwargs):
            if failure in ('changed_body', 'pii'):
                kwargs['json']['messages'][-1]['content'] += '标注' if failure == 'changed_body' else '13800138000'
            with ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(super().post, url, **kwargs).result()

    monkeypatch.setattr(net, 'new_client', lambda timeout: OfflineClient(transport=httpx.MockTransport(respond)))
    item = runner.questions()[0]
    jobs = [(item, 'off', 1)]
    if failure in ('init', 'driver', 'changed_body', 'pii'):
        with pytest.raises(RuntimeError):
            runner.execute(cfg, tmp_path, jobs)
        assert not received and records(tmp_path / 'pairs.jsonl')[0]['state'] == 'failed'
        return
    runner.execute(cfg, tmp_path, jobs)
    pair, = records(tmp_path / 'pairs.jsonl')
    assert len(received) == len(pair['requests']) == 4
    assert all(private for _, private, _ in received) and not is_private_evaluation()
    assert [r['kind'] for r in pair['requests']] == ['generation', 'embedding', 'rerank', 'generation']
    assert received[0][2]['chat_template_kwargs'] == {'enable_thinking': False}
    assert 'gold_articles' not in str(received) and 'offline-test-only' not in str(pair)
    assert pair['verified'] == (not failure) and pair['turns'][0]['retrieval'][-1]['degraded'] == bool(failure)
    assert pair['turns'][0]['retrieval'][0]['index_meta']['model'] == frozen.nvidia.embed_model


def test_registered_driver_length_retry(runner, frozen, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app import net
    from app.loop.driver import Runtime, build_driver
    from app.loop.protocol import build_system_prompt

    received = []

    def fake(request):
        received.append(json.loads(request.content)['max_tokens'])
        return httpx.Response(200, json={'choices': [{'message': {'content': ''}, 'finish_reason': 'length'}]})

    monkeypatch.setattr(net, 'new_client', lambda timeout: httpx.Client(transport=httpx.MockTransport(fake)))
    monkeypatch.setattr('time.sleep', lambda _: None)
    watch = runner.Requests(frozen, tmp_path)
    engine = SimpleNamespace(driver=build_driver(frozen), retriever=SimpleNamespace(search=None, reranker=None))
    prompt = build_system_prompt()
    messages = [{'role': 'system', 'content': prompt}, {'role': 'user', 'content': '用户问题：定金'}]
    with private_evaluation(), watch.capture(), watch.bind(engine, '定金', [], prompt):
        engine.driver.decide(messages, Runtime(question='定金', evidence=None, turn=1))
    assert received == [4096, 8192, 16384] and len(watch.sent) == 3


def test_first_lock_rejects_non_config_switches(runner, frozen, monkeypatch, tmp_path):
    monkeypatch.setenv('CIVIL_QA_NUMBER_QUESTION_EXEMPT', '1')
    with pytest.raises(RuntimeError):
        runner.preflight(frozen, tmp_path)
