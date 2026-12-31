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
const load = new Function('module', 'require', 'localStorage', 'window', 'document', 'navigator',
  transformSync(script.content, { format: 'cjs' }).code)
const node = (tag, text = '') => ({
  tag, text, children: [], props: {}, style: {}, listeners: {}, focus() {}, querySelector() { return null },
  getRootNode() { return { activeElement: null } },
  addEventListener(key, fn) { this.listeners[key] = fn }
})
// 运行真实 Vue 模板，替换浏览器宿主、剪贴板与 HTTP 层。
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
const id = '《民法典》#第586条'
const question = { role: 'user', content: '示例问题' }
const answer = { role: 'assistant', content: '示例回答', citations: [{ id, snippet: '条文摘要' }] }
const full = '甲[.*]乙\n丙[.*]丁'

async function mount(t, {
  messages = [question, answer], narrow = false,
  chatSessions = async () => ({ sessions: [] }),
  article = async () => ({ text: full, id })
} = {}) {
  const copied = [], streams = []
  const api = { health: async () => ({}), chatSession: async () => ({ messages }), chatSessions, article }
  const imports = {
    '../components/CivilMark.vue': () => null,
    vue, 'vue-router': { useRoute: () => ({ query: {} }) },
    '../useAsync': { useTicker: () => ({ start() {}, stop() {}, now: vue.ref(Date.now()) }) },
    '../api': {
      api, renderAnswer: s => s, statusMeta: () => ({}), fmtTime: () => '',
      openStream(path, callbacks) {
        const stream = { ...callbacks, close() { this.closed = true } }
        streams.push(stream)
        return stream
      }
    }
  }
  const module = {}
  const listeners = {}
  const events = { addEventListener(key, fn) { listeners[key] = fn }, removeEventListener(key) { delete listeners[key] } }
  const storage = new Map([['civilqa_session', 'A']])
  load(module, key => imports[key], {
    getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value),
    removeItem: key => storage.delete(key)
  }, {
    ...events, matchMedia: () => ({ ...events, matches: narrow })
  }, { querySelectorAll: () => [] }, { clipboard: { writeText: async s => copied.push(s) } })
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
  return { root, button, click, copied, streams, storage, listeners }
}

test('当前条文逐字查找，不解析正则，复制不带高亮标签且保留换行', async t => {
  const { root, copied, click } = await mount(t)
  const input = nodes(root).find(n => n.tag === 'input')
  input.value = '[.*]'
  input.listeners.input({ target: input })
  await flush()
  assert.deepEqual(nodes(root).filter(n => n.tag === 'mark').map(text), ['[.*]', '[.*]'])
  assert.match(text(root), /2 处/)
  await click('复制原文')
  assert.deepEqual(copied, ['《民法典》第586条\n' + full])
  input.value = '<script>'
  input.listeners.input({ target: input })
  await flush()
  assert.match(text(root), /无匹配/)
  assert.equal(nodes(root).filter(n => n.tag === 'mark').length, 0)
})

test('拒答或中断的末条消息，不自动打开前一答的引用', async t => {
  for (const tail of [question, { role: 'assistant', content: '没有依据', meta: { status: 'give_up' } }]) {
    let calls = 0
    const { root } = await mount(t, { messages: [answer, tail], article: async () => { calls++ } })
    assert.equal(calls, 0)
    assert.ok(!text(root).includes('条文摘要'))
  }
})

test('未通过核验不一概解释为检索失败', async t => {
  const { root } = await mount(t, { messages: [{ role: 'assistant', content: '未完成', meta: { status: 'give_up' } }] })
  assert.match(text(root), /暂未作答/)
  assert.match(text(root), /本次未能提供通过核验的答复/)
  assert.doesNotMatch(text(root), /查无依据|在法条库里没找到/)
})

test('历史列表尚未返回时已可键盘关闭，关闭后待背景恢复再聚焦历史按钮', async t => {
  const deferred = Promise.withResolvers()
  const { root, button, click } = await mount(t, { chatSessions: () => deferred.promise })
  let activated = false
  button('历史').focus = () => {
    const header = nodes(root).find(n => n.tag === 'header')
    activated = !header.props.inert
  }
  await click('历史')
  assert.match(text(root), /正在载入/)
  await click('关闭')
  assert.ok(activated)
  deferred.resolve({ sessions: [] })
  await flush()
  assert.ok(!button('关闭'))
})

test('弹层背景随屏宽切换，Esc 关闭后聚焦当前回答的引用入口', async t => {
  const { root, click, listeners } = await mount(t, { narrow: true })
  const panel = nodes(root).find(n => n.tag === 'aside')
  const main = nodes(root).find(n => n.tag === 'main')
  const list = nodes(root).find(n => n.props.role === 'log')
  const bar = nodes(root).find(n => n.props.class === 'cite-bar')
  const pill = nodes(root).find(n => n.props.class === 'cite-pill on')
  let activated = false
  list.querySelector = selector => selector === '[data-cite-message="1"]' ? bar : null
  bar.querySelector = selector => selector === '.cite-pill.on' ? pill : null
  pill.isConnected = true
  pill.focus = () => { activated = !main.props.inert }
  await click('展开引用面板，共 1 条')
  assert.equal(panel.props.role, 'dialog')
  assert.equal(main.props.inert, true)
  listeners.change({ matches: false })
  await flush()
  assert.equal(panel.props.role, 'complementary')
  assert.equal(main.props.inert, false)
  listeners.change({ matches: true })
  await flush()
  assert.equal(main.props.inert, true)
  listeners.keydown({ key: 'Escape', target: panel })
  await flush()
  assert.ok(activated)
})

test('降级结果仅标注相关条文，窄屏主动打开才显示全文面板', async t => {
  const { root, click } = await mount(t, {
    messages: [{ ...answer, meta: { status: 'degraded' } }], narrow: true
  })
  assert.match(text(root), /未确认能支持结论/)
  assert.doesNotMatch(text(root), /已核对/)
  const panel = nodes(root).find(n => n.tag === 'aside')
  assert.match(panel.props.class, /collapsed/)
  await click('展开引用面板，共 1 条')
  assert.doesNotMatch(panel.props.class, /collapsed/)
})

test('原文加载失败或返回其他条号时保留摘要，重试后显示正确条文', async t => {
  let calls = 0
  const { root, click, button } = await mount(t, {
    article: async () => {
      if (++calls === 1) throw new Error('offline')
      if (calls === 2) return { id: '其他条号', text: '无关内容' }
      return { text: full, id }
    }
  })
  assert.match(text(root), /条文摘要/)
  assert.ok(!button('复制原文'))
  await click('重新加载原文')
  assert.doesNotMatch(text(root), /无关内容/)
  await click('重新加载原文')
  assert.ok(text(root).includes(full))
  assert.ok(button('复制原文'))
})

test('开新对话后旧流即使返回，也不能覆盖新会话或挂载引用', async t => {
  // 无浏览器宿主也要允许 Vue v-model 更新现存 textarea，模拟未聚焦的普通根节点。
  globalThis.Document = class {}
  globalThis.ShadowRoot = class {}
  t.after(() => { delete globalThis.Document; delete globalThis.ShadowRoot })
  const { root, streams, click, storage } = await mount(t, { messages: [] })
  nodes(root).find(n => n.props.class === 'example-prompt').props.onClick()
  await flush()
  assert.equal(streams.length, 0, '选择示例只填草稿')
  await click('发送')
  await click('新对话')
  assert.ok(streams[0].closed)
  streams[0].onResult({ session_id: 'A', status: 'passed', citations: answer.citations, answer: '旧答' })
  await flush()
  assert.ok(!storage.has('civilqa_session'))
  assert.doesNotMatch(text(root), /条文摘要|旧答/)
})
