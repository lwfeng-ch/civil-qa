import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import * as helpers from '../web/src/feedbackState.mjs'
import * as evalState from '../web/src/evalState.mjs'
import { regressionBody, feedbackReason, filterFeedback, resolveEvalLink } from '../web/src/feedbackState.mjs'

const form = {
  question: ' 已脱敏的咨询问题 ', category: 'single', standard_answer: '独立标注的标准答案',
  key_points: ' 事实依据\n适用条件 ', references: '《示例法》#第2条、 《示例法》#第2条\n《示例法》#第8条',
  confirmed: true
}

test('regression body excludes answer and identity and requires deliberate confirmation', () => {
  const result = regressionBody({ ...form, session_id: 'not sent', answer: '本次错误答复' }, 3)
  assert.deepEqual(result, {
    question: '已脱敏的咨询问题', category: 'single', standard_answer: '独立标注的标准答案',
    key_points: '事实依据\n适用条件', confirmed: true, revision: 3,
    gold_articles: ['《示例法》#第2条', '《示例法》#第8条']
  })
  assert.throws(() => regressionBody({ ...form, confirmed: false }, 3), /脱敏/)
  assert.throws(() => regressionBody({ ...form, standard_answer: '  ' }, 3), /标准回答/)
  assert.throws(() => regressionBody({ ...form, references: '第2条' }, 3), /标准条号/)
  assert.throws(() => regressionBody({ ...form, references: '《示例法》#第0条' }, 3), /标准条号/)
})

test('multi-turn examples require consecutive numbering, refusal allows no references', () => {
  assert.throws(() => regressionBody({ ...form, category: 'multi' }, 2), /多轮/)
  assert.throws(() => regressionBody({ ...form, category: 'multi', question: '第1轮：甲｜第3轮：乙' }, 2), /多轮/)
  const q = '第1轮：条件｜第2轮：变动'
  assert.equal(regressionBody({ ...form, category: 'multi', question: q }, 2).question, q)
  assert.deepEqual(regressionBody({ ...form, category: 'refuse', references: '' }, 2).gold_articles, [])
})

test('local search matches Chinese feedback reasons, question, note and feedback ID', () => {
  const rows = [{ id: 22, rating: -1, question: '甲的问题', reason: 'wrong_article' },
                { id: 33, rating: 1, review_note: '处理记录' }]
  assert.deepEqual(filterFeedback(rows, '引用不准'), rows.slice(0, 1))
  assert.deepEqual(filterFeedback(rows, ' 甲 '), rows.slice(0, 1))
  assert.deepEqual(filterFeedback(rows, '33'), rows.slice(1))
  assert.deepEqual(filterFeedback(rows, '处理记录'), rows.slice(1))
  assert.equal(feedbackReason(rows[1]), '有帮助')
})

test('evaluation links bind the exact set version and current account run', () => {
  const sets = [{id: 'builtin', version: 's'}, {id: 'd1', version: 'v1'}]
  const history = [{id: 'r1', set_id: 'd1', version: 'v1'}]
  const data = {set: 'd1', version: 'v1', feedback: '4'}
  assert.deepEqual(resolveEvalLink(data, sets, history), {set: 'd1', run: null})
  assert.deepEqual(resolveEvalLink({...data, run: 'r1'}, sets, history), {set: 'd1', run: 'r1'})
  assert.equal(resolveEvalLink({}, sets, history), null)
  assert.throws(() => resolveEvalLink({...data, version: 'v2'}, sets, history), /版本/)
  assert.throws(() => resolveEvalLink({...data, set: 'gone'}, sets, history), /测试集/)
  assert.throws(() => resolveEvalLink({...data, run: 'foreign'}, sets, history), /批次/)
  assert.throws(() => resolveEvalLink({...data, run: 'r1'}, sets, [{id:'r1',set_id:'other'}]), /批次/)
  assert.throws(() => resolveEvalLink({...data, set: ['d1']}, sets, history), /测试集/)
  assert.deepEqual(resolveEvalLink({...data, run: 'r1'}, [], history), {set: '', run: 'r1'})
})

// Exercise Vue's actual setup functions. Host rendering, routing and HTTP stay isolated.
const requireWeb = createRequire(new URL('../web/package.json', import.meta.url))
const vue = requireWeb('vue')
const { parse, compileScript } = requireWeb('vue/compiler-sfc')
const { renderToString } = requireWeb('@vue/server-renderer')
const { transformSync } = requireWeb('esbuild')
async function setup(component, api, props = {}, route = {query: {}}) {
  const filename = component + '.vue'
  const source = readFileSync(new URL('../web/src/' + filename, import.meta.url), 'utf8')
  const { descriptor } = parse(source, { filename })
  const script = compileScript(descriptor, { id: component })
  const module = {}, emitted = [], routes = []
  const imports = {
    vue, '../api': { api, evaluation: api }, '../evalState.mjs': evalState, '../feedbackState.mjs': helpers,
    '../useAuth': { useAuth: () => ({ has: p => p === 'admin.eval' }) },
    'vue-router': { useRoute: () => route, useRouter: () => ({ replace: r => routes.push(r) }) }
  }
  new Function('module', 'require', transformSync(script.content, {format: 'cjs'}).code)(module, k => imports[k])
  let state
  await renderToString(vue.createSSRApp({
    setup() {
      state = module.exports.default.setup(props, { expose() {}, emit(...args) { emitted.push(args) } })
      return () => vue.h('div')
    }
  }))
  return {state, emitted, routes}
}

test('stale list results cannot replace a newer selection and a stale revision cannot be resubmitted', async () => {
  let release
  const old = new Promise(resolve => { release = resolve })
  const submitted = []
  const {state: s} = await setup('views/Feedback', {
    feedbackList: state => state === 'accepted' ? old : {items:[{id:9, revision:2, status:'open'}], total:1},
    reviewFeedback: (id, body) => {
      submitted.push({id, body})
      throw Object.assign(new Error('changed'), {status:409})
    }
  })
  const pending = s.load('accepted')
  await s.load('open')
  release({items:[{id:10, revision:4, status:'accepted'}], total:1})
  await pending
  assert.equal(s.current.value.id,9)
  assert.equal(s.canMonitor.value,false)
  s.note.value = ' 核实后处理 '
  await s.review('accepted')
  await s.review('rejected')
  assert.deepEqual(submitted, [{id:9,body:{status:'accepted',revision:2,review_note:'核实后处理'}}])
  assert.equal(s.stale.value,true)
  assert.equal(s.note.value,' 核实后处理 ')
})

test('creating a regression requires author labels and never starts a run by itself', async () => {
  const submitted = []
  const {state: s, emitted} = await setup('components/EvalRegression', {
    feedbackRegression: async (id, body) => {
      submitted.push({id, body})
      return {set_id:'new',version:'v',created:true}
    }
  }, {item:{id:2,revision:4,question:'问题',answer:'错误答复'}})
  assert.equal(s.draft.standard_answer,'')
  assert.equal(s.draft.references,'')
  await s.save()
  assert.equal(submitted.length,0)
  Object.assign(s.draft,form)
  await s.save()
  assert.deepEqual(submitted,[{id:2,body:regressionBody(form,4)}])
  assert.deepEqual(emitted.at(-2), ['created',{set_id:'new',version:'v',created:true}])
})

test('a feedback link opens the right version without selecting unrelated history or posting', async () => {
  const {state:s} = await setup('views/Eval', {}, {}, {query:{set:'d',version:'v',feedback:'7'}})
  s.sets.value = [{id:'builtin'}, {id:'d', version:'v'}]
  s.history.value = [{id:'old', set_id:'builtin'}]
  await s.syncLocation()
  assert.equal(s.selected.value,'d')
  assert.equal(s.tab.value,1)
  assert.equal(s.run.value,null)
  assert.equal(s.error.value,'')
})
