import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'

const requireWeb = createRequire(new URL('../web/package.json', import.meta.url))
const vue = requireWeb('vue')
const { parse, compileScript } = requireWeb('vue/compiler-sfc')
const { renderToString } = requireWeb('@vue/server-renderer')
const { transformSync } = requireWeb('esbuild')
const source = readFileSync(new URL('../web/src/views/Chat.vue', import.meta.url), 'utf8')
const { descriptor } = parse(source, { filename: 'Chat.vue' })
const compiled = compileScript(descriptor, { id: 'Chat' })
const setup = new Function('module', 'require', 'localStorage', 'window', 'document',
  transformSync(compiled.content, { format: 'cjs' }).code)
const flush = () => new Promise(resolve => setImmediate(resolve))

async function scenario(api = {}, browser = {}) {
  const module = {}, requests = [], storage = new Map()
  const imports = {
    '../components/CivilMark.vue': () => null,
    vue, 'vue-router': { useRoute: () => ({ query: {} }) },
    '../useTheme': { cycleTheme() {} },
    '../useAsync': { useTicker: () => ({ start() {}, stop() {}, now: vue.ref(Date.now()) }) },
    '../api': {
      api, openStream(path, handlers) {
        const stream = { path, ...handlers, closed: false, close() { this.closed = true } }
        requests.push(stream)
        return stream
      }
    }
  }
  setup(module, key => imports[key], {
    getItem: key => storage.get(key), setItem: (key, v) => storage.set(key, v),
    removeItem: key => storage.delete(key)
  }, browser, { querySelectorAll: () => [] })
  let state
  await renderToString(vue.createSSRApp({
    setup() {
      state = module.exports.default.setup({}, { expose() {} })
      return () => vue.h('div')
    }
  }))
  return { state, requests, storage }
}

test('停止等待后保存首包会话 ID，旧连接不能修改草稿或再交付回答', async () => {
  const { state: s, requests, storage } = await scenario()
  s.send('保管到期怎么办')
  requests[0].onStart('sid-A')
  assert.equal(storage.get('civilqa_session'), 'sid-A')
  s.input.value = '补充的问题'
  s.stopWaiting()
  assert.equal(requests[0].closed, true)
  assert.equal(s.messages.value.at(-1).status, 'interrupted')
  assert.equal(s.sending.value, false)
  assert.match(s.messages.value.at(-1).connectionNote, /历史会话/)
  requests[0].onResult({ session_id: 'stale', answer: 'late', status: 'passed' })
  requests[0].onStart('stale')
  requests[0].onDone()
  s.restoreQuestion(1)
  assert.equal(s.input.value, '补充的问题')
  assert.equal(s.sessionId.value, 'sid-A')
  assert.equal(s.messages.value.at(-1).content, '')
  s.input.value = ''
  s.restoreQuestion(1)
  assert.equal(s.input.value, '保管到期怎么办')
  assert.equal(requests.length, 1)
})

test('断流提示可恢复原问题，已收到的最终回答保留', async () => {
  const { state: s, requests } = await scenario()
  s.send('第一问')
  requests[0].onError('请求过于频繁，请稍后再试')
  assert.equal(s.messages.value.at(-1).connectionNote, '请求过于频繁，请稍后再试')
  s.restoreQuestion(1)
  assert.equal(s.input.value, '第一问')
  s.send()
  requests[1].onResult({ session_id: 'A', answer: '已交付', status: 'passed', citations: [] })
  requests[1].onError('连接中断')
  assert.equal(s.messages.value.at(-1).status, 'passed')
  assert.equal(s.messages.value.at(-1).content, '已交付')
  assert.equal(s.messages.value.at(-1).connectionNote, undefined)
  await flush()
})

test('上滑阅读时接收进度不改变位置，返回最新恢复跟随', async () => {
  const { state: s, requests } = await scenario()
  s.send('第一问')
  await flush()
  const list = { scrollTop: 90, scrollHeight: 800, clientHeight: 200 }
  s.listEl.value = list
  s.trackReading()
  requests[0].onEvent('start', {})
  await flush()
  assert.equal(s.followLatest.value, false)
  assert.equal(list.scrollTop, 90)
  await s.scrollBottom(true)
  assert.equal(s.followLatest.value, true)
  assert.equal(list.scrollTop, 800)
})

test('历史过滤及会话切换保留各自草稿，恢复先前尚未发送的空会话草稿', async () => {
  const { state: s } = await scenario({
    chatSession: async () => ({ messages: [] })
  })
  s.input.value = '新会话的草稿'
  await s.openSession('A')
  assert.equal(s.input.value, '')
  s.input.value = 'A 的追问'
  await s.openSession('B')
  assert.equal(s.input.value, '')
  s.input.value = 'B 的追问'
  await s.openSession('A')
  assert.equal(s.input.value, 'A 的追问')
  s.sessions.value = [{ title: '维修合同', id: 'A' }, { title: '租赁押金', id: 'B' }]
  s.histQuery.value = ' 租赁 '
  assert.deepEqual(s.filteredSessions.value.map(x => x.id), ['B'])
  s.newChat()
  assert.equal(s.input.value, '新会话的草稿')
})

test('SSE 首包是可选事件，旧调用照常接收结果和结束', () => {
  const raw = readFileSync(new URL('../web/src/api.js', import.meta.url), 'utf8')
  const module = {}, listeners = {}
  class Source {
    addEventListener(name, fn) { listeners[name] = fn }
    close() { this.closed = true }
  }
  new Function('module', 'EventSource', 'require', transformSync(raw, { format: 'cjs' }).code)(
    module, Source, () => ({})
  )
  const seen = []
  const first = module.exports.openStream('/demo', { onStart: sid => seen.push(sid) })
  first.onmessage({ data: '{"type":"start","session_id":"first"}' })
  const legacy = module.exports.openStream('/demo', {
    onResult: d => seen.push(d.answer), onDone: () => seen.push('done')
  })
  legacy.onmessage({ data: '{"type":"start","session_id":"second"}' })
  legacy.onmessage({ data: '{"type":"result","data":{"answer":"ok"}}' })
  listeners.done()
  assert.deepEqual(seen, ['first', 'ok', 'done'])
  assert.equal(legacy.closed, true)
})

test('两种草稿独立，结构化预览等于实际提交，恢复后仍可编辑各字段', async () => {
  const { state: s, requests } = await scenario()
  s.input.value = '原直接提问'
  s.changeMode('case')
  s.caseFields.materials = '一份收据'
  assert.equal(s.canSend.value, false)
  s.caseFields.facts = ' 退租后尚未收到押金。 '
  s.chooseExample('押金要得回来吗？')
  assert.equal(requests.length, 0)
  s.changeMode('direct')
  assert.equal(s.input.value, '原直接提问')
  s.changeMode('case')
  const expected = '事情经过\n退租后尚未收到押金。\n\n想解决的问题\n押金要得回来吗？\n\n现有材料\n一份收据'
  assert.equal(s.casePreview.value, expected)
  s.send()
  assert.equal(requests[0].path.question, expected)
  assert.equal(requests[0].path.session_id, '')
  assert.equal(typeof requests[0].path, 'object', '原问题只能放在 POST 正文里')
  assert.equal(s.messages.value[0].content, expected)
  assert.equal(s.input.value, '原直接提问')
  s.stopWaiting()
  s.restoreQuestion(1)
  assert.equal(s.composeMode.value, 'case')
  assert.equal(s.casePreview.value, expected)
  assert.equal(s.input.value, '原直接提问')
  s.caseFields.materials = '更新后的收据'
  assert.equal(s.canRecover(1), false)
  assert.equal(requests.length, 1)
})

test('结构化草稿随会话恢复，示例只能追加到已有文字且不会主动发送', async () => {
  const { state: s, requests } = await scenario({ chatSession: async () => ({ messages: [] }) })
  s.changeMode('case')
  s.caseFields.goal = '合同还能履行吗？'
  s.chooseExample('能否协商？')
  s.chooseExample('能否协商？')
  assert.equal(s.caseFields.goal, '合同还能履行吗？\n能否协商？')
  await s.openSession('B')
  assert.equal(s.composeMode.value, 'direct')
  s.newChat()
  assert.equal(s.composeMode.value, 'case')
  assert.equal(s.caseFields.goal, '合同还能履行吗？\n能否协商？')
  assert.equal(requests.length, 0)
})

test('更正案情复用原三栏，分问逐项追问保留用户草稿', async () => {
  const { state: s, requests } = await scenario()
  s.changeMode('case')
  s.caseFields.facts = '交付两次'
  s.caseFields.goal = '有哪些规定？如何补充依据？'
  s.caseFields.materials = '收据'
  s.send()
  requests[0].onResult({ status: 'passed', answer: '答复', session_id: 'A' })
  requests[0].onDone()
  assert.deepEqual(s.questionsAt(1), ['有哪些规定', '如何补充依据'])
  s.input.value = '补充'
  s.askAbout(s.questionsAt(1)[1])
  assert.match(s.input.value, /^补充\n.*如何补充依据/)
  s.editFacts(1)
  s.caseFields.facts = '只交付一次'
  const revised = s.caseSubmission.value
  assert.match(revised, /^案情更正/)
  s.send()
  assert.equal(requests[1].path.question, revised)
  assert.equal(s.messages.value[0].fields.facts, '交付两次')
  assert.equal(s.messages.value[2].fields.facts, '只交付一次')
})

test('重新读取已处理的历史反馈，保留用户所选原因与审阅者说明', async () => {
  const { state: s } = await scenario()
  s.renderMessages([{ role: 'assistant', message_id: 8, content: '答复',
    feedback: { rating: -1, reason: 'wrong_article', review_status: 'accepted', review_note: '已添加到复核清单' } }])
  const m = s.messages.value[0]
  assert.equal(m.feedback, -1)
  assert.equal(m.reviewStatus, 'accepted')
  assert.equal(m.reviewNote, '已添加到复核清单')
  assert.equal(m.fbReason.t, '引用不准')
})

test('填写经过与材料时不把字段名作为争点，恢复已存答案时只补回执', async () => {
  const ack = [], records = new Map()
  const { state: s, requests } = await scenario({
    job: async () => ({ session_id: 'A', message_id: 3, status: 'completed', delivered: false }),
    ackJob: async id => ack.push(id)
  }, { sessionStorage: { getItem: k => records.get(k), setItem: (k, v) => records.set(k,v),
    removeItem: k => records.delete(k) } })
  s.sessionId.value = 'A'
  s.renderMessages([{ role: 'user', content: '事情经过\n有一份合同\n\n现有材料\n收据' },
    { role: 'assistant', message_id: 3, content: '答复' }])
  assert.deepEqual(s.questionsAt(1), [])
  s.pendingJob('A', 'job')
  await s.restorePending('A', 0)
  assert.deepEqual(ack, ['job'])
  assert.equal(s.messages.value.length, 2)
  assert.equal(s.pendingJob('A'), '')
  assert.equal(requests.length, 0)
})
