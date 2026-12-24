import test from 'node:test'
import assert from 'node:assert/strict'
import { mergeRows, percentage, chartSamples, changeReport, eventLabel } from '../web/src/evalState.mjs'

test('test_eval_view_state', () => {
  assert.equal(percentage(null), '—')
  assert.equal(percentage(0), '0.0%')
  assert.equal(percentage(.25), '25.0%')
  assert.match(eventLabel('force_answer'), /强制/)
  assert.match(eventLabel('blocked'), /拦截/)
})
test('answer outcomes and failures have readable labels', async () => {
  const { codeLabel } = await import('../web/src/evalState.mjs')
  for (const code of ['answered_ok','answered_bad','no_substantive_answer','refusal_needs_review','unknown','gate:idle_loop','runner_error: TimeoutError']) {
    assert.match(codeLabel(code), /[\u4e00-\u9fff]/)
  }
  assert.notEqual(codeLabel('answered_ok'), codeLabel('answered_bad'))
})
test('test_reconnect_without_duplicate_rows', () => {
  const old = [{ position: 1 }]
  assert.deepEqual(mergeRows(old, [{ position: 1 }, { position: 2 }]).map(r => r.position), [1, 2])
  assert.equal(mergeRows(old, [{ position: 3 }]), null)
  assert.equal(old.length, 1)
})
test('test_chart_null_samples', () => {
  assert.deepEqual(chartSamples([{value: 0}, {value: null}, {value: 0.5}]), [{value: 0}, {value: 0.5}])
})
test('test_report_switch_and_retry_state', () => {
  const old = { id: 'A', markdown: 'original', analysis: { losses: 'old' } }
  assert.equal(changeReport(old, 'A', null), old)
  assert.equal(changeReport(old, 'B', null), null)
  assert.equal(changeReport(old, 'B', { markdown: 'new' }).markdown, 'new')
})

// Mount the actual SFC with Vue's renderer. Only the host nodes and HTTP boundary are simulated.
import { createRequire } from 'node:module'
import { readFileSync } from 'node:fs'
import * as state from '../web/src/evalState.mjs'
const requireWeb = createRequire(new URL('../web/package.json', import.meta.url))
const vue = requireWeb('vue')
const { parse, compileScript } = requireWeb('vue/compiler-sfc')
const { transformSync } = requireWeb('esbuild')
const flush = () => new Promise(resolve => setImmediate(resolve))
function deferred() {
  let resolve
  const promise = new Promise(done => { resolve = done })
  return { promise, resolve }
}
function node(tag, text = '') {
  return { tag, text, children: [], props: {}, open: false,
    showModal() { this.open = true }, close() { this.open = false },
    addEventListener() {}, get options() { return this.children.filter(c => c.tag === 'option') } }
}
const renderer = vue.createRenderer({
  createElement: tag => node(tag), createText: text => node('#text', text), createComment: () => node('#comment'),
  setText(el, text) { el.text = text }, setElementText(el, text) { el.children = []; el.text = text },
  patchProp(el, key, old, value) { el.props[key] = value },
  parentNode: el => el.parent, nextSibling: el => el.parent.children[el.parent.children.indexOf(el) + 1],
  insert(el, parent, anchor) {
    el.parent = parent
    parent.children.splice(anchor ? parent.children.indexOf(anchor) : parent.children.length, 0, el)
  },
  remove(el) { el.parent.children.splice(el.parent.children.indexOf(el), 1) },
})
const nodes = el => [el, ...el.children.flatMap(nodes)]
const text = el => nodes(el).map(n => n.text).join('')
const button = (el, label) => nodes(el).find(n => n.tag === 'button' && text(n) === label)
async function mount(t, name, props, api) {
  const filename = name + '.vue'
  const source = readFileSync(new URL('../web/src/components/' + filename, import.meta.url), 'utf8')
  const { descriptor } = parse(source, { filename })
  const script = compileScript(descriptor, { id: name, inlineTemplate: true, templateOptions: { compilerOptions: { hoistStatic: false } } })
  const module = {}
  const imports = { vue, '../api': { evaluation: api }, '../evalState.mjs': state }
  new Function('module', 'require', transformSync(script.content, { format: 'cjs' }).code)(module, key => imports[key])
  const root = node('root')
  const app = renderer.createApp({ render: () => vue.h(module.exports.default, props) })
  app.mount(root)
  t.after(() => app.unmount())
  await flush()
  return { root, dialog: nodes(root).find(n => n.tag === 'dialog') }
}
const run = id => ({ id, report_ready: true })
const catalog = { choices: [{ source: 'service', model: 'demo', key_set: true, binding_version: 'v' }] }
const reportApi = {
  get: async path => path === 'analysis/options' ? catalog : { markdown: path },
  download: (id, format = 'md', variant = 'full') => [id, format, variant].join('/')
}

test('process drawer keeps citation corrections and search health separate from failures', async t => {
  const events = [{ event: 'search', fields: { retrieval_status: 'degraded', vector_status: 'cooldown', rerank_status: 'disabled' } }]
  const detail = { row: { stripped_count: 2 }, basis: { defects: [] }, prefix: { denominators: {} },
    turns: [{ retrieval_status: 'degraded', events }] }
  const { dialog } = await mount(t, 'EvalProcess', { id: 'A', position: 1 }, { get: async () => detail })
  assert.match(text(dialog), /已剔除 2 处悬空引用/)
  assert.match(text(dialog), /检索.*降级/)
  assert.match(text(dialog), /向量.*冷却/)
  assert.match(text(dialog), /精排.*关闭/)
})

test('history shows limited comparisons without connecting them to adjacent points', async t => {
  const summary = { n: 3, denominators: {}, attribution_version: 'v2', n_stripped_items: 1, n_stripped_refs: 2,
    n_attribution_calibrated: 3, retrieval_health_counts: { healthy: 2, degraded: 1 } }
  const trend = [true, false, true, true].map((comparable, i) => ({ id: String(i), model: 'demo', comparable,
    comparison_note: comparable ? '' : '检索曾降级', finished_at: i, overall_ok_rate: .5, n_ok_rate_denominator: 2 }))
  const { root } = await mount(t, 'EvalCharts', { run: run('A'), summary, trend, rows: [] }, {})
  assert.match(text(root), /检索曾降级/)
  assert.match(text(root), /剔除.*2 处/)
  assert.equal(nodes(root).filter(n => n.tag === 'line' && n.props.stroke === 'var(--ev-series)').length, 1)
  assert.equal(nodes(root).filter(n => n.tag === 'button').length, 4)
})

test('verify codes are distinct from final status in the process drawer', async t => {
  const events = ['retry', 'pass'].map(status => ({ event: 'verify', fields: { status } }))
  events.push({ event: 'final', fields: { status: 'pass' } })
  const detail = { row: {}, basis: {}, prefix: { denominators: {} }, turns: [{ status: 'passed', events }] }
  const { dialog } = await mount(t, 'EvalProcess', { id: 'A', position: 1 }, { get: async () => detail })
  assert.match(text(dialog), /验收通过（pass）/)
  assert.match(text(dialog), /需重试（retry）/)
  assert.match(text(dialog), /交付成功（pass）/)
  assert.match(text(dialog), /通过验收（passed）/)
})

test('process drawer renders readable references, fields and seconds without changing the answer', async t => {
  const answer = '依据<ref id="《民法典》#第587条"/><ref id=" 《民法典》 # 第588条 " />，金额 123.45 元。\n> 2 > 1 <note>原文</note>\n\n> 以上内容基于公开法条自动检索生成，仅供参考。'
  const elapsed = 0.019545316696166992
  const fields = { sources: ['甲', '乙'], no_progress_rounds: 0, valid: true, rank_first: false, extra: 123.45 }
  const turn = { answer, elapsed, events: [{ event: 'search', ts: elapsed, fields }] }
  const detail = { row: {}, basis: {}, prefix: { denominators: {} }, turns: [turn] }
  const { dialog } = await mount(t, 'EvalProcess', { id: 'A', position: 1 }, { get: async () => detail })
  const rendered = text(dialog)
  assert.match(rendered, /依据《民法典》第587条、《民法典》第588条，金额 123\.45 元。\n> 2 > 1 <note>原文<\/note>\n\n以上内容基于公开法条自动检索生成，仅供参考。/)
  assert.match(rendered, /来源　甲；乙/)
  assert.match(rendered, /无进展轮数　0/)
  assert.match(rendered, /有效　是/)
  assert.match(rendered, /按排名优先　否/)
  assert.match(rendered, /extra　123\.45/)
  assert.deepEqual(nodes(dialog).filter(el => el.tag === 'small').map(text), ['0.020 秒', '— 轮 · — Token · 0.020 秒'])
  assert.equal(turn.answer, answer)
})

test('late model catalog cannot reopen after switching away and back', async t => {
  const first = deferred()
  const props = vue.reactive({ run: run('A'), history: [] })
  const { root, dialog } = await mount(t, 'EvalReports', props, { ...reportApi,
    get: path => path === 'analysis/options' ? first.promise : reportApi.get(path) })
  button(root, '模型分析').props.onClick()
  props.run = run('B'); await flush()
  props.run = run('A'); await flush()
  first.resolve(catalog); await flush()
  assert.equal(dialog.open, false)
  assert.ok(!button(root, '模型分析').props.disabled)
})

test('a delayed report from a previous visit cannot replace the current batch report', async t => {
  const first = deferred()
  const props = vue.reactive({ run: run('A'), history: [] })
  let calls = 0
  const { root } = await mount(t, 'EvalReports', props, { ...reportApi,
    get: path => ++calls === 1 ? first.promise : reportApi.get(path) })
  props.run = run('B'); await flush()
  assert.match(text(root), /runs\/B\/report/)
  props.run = run('A'); await flush()
  first.resolve({ markdown: 'stale' }); await flush()
  assert.match(text(root), /runs\/A\/report/)
  assert.doesNotMatch(text(root), /stale/)
})

test('old analysis completion cannot replace target or feedback for the next batch', async t => {
  const first = deferred(), sent = []
  const props = vue.reactive({ run: run('batch-A'), history: [] })
  const { root, dialog } = await mount(t, 'EvalReports', props, { ...reportApi,
    post: async path => { sent.push(path); if (sent.length === 1) return first.promise } })
  await button(root, '模型分析').props.onClick(); await flush()
  button(dialog, '确认发送并分析').props.onClick()
  props.run = run('batch-B'); await flush()
  assert.ok(!button(root, '模型分析').props.disabled)
  await button(root, '模型分析').props.onClick(); await flush()
  first.resolve(); await flush()
  assert.ok(dialog.open)
  assert.match(text(dialog), /batch-B/)
  assert.doesNotMatch(text(dialog), /batch-A|分析已追加/)
  await button(dialog, '确认发送并分析').props.onClick(); await flush()
  assert.deepEqual(sent, ['runs/batch-A/analysis', 'runs/batch-B/analysis'])
  assert.match(text(dialog), /分析已追加/)
})

test('dialog always downloads the base report after analysis and failed retry', async t => {
  let attempts = 0
  const { root, dialog } = await mount(t, 'EvalReports', { run: run('target'), history: [] }, { ...reportApi,
    get: async path => path === 'analysis/options' ? catalog : { markdown: 'body', analysis: attempts > 0 },
    post: async () => { if (++attempts > 1) throw new Error('重试失败') } })
  await button(root, '模型分析').props.onClick(); await flush()
  for (let i = 0; i < 2; i++) {
    await button(dialog, '确认发送并分析').props.onClick(); await flush()
    assert.equal(nodes(dialog).find(el => el.tag === 'a').props.href, 'target/md/base')
    assert.equal(nodes(root).find(el => el.tag === 'a' && text(el) === '下载含分析版').props.href, 'target/md/full')
  }
  assert.match(text(dialog), /重试失败/)
})

test('preview page failure is visible in the dialog, keeping the page for retry', async t => {
  const set = { id: 's', name: '测试集' }
  let calls = 0
  const { root, dialog } = await mount(t, 'EvalDataset', { sets: [set] }, { get: async path => {
    if (++calls === 2) throw new Error('页面暂不可用')
    return { set, total: 60, items: [{ id: path.endsWith('=50') ? 'page2' : 'page1' }] }
  } })
  button(root, '预览').props.onClick(); await flush()
  button(dialog, '下一页').props.onClick(); await flush()
  assert.match(text(dialog), /页面暂不可用/)
  assert.match(text(dialog), /page1/)
  assert.ok(!button(dialog, '下一页').props.disabled)
  button(dialog, '下一页').props.onClick(); await flush()
  assert.match(text(dialog), /page2/)
  assert.doesNotMatch(text(root), /页面暂不可用/)
})
