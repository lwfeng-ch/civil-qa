import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import * as markdown from '../web/src/markdown.js'

const requireWeb = createRequire(new URL('../web/package.json', import.meta.url))
const vue = requireWeb('vue')
const { parse, compileScript } = requireWeb('vue/compiler-sfc')
const { transformSync } = requireWeb('esbuild')
const source = readFileSync(new URL('../web/src/views/Chat.vue', import.meta.url), 'utf8')
const script = compileScript(parse(source, { filename: 'Chat.vue' }).descriptor, { id: 'Chat' })
const setup = new Function('module', 'require', 'localStorage', 'window', 'document', 'navigator',
  transformSync(script.content, { format: 'cjs' }).code)

const renderer = vue.createRenderer({
  createElement: () => ({}), insert() {}, remove() {}, patchProp() {},
  parentNode: () => null, nextSibling: () => null
})

function scenario(t, { refs = [], narrow = false } = {}) {
  const module = {}, copied = []
  const imports = {
    vue, 'vue-router': { useRoute: () => ({ query: {} }) }, '../markdown': markdown,
    '../useAsync': { useTicker: () => ({ stop() {} }) },
    '../api': { api: { health: async () => ({}), article: async id => ({ id, text: '甲[.*]乙[.*]丙' }) } }
  }
  setup(module, key => imports[key], { getItem() {} },
    { addEventListener() {}, removeEventListener() {}, matchMedia: () => ({ matches: narrow }) },
    { querySelectorAll: () => refs },
    { clipboard: { writeText: async value => copied.push(value) } })
  let state
  const app = renderer.createApp({ setup() {
    state = module.exports.default.setup({}, { expose() {} })
    return () => vue.h('div')
  } })
  app.mount({})
  t.after(() => app.unmount())
  return { state, copied }
}

const a = '《甲法》#第1条'
const b = '《乙法》#第1条'
const message = {
  role: 'assistant', status: 'passed', citations: [{ id: a }, { article_id: b }],
  content: '先看<ref id="' + b + '"/>。\n再对照<ref id="' + a + '" />和<ref id="' + b + '">。'
}

test('复制单条回答保留换行，正文编号按交付题录对齐，同条号异法名可区分', async t => {
  const { state, copied } = scenario(t)
  state.messages.value = [{ role: 'user', content: '不应复制的问题' }, message]
  await state.copyAnswer(state.messages.value[1])
  assert.deepEqual(copied, ['先看[2]。\n再对照[1]和[2]。\n\n引用法条\n[1] 《甲法》第1条\n[2] 《乙法》第1条'])
})

test('未交付的回答不可复制，降级条文不标成依据，未列入的条号不套用已有编号', async t => {
  const { state, copied } = scenario(t)
  await state.copyAnswer({ ...message, streaming: true })
  assert.equal(copied.length, 0)
  await state.copyAnswer({ ...message, status: 'degraded', citations: [{ id: a }] })
  assert.match(copied[0], /相关条文/)
  assert.doesNotMatch(copied[0], /引用法条|<ref|\[2\]/)
  assert.match(copied[0], /《乙法》第1条/)
  await state.copyAnswer({ role: 'assistant', content: '没有依据', status: 'give_up' })
  assert.equal(copied[1], '没有依据')
})

test('条文查找可前后循环定位，换条或改词后重置，无匹配不跳转', async t => {
  const { state: s } = scenario(t)
  const seen = []
  s.citePanelEl.value = { querySelectorAll: () => [1, 2].map(i => ({ scrollIntoView: () => seen.push(i) })) }
  await s.mountCites(message, a)
  s.citeQuery.value = '[.*]'
  await vue.nextTick()
  assert.equal(s.matches.value.length, 3)
  await s.locateMatch(1)
  await s.locateMatch(-1)
  await s.locateMatch(1)
  assert.deepEqual(seen, [1, 2, 1])
  s.citeActive.value = b
  await vue.nextTick()
  assert.equal(s.matchNumber.value, 0)
  s.citeQuery.value = '未出现'
  await s.locateMatch(1)
  assert.equal(seen.length, 3)
})

test('从原文定位到所属回答的行内引文，同法条不同轮次不串选，手机收起底部弹层', async t => {
  const focused = []
  const refs = [0, 1].map(i => ({
    closest: () => ({ dataset: { messageIndex: String(i) } }),
    getAttribute: () => a,
    classList: { toggle(name, on) { this.on = on } },
    setAttribute() {}, removeAttribute() {},
    focus: () => focused.push(i), scrollIntoView() {}, isConnected: true
  }))
  const { state: s } = scenario(t, { refs, narrow: true })
  s.messages.value = [{ ...message, __index: 0 }, { ...message, __index: 1 }]
  await s.mountCites(s.messages.value[1], a, { focus: true })
  assert.equal(s.citeModal.value, true)
  await s.locateAnswer()
  assert.equal(s.citeModal.value, false)
  assert.deepEqual(focused, [1])
  assert.deepEqual(refs.map(r => r.classList.on), [false, true])
})

test('历史正文中未列入本轮题录的引文不能打开误配的原文', async t => {
  const btn = {
    closest: () => ({ dataset: { messageIndex: '0' } }),
    getAttribute: () => b, classList: { toggle() {} }, setAttribute() {}, removeAttribute() {}
  }
  const { state: s } = scenario(t, { refs: [btn] })
  s.messages.value = [{ ...message, __index: 0, citations: [{ id: a }] }]
  await vue.nextTick()
  assert.equal(btn.disabled, true)
  assert.match(btn.title, /未附原文/)
  s.onAnswerRefClick(s.messages.value[0], { target: { closest: () => btn } })
  assert.equal(s.citeOpen.value, false)
})
