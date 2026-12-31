// Exercise real Vue setup functions with synthetic data. No server, browser profile or model needed.
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import * as evalState from '../web/src/evalState.mjs'
import * as feedbackState from '../web/src/feedbackState.mjs'

const requireWeb = createRequire(new URL('../web/package.json', import.meta.url))
const vue = requireWeb('vue')
const { parse, compileScript } = requireWeb('vue/compiler-sfc')
const { transformSync } = requireWeb('esbuild')

function setup(t, name, { api = {}, permissions = [], session = vue.shallowRef(null), openStream } = {}) {
  const filename = name + '.vue'
  const code = readFileSync(new URL('../web/src/views/' + filename, import.meta.url), 'utf8')
  const script = compileScript(parse(code, { filename }).descriptor, { id: name })
  const module = {}, routes = [], mounted = []
  const imports = {
    vue: { ...vue, onMounted: fn => mounted.push(fn), onBeforeUnmount: fn => t.after(fn),
      inject: key => key === 'adminDebugSession' ? session : undefined },
    '../api': { api, openStream, evaluation: api },
    '../useAuth': { useAuth: () => ({ has: permission => permissions.includes(permission) }) },
    '../evalState.mjs': evalState, '../feedbackState.mjs': feedbackState,
    'vue-router': { useRouter: () => ({ push: path => routes.push(path) }), useRoute: () => ({ query: {} }) }
  }
  new Function('module', 'require', transformSync(script.content, { format: 'cjs' }).code)(module, key => imports[key])
  const scope = vue.effectScope()
  const vm = scope.run(() => module.exports.default.setup({}, { expose() {} }))
  t.after(() => scope.stop())
  return { vm, routes, mount: () => Promise.all(mounted.map(fn => fn())) }
}

test('总览区分全站汇总、本人和匿名用量', t => {
  const { vm } = setup(t, 'Dashboard')
  for (const [owner_id, expected] of [['*', '全站'], ['u:7', '本人'], ['anon', '本人']]) {
    vm.usage.value = { owner_id }
    assert.equal(vm.usageScope.value, expected)
  }
})

test('bench hands off only by permission, keeps the result attached to the submitted question and never places it in the URL', async t => {
  const session = vue.shallowRef(null)
  const denied = setup(t, 'Bench', { session })
  denied.vm.inspectQuestion()
  assert.deepEqual(denied.routes, [])
  const sessions = []
  const openStream = (url, handlers) => { sessions.push(handlers); return { close() {} } }
  const { vm, routes } = setup(t, 'Bench', { permissions: ['admin.retrieval'], session, openStream })
  vm.question.value = '原问题'
  vm.run()
  sessions[0].onResult({ answer: '原结果' })
  sessions[0].onDone()
  vm.question.value = '新草稿'
  vm.inspectQuestion()
  assert.deepEqual(routes, ['/admin/retrieval'])
  const next = setup(t, 'Retrieval', { session, permissions: ['admin.bench'] })
  await next.mount()
  assert.equal(next.vm.query.value, '新草稿')
  next.vm.toBench()
  assert.deepEqual(next.routes, ['/admin/bench'])
  const restored = setup(t, 'Bench', { session }).vm
  assert.equal(restored.result.value.answer, '原结果')
  assert.equal(restored.submitted.value.question, '原问题')
  assert.equal(restored.question.value, '新草稿')
  assert.equal(sessions.length, 1)
})

test('stopping the stream keeps late events out of the next attempt', t => {
  const sessions = []
  const { vm } = setup(t, 'Bench', { openStream: (_, handlers) => { sessions.push(handlers); return { close() {} } } })
  vm.run()
  vm.stop()
  vm.run()
  sessions[0].onResult({ answer: '过期结果' })
  sessions[0].onDone()
  assert.equal(vm.result.value, null)
  assert.equal(vm.running.value, true)
  sessions[1].onDone()
})

test('retrieval is explicit, validates Top-K, and shows the query that produced the result', async t => {
  const calls = []
  const { vm, mount } = setup(t, 'Retrieval', { api: { retrieval: async (...args) => { calls.push(args); return { hits: [] } } } })
  await mount()
  vm.query.value = '测试'
  for (const value of [2, 31, 3.5, '']) { vm.topK.value = value; await vm.run() }
  assert.deepEqual(calls, [])
  vm.topK.value = 10
  await vm.run()
  vm.query.value = '已修改'
  assert.deepEqual(calls, [['测试', 10]])
  assert.equal(vm.submitted.value.query, '测试')
  assert.equal(vm.changed.value, true)
})

test('review filters keep batch positions, include review flags, and reset on dataset change without launching anything', async t => {
  const { vm } = setup(t, 'Eval')
  vm.run.value = { id: 'prior', set_id: 'a', status: 'completed' }
  vm.rows.value = [
    { position: 1, id: 'A', ok: true, review_required: true },
    { position: 2, id: 'B', ok: false, question: '甲问题' },
    { position: 3, id: 'C', ok: null, question: '乙问题' }
  ]
  vm.filter.value = 'failed'
  assert.deepEqual(vm.visibleRows.value.map(r => r.position), [2])
  vm.filter.value = 'review'
  assert.deepEqual(vm.visibleRows.value.map(r => r.position), [1, 3])
  vm.rowQuery.value = '乙'
  assert.deepEqual(vm.visibleRows.value.map(r => r.position), [3])
  await vm.chooseSet({ id: 'b' })
  assert.equal(vm.selected.value, 'b')
  assert.equal(vm.run.value, null)
  assert.equal(vm.filter.value, 'all')
  assert.equal(vm.rowQuery.value, '')
  assert.equal(vm.tab.value, 1)
})
