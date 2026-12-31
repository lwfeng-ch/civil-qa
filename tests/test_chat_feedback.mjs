import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'

const requireWeb = createRequire(new URL('../web/package.json', import.meta.url))
const vue = requireWeb('vue')
const { parse, compileScript } = requireWeb('vue/compiler-sfc')
const { transformSync } = requireWeb('esbuild')
const source = readFileSync(new URL('../web/src/views/Chat.vue', import.meta.url), 'utf8')
const script = compileScript(parse(source, { filename: 'Chat.vue' }).descriptor, {
  id: 'Chat', inlineTemplate: true, templateOptions: { compilerOptions: { hoistStatic: false } }
})
const load = new Function('module', 'require', 'localStorage', 'window', 'document',
  transformSync(script.content, { format: 'cjs' }).code)

// 在内存中挂载真实模板，保留 Vue 的事件绑定和异步重渲染。
const node = (tag, text = '') => ({ tag, text, children: [], props: {}, style: {}, focus() {}, addEventListener() {} })
const renderer = vue.createRenderer({
  createElement: tag => node(tag), createText: text => node('#text', text), createComment: () => node('#comment'),
  setText(el, text) { el.text = text }, setElementText(el, text) { el.children = []; el.text = text },
  patchProp(el, key, old, value) { el.props[key] = value },
  parentNode: el => el.parent, nextSibling: el => el.parent.children[el.parent.children.indexOf(el) + 1],
  insert(el, parent, anchor) {
    el.parent = parent
    parent.children.splice(anchor ? parent.children.indexOf(anchor) : parent.children.length, 0, el)
  },
  remove(el) { el.parent.children.splice(el.parent.children.indexOf(el), 1) }
})
const nodes = el => [el, ...el.children.flatMap(nodes)]
const text = el => nodes(el).map(n => n.text).join('')
const flush = () => new Promise(resolve => setImmediate(resolve))

async function mount(t, health = async () => ({}), extraApi = {}) {
  const requests = []
  const api = {
    health, chatSessions: async () => ({ sessions: [{ id: 'B', title: '另一会话' }] }),
    chatSession: async () => ({ messages: [{ role: 'assistant', message_id: 7, content: '示例回答' }] }),
    feedback(payload) {
      const request = Promise.withResolvers()
      requests.push({ payload, ...request })
      return request.promise
    },
    ...extraApi
  }
  const imports = {
    '../components/CivilMark.vue': () => null,
    vue, 'vue-router': { useRoute: () => ({ query: {} }) }, '../useAsync': { useTicker: () => ({ stop() {} }) },
    '../api': { api, renderAnswer: s => s, statusMeta: () => ({}), fmtTime: () => '' }
  }
  const module = {}
  load(module, key => imports[key], { getItem: () => 'A', setItem() {}, removeItem() {} },
    { addEventListener() {}, removeEventListener() {} }, { querySelectorAll: () => [] })
  const root = node('root')
  const app = renderer.createApp(module.exports.default)
  app.component('router-link', () => null)
  app.mount(root)
  t.after(() => app.unmount())
  await flush()
  const button = label => nodes(root).find(n => n.tag === 'button' && (n.props['aria-label'] || text(n)) === label)
  const click = async label => {
    const el = button(label)
    assert.ok(el && !el.props.disabled, `应能点击${label}`)
    el.props.onClick()
    await flush()
  }
  return { root, button, click, requests }
}

test('法条数仅使用健康接口返回的有效计数，缺失时不显示预设条数', async t => {
  for (const count of [0, 3154]) {
    const { root } = await mount(t, async () => ({ articles: count }))
    assert.ok(text(root).includes(`已加载 ${count} 条法条`))
  }
  for (const health of [async () => ({}), async () => { throw new Error('offline') }]) {
    const { root } = await mount(t, health)
    assert.ok(text(root).includes('法条数量暂未确认'))
    assert.ok(!text(root).includes('1260'))
  }
})

test('回放已挂载的引用面板，异步返回的法条全文取代摘要', async t => {
  const reply = Promise.withResolvers()
  const id = '《民法典》#第586条'
  const { root } = await mount(t, undefined, {
    chatSession: async () => ({ messages: [
      { role: 'assistant', content: '示例', citations: [{ id, snippet: '截断内容' }] }
    ] }),
    article: async key => { assert.equal(key, id); return reply.promise }
  })
  assert.ok(!text(root).includes('完整法条内容'))
  reply.resolve({ text: '完整法条内容' })
  await flush()
  assert.ok(text(root).includes('完整法条内容'))
  assert.ok(!text(root).includes('截断内容'))
})

test('点踩等待原因，连点只发一次，成功后仍可修改同一条反馈', async t => {
  const { root, button, click, requests } = await mount(t)
  await click('没帮助')
  assert.equal(requests.length, 0, '点踩时不能先发空原因')
  const choose = button('结论有误').props.onClick
  choose()
  choose()
  await flush()
  assert.equal(requests.length, 1)
  assert.deepEqual(requests[0].payload, { session_id: 'A', message_id: 7, rating: -1, reason: 'wrong_conclusion' })
  assert.doesNotMatch(text(root), /已反馈/)
  requests[0].resolve()
  await flush()
  await click('修改原因')
  await click('引用不准')
  assert.deepEqual(requests[1].payload, { session_id: 'A', message_id: 7, rating: -1, reason: 'wrong_article' })
  requests[1].reject(new Error('offline'))
  await flush()
  assert.match(text(root), /失败/)
  await click('引用不准')
  assert.deepEqual(requests[2].payload, requests[1].payload)
  requests[2].resolve()
  await flush()
  assert.match(text(root), /已反馈/)
  assert.doesNotMatch(text(root), /失败/)
})

test('显式跳过才发空原因，补选期间切换会话不会串写', async t => {
  const { root, button, click, requests } = await mount(t)
  await click('没帮助')
  await click('跳过')
  assert.deepEqual(requests[0].payload, { session_id: 'A', message_id: 7, rating: -1, reason: '' })
  requests[0].resolve()
  await flush()
  await click('补充原因')
  const oldClick = button('信息不全').props.onClick
  await click('信息不全')
  assert.equal(requests[1].payload.reason, 'missing_info')
  await click('历史')
  nodes(root).find(n => n.props.class === 'hist-main').props.onClick()
  await flush()
  requests[1].resolve()
  await flush()
  oldClick()
  assert.equal(requests.length, 2)
  assert.doesNotMatch(text(root), /已反馈/)
  await click('有帮助')
  assert.deepEqual(requests[2].payload, { session_id: 'B', message_id: 7, rating: 1, reason: '' })
  requests[2].resolve()
  await flush()
  assert.match(text(root), /已反馈/)
})

test('点赞失败可见且能重试', async t => {
  const { root, click, requests } = await mount(t)
  await click('有帮助')
  requests[0].reject(new Error('offline'))
  await flush()
  assert.match(text(root), /失败/)
  await click('有帮助')
  requests[1].resolve()
  await flush()
  assert.match(text(root), /已反馈/)
  assert.doesNotMatch(text(root), /失败/)
})
