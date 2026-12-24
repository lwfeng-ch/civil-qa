"""仅供验证方在专用进程串行运行。无 --run 时只列公开配对。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import stat
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar, copy_context
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from threading import Lock
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / 'docs/preregister/qa-answer-cases.jsonl'
PUBLIC_HASH = '8c3a18a6b839e855caf8630122a07ae3a0dd1882cebdc7c946c376cf61d5bb02'
SEALED_HASH = '6dd5ab688ad139ad3ea4349d5ed98a00939153057fd6e0a5a1feeaa39d8ef937'
JUDGE_HASH = '6da5354f747ce9dd0be6f1d2df27741c423a16dab9f0fcc9cbbb4128a5c73d28'
CONFIG_HASH = '814b12bad6d57b292e3fc935bc11c3e682d5fd5f67cbeb6b1f0ac722fb70a46e'
MODEL = 'nvidia/nemotron-3-ultra-550b-a55b'
SEED = 20261223
KIND = 'text'
PHASES = {'A': ('off', 'guard', 'amount'), 'B': ('amount', 'facts'),
          'C': ('facts', 'all'), 'final': ('off', 'all'), 'holdout': ('off', 'all')}


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def inside(root, path):
    resolved = path.resolve()
    if root.resolve() not in resolved.parents:
        raise ValueError('路径不在隔离目录内')
    return resolved


def questions(sealed=None, *, locked=False):
    if sealed is not None and not locked:
        raise ValueError('锁版前不可启封')
    path = PUBLIC if sealed is None else inside(ROOT / 'tests/_tmp', Path(sealed))
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != (PUBLIC_HASH if sealed is None else SEALED_HASH):
        raise ValueError('题集指纹不符')
    items = [json.loads(line) for line in data.splitlines() if line.strip()]
    if sealed is not None:
        from app.judge import must_not_kind
        refused = sum(it.get('expect') != 'pass' if 'expect' in it else not it.get('answerable', True) for it in items)
        if (len(items), sum(len(it.get('turns') or [1]) for it in items), refused,
                sum(len(it.get('must_not') or []) for it in items), must_not_kind(questions() + items)) != (11, 12, 2, 30, KIND):
            raise ValueError('封存分母或判分口径不符')
    return items


def plan(items, phase):
    selected = [it for it in items if phase in ('final', 'holdout') or it['id'].startswith(phase)]
    random.Random(SEED).shuffle(selected)
    for rep in range(2 if phase == 'holdout' else 1):
        for i, it in enumerate(selected):
            arms = PHASES[phase]
            for arm in (arms[::-1] if (i + rep) % 2 else arms):
                if phase != 'final' or arm not in PHASES[it['id'][0]]:
                    yield it, arm, rep + 1


def append(path, record):
    with path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(record, ensure_ascii=False) + '\n')


def reuse(items, directories, lock):
    """仅复用同锁、完整、唯一的开发记录。失败或缺失不触发选择性补跑。"""
    previous = {}
    for phase, directory in zip('ABC', directories, strict=True):
        manifest, = [json.loads(line) for line in inside(directory, directory / 'manifest.jsonl').read_bytes().splitlines()]
        expected = [[it['id'], arm, rep] for it, arm, rep in plan(items, phase)]
        if (manifest['lock'], manifest['phase'], manifest['scheduled']) != (lock, phase, expected):
            raise ValueError('开发批次、锁版或计划不符')
        rows = [json.loads(line) for line in inside(directory, directory / 'pairs.jsonl').read_bytes().splitlines()]
        if [[p['row']['id'], p['arm'], p['rep']] for p in rows] != expected:
            raise ValueError('开发记录不完整或重复')
        for p in rows:
            if p['state'] != 'completed' or p['row']['status'] == 'error':
                raise ValueError('开发阶段已中断，不可补跑')
            if p['arm'] in PHASES['final']:
                previous[p['row']['id'], p['arm'], p['rep']] = dict(p, reused_from=directory.name)
    if set(previous) != {(it['id'], arm, 1) for it in items for arm in PHASES['final']} - {
            (it['id'], arm, rep) for it, arm, rep in plan(items, 'final')}:
        raise ValueError('复用分母错误')
    return previous


class Requests:
    """在引擎调用边界绑定一次允许的正文，逐次核对实际 HTTP 载荷。"""

    def __init__(self, cfg, directory):
        from app.config import NvidiaConfig
        defaults = NvidiaConfig()
        self.routes = {
            'https://integrate.api.nvidia.com/v1/chat/completions': ('generation', cfg.llm.model, 'messages'),
            defaults.embed_base_url.rstrip('/') + '/embeddings': ('embedding', cfg.nvidia.embed_model, 'input'),
            defaults.rerank_url: ('rerank', cfg.nvidia.rerank_model, 'passages'),
        }
        self.cfg = cfg
        self.directory = directory
        self.sent = []
        self.blocked = False
        self.turn = 0
        self.expected = ContextVar('expected_request', default=None)
        self.lock = Lock()
        self.retrieval = []
        self.transport_error = False

    def check(self):
        if self.blocked:
            raise RuntimeError('已拦截不合规请求，整批终止')

    def reject(self):
        self.blocked = True
        append(self.directory / 'requests.jsonl', {'turn': self.turn, 'blocked': True})
        raise RuntimeError('出站校验失败，已停批') from None

    @contextmanager
    def allow(self, kind, payload):
        self.check()
        token = self.expected.set((kind, deepcopy(payload)))
        try:
            yield
        finally:
            self.expected.reset(token)

    def _validate(self, request):
        from app.observe.context import is_private_evaluation
        from app.security.pii import mask
        kind, model, field = self.routes[str(request.url)]
        payload = json.loads(request.content)
        if (not is_private_evaluation() or request.method != 'POST' or payload.get('model') != model
                or not payload.get(field) or self.expected.get() != (kind, payload)):
            raise ValueError('外发范围不符')
        text = json.dumps(payload, ensure_ascii=False)
        if (mask(text)[1] or any(key and key in text for key in (self.cfg.llm.api_key, self.cfg.nvidia.api_key))
                or re.search(r'gold_articles|key_points|must_not|standard_answer|trace_meta|api_key|authorization|case_ref|eval_id|session_id|"(?:gold|secret)"', text, re.I)):
            raise ValueError('正文未脱敏或混入标注')
        return kind

    @contextmanager
    def capture(self):
        original = httpx.Client.send
        submit = ThreadPoolExecutor.submit

        def propagate(pool, fn, /, *args, **kwargs):
            return submit(pool, copy_context().run, fn, *args, **kwargs)

        def send(client, request, **kwargs):
            with self.lock:
                self.check()
                try:
                    kind = self._validate(request)
                except Exception:
                    self.reject()
                event = {'turn': self.turn, 'kind': kind, 'attempt': len(self.sent) + 1}
                self.sent.append(event)
            start = time.monotonic()
            try:
                kwargs['follow_redirects'] = False
                result = original(client, request, **kwargs)
                event['status'] = result.status_code
                if kind == 'generation' and result.is_success and result.content:
                    # 与驱动同步，仅在上游因长度截断且无正文时允许下一档预算。
                    try:
                        choice = result.json()['choices'][0]
                        if choice.get('finish_reason') == 'length' and not (choice.get('message') or {}).get('content'):
                            body = self.expected.get()[1]
                            body['max_tokens'] = min(body['max_tokens'] * 2, self.cfg.llm.max_tokens_cap)
                    except (ValueError, IndexError, KeyError, TypeError, AttributeError):
                        self.transport_error = True
                return result
            except Exception as exc:
                event['status'] = type(exc).__name__
                raise
            finally:
                event['elapsed'] = round(time.monotonic() - start, 3)
                with self.lock:
                    try:
                        append(self.directory / 'requests.jsonl', event)
                    except OSError:
                        self.blocked = True
                        raise

        with patch.object(ThreadPoolExecutor, 'submit', propagate), patch.object(httpx.Client, 'send', send):
            yield

    @contextmanager
    def bind(self, engine, question, history, prompt):
        from app.loop.driver import json_mode
        from app.loop.engine import _ARTICLE_MENTION
        from app.security.pii import mask
        llm, nv = self.cfg.llm, self.cfg.nvidia
        decide, search = engine.driver.decide, engine.retriever.search
        queries, answers = set(), {'(空)'}
        initial = [{'role': 'system', 'content': prompt}, *history, {'role': 'user', 'content': '用户问题：' + question}]
        self.retrieval = []

        def generation(messages, runtime):
            if runtime.question != question or messages[:len(initial)] != initial:
                self.reject()
            for message in messages[len(initial):]:
                content = message.get('content', '')
                if set(message) != {'role', 'content'} or not (
                        message['role'] == 'assistant' and content in answers
                        or message['role'] == 'user' and content.startswith('［')):
                    self.reject()
            body = {'model': llm.model, 'messages': messages, 'temperature': llm.temperature, 'top_p': llm.top_p,
                    'max_tokens': llm.max_tokens, 'chat_template_kwargs': {'enable_thinking': False}}
            if json_mode():
                body['response_format'] = {'type': 'json_object'}
            with self.allow('generation', body):
                decision = decide(messages, runtime)
            self.check()
            self.transport_error |= bool(decision.transport_error)
            answers.add(decision.raw)
            for q in [*decision.queries, decision.query]:
                if isinstance(q, str) and q.strip():
                    queries.add(_ARTICLE_MENTION.sub('', q).strip() or q)
            return decision

        def retrieve(query, *args, **kwargs):
            if query not in queries or mask(query)[1]:
                self.reject()
            payload = {'model': nv.embed_model, 'input': [query], 'encoding_format': 'float',
                       'input_type': nv.input_type_query, 'truncate': nv.embed_truncate, 'modality': [nv.embed_modality]}
            with self.allow('embedding', payload):
                hits = search(query, *args, **kwargs)
            self.retrieval.append(engine.retriever.health)
            self.check()
            return hits

        def rank(query, hits, want):
            if query not in queries or any(engine.retriever.get(h.article.id) != h.article for h in hits):
                self.reject()
            payload = {'model': nv.rerank_model, 'query': {'text': query},
                       'passages': [{'text': h.article.text} for h in hits]}
            with self.allow('rerank', payload):
                return rerank(query, hits, want)

        with ExitStack() as stack:
            stack.enter_context(patch.object(engine.driver, 'decide', generation))
            stack.enter_context(patch.object(engine.retriever, 'search', retrieve))
            if engine.retriever.reranker is not None:
                rerank = engine.retriever.reranker.rerank
                stack.enter_context(patch.object(engine.retriever.reranker, 'rerank', rank))
            yield


def snapshot():
    temporary = inside(ROOT, ROOT / 'tests/_tmp')
    temporary.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix='qa-quality-', dir=temporary))
    print(f'隔离目录 {dest}', flush=True)
    fingerprint = hashlib.sha256()
    targets = [ROOT / 'config.yaml', Path(__file__).resolve(), *sorted((ROOT / 'app').rglob('*.py'))]
    targets.extend(sorted(p for p in (ROOT / 'data/index').iterdir() if p.is_file()))
    for path in targets:
        if path.is_symlink():
            raise ValueError('不复制链接')
        rel = path.relative_to(ROOT)
        copy = inside(dest, dest / rel)
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, copy)
        if rel.parts[0] == 'data':
            copy.chmod(stat.S_IREAD)
        fingerprint.update(rel.as_posix().encode() + digest(copy).encode())
    if digest(dest / 'app/judge.py') != JUDGE_HASH or digest(dest / 'config.yaml') != CONFIG_HASH:
        raise ValueError('判分或配置指纹漂移')
    return dest, fingerprint.hexdigest()


def configure(dest):
    from app import config
    if config.ROOT.resolve() != dest or 'app.eval' in sys.modules:
        raise RuntimeError('请从独立进程运行快照')
    with patch.object(config, 'ROOT', ROOT):
        config._load_dotenv()
    os.environ.update(CIVIL_QA_PROMPT='v5', CIVIL_QA_OBS='0', CIVIL_QA_TRACE_DIR=str(dest / 'traces'),
                      CIVIL_QA_SESSIONS_DB=str(inside(dest, dest / 'sessions.db')),
                      CIVIL_QA_AUTH_DB=str(dest / 'auth.db'), CIVIL_QA_OBS_DB=str(dest / 'observability.db'))
    cfg = config.load_config()
    preflight(cfg, dest)
    for path in (cfg.index_path, cfg.bm25_path, cfg.vectors_path.with_suffix('.npz')):
        if not inside(dest, path).is_file() or path.stat().st_mode & stat.S_IWRITE:
            raise ValueError('缺少只读索引副本')
    return cfg


def parameters(cfg):
    settings = {name: asdict(getattr(cfg, name)) for name in
                ('llm', 'nvidia', 'verify', 'loop', 'retrieval', 'security', 'safety', 'guard')}
    for section in settings.values():
        section.pop('api_key', None)
    return settings


def preflight(cfg, dest):
    from app import config
    # 直接从已验指纹的 YAML 还原基准，避免环境变量同时改掉两边。
    frozen = config.Config()
    config._apply(frozen, config.yaml.safe_load(config.DEFAULT_CONFIG.read_text(encoding='utf-8')))
    # 不经过 Config 的实验开关也不能进入首批基准。
    known = {'PROMPT', 'ANSWER_QUALITY', 'TRACE_DIR', 'AUTH_DB', 'SESSIONS_DB', 'OBS_DB', 'OBS', 'ADMIN_PASSWORD', 'ADMIN_USER',
             'BASE_URL', 'API_KEY', 'API_STYLE', 'PROVIDER', 'MODEL', 'TIMEOUT', 'MAX_TOKENS', 'TOP_P', 'CONTEXT_WINDOW',
             'REASONING', 'DISABLE_THINKING', 'VECTOR', 'RERANK', 'RERANK_CANDIDATES', 'EMBED_MODEL', 'RERANK_MODEL',
             'MASK_PII', 'SAFETY', 'GUARD', 'OFFLINE', 'REFERER', 'APP_NAME'}
    unknown = {key[9:] for key in os.environ if key.startswith('CIVIL_QA_')} - known
    if (unknown or sys.version_info[:2] != (3, 11) or not cfg.llm.api_key or not cfg.nvidia.api_key
            or parameters(cfg) != parameters(frozen) or cfg.llm.model != MODEL or not cfg.llm.disable_thinking
            or not cfg.verify.number_anchor or not cfg.security.mask_pii or not cfg.safety.enabled or cfg.observability.enabled):
        raise RuntimeError('预注册模型、检索、安全或运行参数不符')
    cfg.auth.db_path = str(inside(dest, dest / 'auth.db'))
    cfg.observability.db_path = str(inside(dest, dest / 'observability.db'))


def check_engine(engine, cfg, health):
    from app.loop.driver import OpenAIDriver
    driver = engine.driver
    attrs = ('model', 'base_url', 'temperature', 'top_p', 'timeout_s', 'disable_thinking', 'reasoning',
             'max_tokens', 'max_tokens_cap', 'max_retries', 'api_key', 'referer', 'app_name')
    if (not isinstance(driver, OpenAIDriver) or driver.provider != 'nvidia'
            or any(getattr(driver, k) != getattr(cfg.llm, k) for k in attrs)):
        raise RuntimeError('生成驱动漂移')
    meta = health['index_meta']
    if (not health['vector_active'] or not health['rerank_active'] or health['degraded']
            or meta.get('model') != cfg.nvidia.embed_model or meta.get('backend') != cfg.retrieval.vector_backend):
        raise RuntimeError('检索层未就绪或向量模型漂移')


def collect(cfg, item, arm, watch, pair):
    from app.answer_quality import stage
    from app.eval import _build_engine, evaluate_item
    from app.loop.protocol import build_system_prompt, current_version
    from app.security.pii import mask
    from app.verify.verdict import strip_ref_tags

    prompt = build_system_prompt()
    pair['prompt_sha256'] = hashlib.sha256(prompt.encode()).hexdigest()
    engine = _build_engine(cfg, 'normal')
    if (stage() != arm or current_version() != 'v5' or build_system_prompt() != prompt
            or getattr(engine.driver, 'model', None) != MODEL or not cfg.verify.number_anchor):
        raise RuntimeError('驱动或渲染漂移')
    pair['initial_retrieval'] = engine.retriever.health
    if cfg.llm.provider == 'openai':
        check_engine(engine, cfg, pair['initial_retrieval'])
    run = engine.run
    questions = [str(t).strip() for t in (item.get('turns') or [item['question']])]
    history = []

    def record_turn(question, **kwargs):
        watch.check()
        if (question != questions[watch.turn] or mask(question)[1] or kwargs.get('history', []) != history
                or kwargs['trace_dir'] != watch.directory):
            watch.reject()
        watch.turn += 1
        projected = [{'role': m['role'], 'content': m['content'].strip()[:cfg.loop.history_max_chars]}
                     for m in history[-2 * cfg.loop.history_pairs:] if m['content'].strip()]
        with watch.bind(engine, question, projected, prompt):
            result = run(question, **kwargs)
        watch.check()
        history.extend([{'role': 'user', 'content': question}, {'role': 'assistant', 'content': strip_ref_tags(result.answer or '')}])
        turn = {'answer': result.answer, 'status': result.status, 'checks': result.checks,
                'citations': [c.article_id for c in result.citations], 'retrieval': watch.retrieval,
                'rounds': result.rounds, 'tokens': result.tokens, 'elapsed': result.elapsed_s}
        pair['turns'].append(turn)
        append(watch.directory / 'turns.jsonl', turn)
        return result

    with patch.object(engine, 'run', record_turn):
        row, _ = evaluate_item(item, engine, KIND, watch.directory, stop_on_error=True)
    watch.check()
    drift = any(h['degraded'] or not h['vector_active'] or not h['rerank_active']
                for t in pair['turns'] for h in t['retrieval'])
    pair.update(row=row, state='completed', verified=not (drift or watch.transport_error or row['status'] == 'error'),
                retrieval_drift=drift, transport_error=watch.transport_error)


@patch.dict(os.environ, {})
def execute(cfg, dest, assignments, previous=None):
    from app.eval import add_costs
    from app.judge import summarize_rows
    from app.observe.context import private_evaluation

    pairs = dict(previous or {})
    for p in pairs.values():
        append(dest / 'pairs.jsonl', p)
    failed = None
    for index, (item, arm, rep) in enumerate(assignments, 1):
        key = item['id'], arm, rep
        if key in pairs:
            raise ValueError('重复配对')
        directory = inside(dest, dest / f'{index:03}-{arm}-{rep}')
        watch = Requests(cfg, directory)
        row = {'id': item['id'], 'category': item.get('category'), 'answerable': item.get('answerable', True),
               'status': 'error', 'blocked': False, 'rounds': 0, 'tokens': 0, 'elapsed': 0, 'checks': []}
        pair = {'arm': arm, 'rep': rep, 'row': row, 'turns': [], 'requests': watch.sent,
                'directory': directory.name, 'state': 'not_run', 'verified': False}
        if failed is None:
            try:
                directory.mkdir()
                os.environ.update(CIVIL_QA_ANSWER_QUALITY=arm, CIVIL_QA_TRACE_DIR=str(directory))
                with private_evaluation(), watch.capture():
                    collect(cfg, item, arm, watch, pair)
            except (Exception, KeyboardInterrupt) as exc:
                failed = exc
                pair.update(state='failed', reason='outbound_blocked' if watch.blocked else type(exc).__name__)
                row['blocked'] = watch.blocked
                for metric in ('rounds', 'tokens', 'elapsed'):
                    row[metric] = sum(t[metric] for t in pair['turns'])
        pairs[key] = pair
        append(dest / 'pairs.jsonl', pair)
        print(index, *key, pair['state'], pair['row']['status'], len(watch.sent), flush=True)
    invalid = {(qid, rep) for (qid, arm, rep), p in pairs.items() if not p['verified']}
    for arm, rep in sorted({key[1:] for key in pairs}):
        group = [p for key, p in pairs.items() if key[1:] == (arm, rep)]
        rows = [p['row'] for p in group]
        summary = summarize_rows(rows)
        add_costs(summary, rows, 'normal', KIND)
        append(dest / 'summary.jsonl', {'arm': arm, 'rep': rep, 'summary': summary,
                                       'not_run': [p['row']['id'] for p in group if p['state'] == 'not_run'],
                                       'failed': [p['row']['id'] for p in group if p['state'] == 'failed'],
                                       'unverified': [r['id'] for r in rows if (r['id'], rep) in invalid]})
    if failed is not None:
        raise failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--phase', choices=PHASES, required=True)
    parser.add_argument('--run', action='store_true', help='使用现有 NVIDIA 服务，默认不出网')
    parser.add_argument('--sealed', type=Path)
    parser.add_argument('--locked', help='首批快照指纹')
    parser.add_argument('--reuse', type=Path, nargs=3, metavar=('A', 'B', 'C'), help='final 复用三个开发批次目录')
    args = parser.parse_args()
    if args.phase == 'holdout' and not (args.run and args.locked and args.sealed):
        parser.error('验证方锁版后传 --run --locked 和 --sealed')
    if args.phase != 'holdout' and args.sealed:
        parser.error('公开阶段禁止指定封存题')
    if not args.run:
        for item, arm, rep in plan(questions(), args.phase):
            print(item['id'], arm, rep)
        return
    if args.phase != 'A' and not args.locked:
        parser.error('须传首批 --locked 摘要')
    if (args.phase == 'final') != bool(args.reuse):
        parser.error('仅 final 须传 --reuse A目录 B目录 C目录')
    directories = [inside(ROOT / 'tests/_tmp', d) for d in args.reuse or []]
    sealed = args.sealed.resolve() if args.sealed else None
    dest, source_hash = snapshot()
    os.chdir(dest)
    sys.path.insert(0, str(dest))
    cache = inside(dest, dest / 'cache')
    cache.mkdir()
    tempfile.tempdir = str(cache)
    os.environ.update(TMP=str(cache), TEMP=str(cache), TMPDIR=str(cache), XDG_CACHE_HOME=str(cache))
    cfg = configure(dest)
    settings = parameters(cfg)
    variable = {'CIVIL_QA_ANSWER_QUALITY', 'CIVIL_QA_TRACE_DIR', 'CIVIL_QA_AUTH_DB', 'CIVIL_QA_OBS_DB', 'CIVIL_QA_SESSIONS_DB'}
    switches = {k: v for k, v in os.environ.items() if k.startswith('CIVIL_QA_') and k not in variable
                and not any(word in k for word in ('KEY', 'SECRET', 'PASSWORD'))}
    lock = hashlib.sha256((source_hash + json.dumps([settings, switches], sort_keys=True)).encode()).hexdigest()
    print(f'锁版摘要 {lock}', flush=True)
    if args.locked and args.locked != lock:
        raise ValueError('快照与锁版不一致')
    items = questions(sealed, locked=bool(args.locked))
    jobs = list(plan(items, args.phase))
    previous = reuse(items, directories, lock) if directories else {}
    append(dest / 'manifest.jsonl', {'lock': lock, 'source': source_hash, 'phase': args.phase,
                                     'model': cfg.llm.model, 'temperature': cfg.llm.temperature,
                                     'settings': settings, 'reused': list(previous),
                                     'scheduled': [(it['id'], arm, rep) for it, arm, rep in jobs]})
    execute(cfg, dest, jobs, previous)


if __name__ == '__main__':
    main()
