// Run the actual Vue setup functions against synthetic data and in-memory API stubs.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'

const requireWeb = createRequire(new URL('../web/package.json', import.meta.url))
const vue = requireWeb('vue')
const { compileScript, parse } = requireWeb('vue/compiler-sfc')
const { transformSync } = requireWeb('esbuild')
const view = name => readFileSync(new URL(`../web/src/views/${name}.vue`, import.meta.url), 'utf8')

async function setup(t, name, api, permissions, role = 'admin') {
  const { descriptor } = parse(view(name), { filename: name + '.vue' })
  const script = compileScript(descriptor, { id: name })
  const mounted = []
  const imports = {
    vue: { ...vue, onMounted: fn => mounted.push(fn), onUnmounted: fn => t.after(fn) },
    '../api': { api },
    '../useAuth': { useAuth: () => ({ user: vue.ref({ role }), has: name => permissions.includes(name) }) }
  }
  const module = {}
  new Function('module', 'require', transformSync(script.content, { format: 'cjs' }).code)(module, key => imports[key])
  const scope = vue.effectScope()
  const vm = scope.run(() => module.exports.default.setup({}, { expose() {} }))
  t.after(() => scope.stop())
  await Promise.all(mounted.map(fn => fn()))
  return vm
}

const config = async () => ({
  loop: { max_turns: 8, hidden: 11 },
  retrieval: { top_k: 10, vector_enabled: false },
  verify: { number_anchor: true }
})

test('read-only settings cannot call the write endpoint', async t => {
  let calls = 0
  const vm = await setup(t, 'Settings', { config, putConfig: () => calls++ }, ['admin.config.read'], 'auditor')
  assert.equal(vm.canWrite.value, false)
  vm.cfg.value.loop.max_turns = 5
  await vm.save()
  assert.equal(calls, 0)
})

test('undo spans sections, invalid numbers block writes, only edited visible fields are submitted', async t => {
  const calls = []
  const vm = await setup(t, 'Settings', {
    config, putConfig: async (patch, persist) => {
      calls.push([patch, persist])
      return { applied: patch, persisted: persist }
    }
  }, ['admin.config.read', 'admin.config.write'])
  const cfg = vm.cfg.value
  cfg.loop.max_turns = 5
  vm.section.value = 'verify'
  cfg.verify.number_anchor = false
  assert.equal(vm.changes.value.length, 2)
  vm.resetDraft()
  assert.deepEqual(cfg, await config())
  cfg.loop.hidden = 13
  for (const bad of ['', 2, 4.5, 31]) {
    cfg.retrieval.top_k = bad
    await vm.save()
  }
  assert.equal(calls.length, 0)
  cfg.retrieval.top_k = 8
  await vm.save()
  await vm.save()
  assert.deepEqual(calls, [[{ 'retrieval.top_k': 8 }, false]])
  assert.equal(vm.changes.value.length, 0)
  assert.match(vm.msg.value, /已应用 1 项/)
})

test('partial failure keeps the unacknowledged edit and identifies it', async t => {
  const vm = await setup(t, 'Settings', {
    config, putConfig: async () => ({ applied: { 'loop.max_turns': 4 }, rejected: ['verify.number_anchor'] })
  }, ['admin.config.read', 'admin.config.write'])
  vm.cfg.value.loop.max_turns = 4
  vm.cfg.value.verify.number_anchor = false
  await vm.save()
  await vue.nextTick()
  assert.match(vm.err.value, /数值锚定/)
  assert.equal(vm.changes.value.length, 1)
  vm.resetDraft()
  assert.equal(vm.cfg.value.loop.max_turns, 4)
  assert.equal(vm.cfg.value.verify.number_anchor, true)
})

const models = async () => ({
  presets: [], secret_store_available: false, server_key_base_url: '',
  current: { provider: 'openai', model: 'local-model', api_style: 'openai', base_url: 'https://example.invalid/v1',
    context_window: 8000, max_tokens: 512, server_key_set: false }
})

test('suggestions only edit the draft, custom IDs never submit a placeholder, apply never includes a key', async t => {
  const calls = []
  const vm = await setup(t, 'ModelSettings', {
    models, putConfig: async (patch, persist) => { calls.push([patch, persist]); return { applied: patch } }
  }, ['admin.models', 'admin.config.write'])
  assert.equal(vm.form.value.model, 'local-model')
  assert.equal(vm.selection.value, '__custom__')
  assert.equal(vm.canTest.value, false)
  assert.deepEqual(vm.extraModels.value.map(item => item.model), [
    'nvidia/nemotron-3.5-super-vl-120b-a12b', 'nvidia/nemotron-3-ultra-550b-a55b', 'nvidia/nemotron-3.5-lightning-30b-a3b'
  ])
  vm.selection.value = '__custom__'
  vm.onPresetChange()
  await vm.applyModel()
  for (const { model } of vm.extraModels.value) {
    vm.selection.value = model
    vm.onPresetChange()
    assert.equal(vm.form.value.model, model)
    assert.equal(vm.form.value.baseUrl, 'https://integrate.api.nvidia.com/v1')
  }
  assert.deepEqual(calls, [])
  await vm.applyModel()
  assert.equal(calls.length, 1)
  assert.equal(calls[0][1], false)
  assert.equal(calls[0][0]['llm.model'], vm.form.value.model)
  assert.equal(calls[0][0]['llm.base_url'], vm.form.value.baseUrl)
  assert.equal(Object.hasOwn(calls[0][0], 'llm.api_key'), false)
})

const primary = { provider: 'nvidia', model: 'a', base_url: 'https://first.invalid/v1', api_style: 'openai', context_window_max: 8000 }
const secondary = { provider: 'google', model: 'b', base_url: 'https://second.invalid/v1', api_style: 'gemini', context_window_max: 8000 }
async function modelPage(t, serverBase = primary.base_url + '/') {
  const probes = [], patches = []
  const vm = await setup(t, 'ModelSettings', {
    models: async () => ({
      presets: [primary, secondary], secret_store_available: true, server_key_base_url: serverBase,
      current: { ...primary, provider: 'openai', server_key_set: serverBase !== null, max_tokens: 512, context_window: 8000 }
    }),
    myKeys: async () => ({ keys: [{ ...primary, provider: 'openai' }] }),
    testModel: async request => { probes.push(request); return { model: request.model } },
    putConfig: async patch => { patches.push(patch); return { applied: patch } }
  }, ['admin.models', 'admin.config.write'])
  const select = model => { vm.selection.value = model; vm.onPresetChange() }
  return { vm, probes, patches, select }
}

test('same preset retains historical key metadata and sends one explicit endpoint to both operations', async t => {
  const { vm, probes, patches, select } = await modelPage(t)
  for (const choose of [() => {}, () => { select('b'); select('a') }]) {
    choose()
    assert.equal(vm.keyConfigured.value, true)
    assert.equal(vm.target.value.provider, 'nvidia')
    assert.equal(vm.canTest.value, true)
    await vm.testConnection()
    await vm.applyModel()
    assert.equal(probes.at(-1).use_server_key, true)
    assert.equal(probes.at(-1).base_url, primary.base_url)
    assert.equal(patches.at(-1)['llm.base_url'], probes.at(-1).base_url)
    assert.equal(patches.at(-1)['llm.api_style'], probes.at(-1).api_style)
  }
})

test('an address, path or protocol mismatch disables server key reuse and application', async t => {
  const { vm, probes, patches, select } = await modelPage(t)
  select('b')
  assert.equal(vm.serverKeyMismatch.value, true)
  await vm.testConnection()
  await vm.applyModel()
  assert.equal(probes.length, 0)
  assert.equal(patches.length, 0)
  vm.form.value.apiKey = 'synthetic'
  await vm.testConnection()
  assert.equal(probes.length, 1)
  assert.equal(probes[0].use_server_key, false)
  assert.equal(probes[0].base_url, secondary.base_url)
  await vm.applyModel()
  select('__custom__')
  assert.equal(vm.form.value.apiKey, '')
  vm.form.value.model = 'other'
  for (const [address, style] of [[primary.base_url + '/other', 'openai'], [primary.base_url, 'gemini']]) {
    vm.form.value.baseUrl = address
    vm.form.value.apiStyle = style
    assert.equal(vm.canTest.value, false)
    await vm.testConnection()
    await vm.applyModel()
  }
  assert.equal(probes.length, 1)
  assert.equal(patches.length, 0)
})

test('a missing binding fails closed, switching to another preset without a server key uses the new URL', async t => {
  const unbound = await modelPage(t, '')
  assert.equal(unbound.vm.serverKeyMismatch.value, true)
  assert.equal(unbound.vm.canTest.value, false)
  const { vm, probes, patches, select } = await modelPage(t, null)
  select('b')
  vm.form.value.apiKey = 'synthetic'
  await vm.testConnection()
  await vm.applyModel()
  assert.equal(probes[0].base_url, secondary.base_url)
  assert.equal(probes[0].use_server_key, false)
  assert.equal(patches[0]['llm.base_url'], secondary.base_url)
  assert.equal(patches[0]['llm.api_style'], secondary.api_style)
  assert.equal(Object.hasOwn(patches[0], 'llm.api_key'), false)
})

test('model permission alone cannot apply changes or request personal key metadata', async t => {
  const calls = []
  const vm = await setup(t, 'ModelSettings', {
    models: async () => ({ ...await models(), secret_store_available: true }),
    myKeys: async () => { calls.push('metadata'); return { keys: [] } },
    putConfig: async () => { calls.push('config'); return { applied: {} } }
  }, ['admin.models'], 'custom')
  await vm.applyModel()
  assert.equal(vm.canApply.value, false)
  assert.equal(vm.canManageKeys.value, false)
  assert.deepEqual(calls, [])
})

test('user and audit filters have associated labels', () => {
  for (const [name, id] of [['Users', 'users-query'], ['Audit', 'audit-query'], ['Audit', 'audit-actor']]) {
    assert.match(view(name), new RegExp(`<label [^>]*for="${id}"`))
    assert.match(view(name), new RegExp(`<input [^>]*id="${id}"`))
  }
})
