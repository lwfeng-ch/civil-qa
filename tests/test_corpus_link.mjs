import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'

const requireWeb = createRequire(new URL('../web/package.json', import.meta.url))
const vue = requireWeb('vue')
const { parse, compileScript } = requireWeb('vue/compiler-sfc')
const { transformSync } = requireWeb('esbuild')
const flush = () => new Promise(resolve => setImmediate(resolve))
const read = path => readFileSync(new URL('../web/src/' + path, import.meta.url), 'utf8')

test('问答页的控制台入口按权限返回总览、菜单或我的账号', () => {
  const { workspaceEntry } = authTransport('/')
  const auth = { has: () => false, menus: { value: [] } }
  assert.equal(workspaceEntry(auth), '/account')
  auth.menus.value = [{ items: [{ path: '/obs/traces' }] }]
  assert.equal(workspaceEntry(auth), '/obs/traces')
  auth.menus.value = [{ items: [{ path: '//example.org' }] }]
  assert.equal(workspaceEntry(auth), '/account')
  auth.has = perm => perm === 'admin.dashboard'
  assert.equal(workspaceEntry(auth), '/admin/dashboard')
})

function authTransport(pathname) {
  const location = { pathname, hash: '#fragment', search: '?article=%23', replace(v) { this.target = v } }
  const module = {}
  const fetch = async () => new Response(JSON.stringify({ detail: '未登录' }), { status: 401 })
  new Function('module', 'require', 'location', 'fetch', transformSync(read('api.js'), { format: 'cjs' }).code)(
    module, () => ({}), location, fetch
  )
  return { ...module.exports, location }
}

test('探测未登录由路由守卫处理，已打开的受限页面过期时保留原站内位置', async () => {
  const { api, location } = authTransport('/admin/corpus')
  await assert.rejects(api.auth.me())
  assert.equal(location.target, undefined)
  await assert.rejects(api.articles({}))
  assert.equal(location.target, '/admin/login?next=' + encodeURIComponent('/admin/corpus?article=%23#fragment'))
  const publicPage = authTransport('/')
  await assert.rejects(publicPage.api.auth.me())
  assert.equal(publicPage.location.target, undefined)
})

test('保留完整法条深链，外部 URL、反斜线、控制字符和循环登录目标走站内兜底', () => {
  const { internalReturnPath } = authTransport('/')
  const valid = '/admin/corpus?article=' + encodeURIComponent('《消费者权益保护法》#第1条')
  assert.equal(internalReturnPath(valid), valid)
  for (const invalid of [null, ['x'], '//outside.test', 'https://outside.test', '/\\outside.test',
    '/admin/login?next=/admin/login', '/\n/outside.test', '/a/..//outside.test']) {
    assert.equal(internalReturnPath(invalid, '/admin/dashboard'), '/admin/dashboard')
  }
})

function corpus(t, article, articles = async () => ({ total: 0, items: [] })) {
  const descriptor = parse(read('views/Corpus.vue'), { filename: 'Corpus.vue' }).descriptor
  const source = compileScript(descriptor, { id: 'Corpus' }).content
  const route = vue.reactive({ path: '/admin/corpus', query: {}, hash: '' })
  const router = { replace({ query }) { route.query = query } }
  const imports = { vue, 'vue-router': { useRouter: () => router, useRoute: () => route },
    '../api': { api: { article, parts: async () => [], articles } } }
  const module = {}
  new Function('module', 'require', transformSync(source, { format: 'cjs' }).code)(module, k => imports[k])
  const renderer = vue.createRenderer({
    createElement: () => ({}), createComment: () => ({}), insert() {}, remove() {}, patchProp() {}, setElementText() {},
    parentNode: () => null, nextSibling: () => null
  })
  let state
  const app = renderer.createApp({ setup() {
    state = module.exports.default.setup({}, { expose() {} })
    return () => vue.h('div')
  } })
  app.mount({})
  t.after(() => app.unmount())
  state.detailEl.value = { open: false, showModal() { this.open = true }, close() { this.open = false },
    querySelector() { return null } }
  return { state, route }
}

test('同条号不同法名按完整 ID 查找，晚到结果不能替换当前详情，关闭保留其他查询', async t => {
  const first = '《民法典》#第1条', second = '《消费者权益保护法》#第1条'
  const pending = [], { state, route } = corpus(t, id => {
    const req = Promise.withResolvers()
    pending.push({ id, ...req })
    return req.promise
  })
  route.query = { article: first, filter: 'keep' }
  await flush()
  route.query.article = second
  await flush()
  assert.deepEqual(pending.map(r => r.id), [first, second])
  pending[1].resolve({ id: second })
  await flush()
  pending[0].resolve({ id: first })
  await flush()
  assert.equal(state.detail.value.id, second)
  state.closeDetail()
  await flush()
  assert.equal(state.detailId.value, '')
  assert.deepEqual(route.query, { filter: 'keep' })
})

test('异常或重复的 article 参数可回到列表，404 有明确提示', async t => {
  const queries = []
  const { state, route } = corpus(t, async id => { queries.push(id); throw Object.assign(new Error('missing'), { status: 404 }) })
  for (const invalid of ['第1条', null, ['《民法典》#第1条', 'x']]) {
    route.query = { article: invalid }
    await flush()
    assert.equal(state.invalidLink.value, true)
    assert.equal(state.detailId.value, '')
  }
  assert.deepEqual(queries, [])
  route.query = { article: '《民法典》#第9999条' }
  await flush()
  assert.equal(state.invalidLink.value, false)
  assert.match(state.detailErr.value, /未找到/)
  route.query = {}
  await flush()
  assert.equal(state.detailId.value, '')
})

test('后发查询先返回时，滞后的列表或异常不能覆盖结果', async t => {
  const queries = []
  const { state } = corpus(t, () => {}, () => {
    const req = Promise.withResolvers()
    queries.push(req)
    return req.promise
  })
  const middle = state.load()
  const latest = state.load()
  queries[0].resolve({ total: 30, items: [{ id: '旧结果' }] })
  await flush()
  assert.equal(state.loading.value, true)
  queries[2].resolve({ total: 1, items: [{ id: '正确结果' }] })
  await latest
  queries[1].reject(new Error('先前请求失败'))
  await middle
  assert.equal(state.data.value.items[0].id, '正确结果')
  assert.equal(state.err.value, '')
  assert.equal(state.loading.value, false)
})
