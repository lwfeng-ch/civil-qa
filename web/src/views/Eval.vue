<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useAuth } from '../useAuth'
import { resolveEvalLink } from '../feedbackState.mjs'
import { evaluation as api } from '../api'
import { categoryLabel, codeLabel, mergeRows, modes, percentage, runLabel } from '../evalState.mjs'
import EvalDataset from '../components/EvalDataset.vue'
import EvalProcess from '../components/EvalProcess.vue'
import EvalCharts from '../components/EvalCharts.vue'
import EvalReports from '../components/EvalReports.vue'

const tabs = ['测试集', '跑批监控', '可视化面板', '历史与报告']
const route = useRoute()
const auth = useAuth()
const feedbackId = computed(() => auth.has('admin.feedback') && typeof route.query.feedback === 'string' &&
  /^[1-9]\d*$/.test(route.query.feedback) ? route.query.feedback : '')
const tab = ref(0), sets = ref([]), history = ref([]), selected = ref('builtin'), mode = ref('auto')
const run = ref(null), rows = ref([]), summary = ref({}), trend = ref([]), position = ref(null)
const busy = ref(false), waiting = ref(false), loading = ref(true), error = ref(''), note = ref(''), link = ref('')
const activeId = ref(null), reconnecting = ref(false)
const source = computed(() => sets.value.find(x => x.id === selected.value))
const active = computed(() => ['running', 'stopping'].includes(run.value?.status))
const resumable = computed(() => ['stopped', 'interrupted'].includes(run.value?.status))
const progress = computed(() => run.value?.total ? run.value.done / run.value.total : 0)
const filter = ref('all')
const rowQuery = ref('')
const activeSet = computed(() => active.value ? run.value.set_id :
  history.value.find(item => item.id === activeId.value)?.set_id || '')
const filters = [
  { key: 'all', label: '全部', matches: () => true },
  { key: 'failed', label: '不合格', matches: r => r.ok === false },
  { key: 'review', label: '待核或需复核', matches: r => r.ok === null || r.review_required === true },
  { key: 'stripped', label: '剔除引用', matches: r => r.stripped_count > 0 }
]
const searched = computed(() => {
  const term = rowQuery.value.trim().toLowerCase()
  return term ? rows.value.filter(r => [r.id, r.question].some(value =>
    String(value || '').toLowerCase().includes(term))) : rows.value
})
const filterCounts = computed(() => filters.map(f => ({
  ...f, count: searched.value.filter(f.matches).length
})))
const visibleRows = computed(() => searched.value.filter(filters.find(f => f.key === filter.value).matches))
const rowIndex = computed(() => visibleRows.value.findIndex(row => row.position === position.value))

function resetFilter() {
  filter.value = 'all'
  rowQuery.value = ''
}

async function chooseSet(set) {
  if (waiting.value) return
  if (busy.value || active.value) {
    if (activeSet.value === set.id && activeId.value) await selectRun(activeId.value, 1)
    return
  }
  selected.value = set.id
  // 仅准备下一批，不把上一个题集的指标留在新设置下方。
  await selectRun(null, 1)
}
const cards = computed(() => {
  const s = summary.value, n = s.n || 0, d = s.denominators || {}
  return [ ['验收通过率', percentage(s.completion_rate), n], ['综合合格率', percentage(s.overall_ok_rate), s.n_ok_rate_denominator],
    ['引用准确度', percentage(s.citation_precision), d.precision], ['引用覆盖度', percentage(s.citation_recall), d.recall],
    ['要点覆盖率', percentage(s.key_point_rate), d.key_point_rate], ['待人工核', s.n_ok_needs_review ?? '—', n] ]
})
let stream, timer, generation = 0, startId, lastIntent, disposed = false
async function all(endpoint) {
  const list = []
  do {
    const data = await api.get(`${endpoint}?offset=${list.length}&limit=100`)
    list.push(...data.items)
    if (endpoint === 'runs' && !disposed) { busy.value = data.busy; activeId.value = data.active_id }
    if (!data.items.length || list.length >= data.total) break
  } while (!disposed)
  return list
}
async function refreshSets() {
  try {
    sets.value = await all('sets')
    if (!source.value) selected.value = sets.value[0]?.id || ''
  } catch (e) { error.value = e.message }
}
async function refresh() {
  try { history.value = await all('runs') } catch (e) { error.value = e.message }
}
function disconnect() {
  clearTimeout(timer)
  stream?.close()
  stream = null
}
function schedule(id, g) {
  if (disposed || g !== generation) return
  disconnect()
  reconnecting.value = true
  link.value = '连接中断，正在重新同步…'
  timer = setTimeout(() => load(id, g), 2000)
}
function subscribe(id, g) {
  const connection = api.stream(id, rows.value.length)
  stream = connection
  const valid = () => stream === connection && generation === g && !disposed
  connection.onopen = () => { if (valid()) { link.value = '实时连接'; reconnecting.value = false } }
  connection.onerror = () => { if (valid()) schedule(id, g) }
  connection.addEventListener('state', e => {
    if (valid()) run.value = JSON.parse(e.data).run
  })
  connection.addEventListener('row', e => {
    if (!valid()) return
    const data = JSON.parse(e.data)
    if (data.run_id !== id || data.row.position <= rows.value.length) return
    const next = mergeRows(rows.value, [data.row])
    if (!next) return schedule(id, g)
    rows.value = next
    summary.value = data.summary
    run.value.done = data.summary.n
  })
  connection.addEventListener('end', () => {
    if (!valid()) return
    disconnect()
    load(id, g)
  })
}
async function load(id, g) {
  try {
    const data = await api.get(`runs/${id}?after=${rows.value.length}`)
    if (g !== generation || disposed) return
    const next = mergeRows(rows.value, data.rows)
    if (!next) { rows.value = []; schedule(id, g); return }
    rows.value = next
    summary.value = data.summary
    run.value = data.run
    trend.value = data.trend
    link.value = ''; reconnecting.value = false
    if (active.value) {
      busy.value = true; activeId.value = id
      selected.value = run.value.set_id; mode.value = run.value.mode
      subscribe(id, g)
    } else {
      note.value = run.value.report_ready ? '报告已就绪。' : '已保存进度，可以续跑。'
      await refresh()
    }
  } catch (e) {
    if (g !== generation) return
    if (e.status && e.status < 500) { error.value = e.message; link.value = ''; return }
    schedule(id, g)
  }
}
async function selectRun(id, index = tab.value) {
  disconnect()
  reconnecting.value = false
  link.value = ''
  tab.value = index
  const g = ++generation
  resetFilter()
  position.value = run.value = null
  error.value = note.value = ''
  summary.value = {}; rows.value = []; trend.value = []
  if (!id) return
  link.value = '正在同步…'
  await load(id, g)
}
async function control(action, target = run.value) {
  if (waiting.value || (action === 'start' && (busy.value || active.value || !source.value?.count))) return
  waiting.value = true; error.value = note.value = ''
  try {
    let result
    if (action === 'start') {
      const intent = `${selected.value}:${source.value.version}:${mode.value}`
      if (!startId || intent !== lastIntent) startId = crypto.randomUUID()
      lastIntent = intent
      result = await api.post('runs', { set_id: selected.value, version: source.value.version, mode: mode.value, request_id: startId })
      startId = null
    } else {
      result = await api.post(`runs/${target.id}/${action}`, { attempt: target.attempt })
    }
    await selectRun(result.id, 1)
    await refresh()
  } catch (e) { error.value = e.message; await refresh() }
  finally { waiting.value = false }
}
function switchTab(index) {
  tab.value = index
  if (index === 3 || index === 1) refresh()
}
async function syncLocation() {
  if (disposed) return
  try {
    const target = resolveEvalLink(route.query, sets.value, history.value)
    if (target) {
      selected.value = target.set
      await selectRun(target.run, 1)
    } else if (history.value.length) {
      await selectRun(activeId.value || history.value[0].id, activeId.value ? 1 : 0)
    }
  } catch (e) {
    await selectRun(null, 0)
    selected.value = ''
    error.value = e.message
  }
}
watch(() => route.fullPath, () => { if (!loading.value) syncLocation() })
onMounted(async () => {
  await Promise.all([refresh(), refreshSets()])
  if (!error.value) await syncLocation()
  loading.value = false
})
onBeforeUnmount(() => { disposed = true; generation++; disconnect() })
</script>

<template>
  <div class="eval-workbench">
    <div v-if="feedbackId" class="ev-origin">
      <router-link :to="{ path: '/admin/feedback', query: { feedback: feedbackId } }">← 返回反馈 #{{ feedbackId }}</router-link>
      <span v-if="source && selected === route.query.set">已选回归题集　{{ source.name }}</span>
    </div>
    <nav aria-label="质量评测" class="ev-tabs">
      <button v-for="(name,i) in tabs" :key="name" :aria-pressed="tab === i" @click="switchTab(i)">{{ name }}</button>
    </nav>
    <p v-if="error" role="alert" class="ev-error">{{ error }}</p>
    <p v-if="loading" role="status">正在读取测试集与历史批次…</p>
    <template v-else>
      <p v-if="busy && !activeId" role="status">评测服务忙碌，请稍后刷新。<button class="btn" @click="refresh">刷新</button></p>
      <p v-else-if="activeId && run?.id !== activeId"><button class="btn" @click="selectRun(activeId,1)">回到正在运行的批次</button></p>
      <EvalDataset v-if="tab === 0" :sets="sets" :active-set="activeSet" :locked="active || busy || waiting" @refresh="refreshSets" @choose="chooseSet" />
      <details v-if="tab === 1 && !active && sets.length" class="ev-panel ev-new" :open="!run">
        <summary>新建批次</summary>
        <div class="ev-line">
          <label>测试集<select class="select" :value="selected" :disabled="waiting || busy" @change="chooseSet({id: $event.target.value})">
            <option v-if="!source" value="" disabled>选择测试集</option>
            <option v-for="s in sets" :key="s.id" :value="s.id">{{ s.name }} · {{ s.count }} 题</option>
          </select></label>
          <label>评测方式<select class="select" v-model="mode" :disabled="waiting || busy">
            <option v-for="m in modes" :key="m[0]" :value="m[0]">{{ m[1] }}</option>
          </select></label>
          <button class="btn primary" :disabled="waiting || busy || !source?.count" @click="control('start')">
            {{ waiting ? '处理中…' : '开始跑批' }}
          </button>
        </div>
        <p class="ev-hint">{{ modes.find(m => m[0] === mode)?.[2] }}</p>
      </details>
      <section v-else-if="tab === 1 && !active && !sets.length && !error" class="ev-panel">
        暂无可用测试集。<button class="btn" @click="switchTab(0)">导入测试集</button>
      </section>
      <section v-if="tab > 0 && (run || link || (tab !== 3 && history.length))" class="ev-panel">
        <div class="ev-line">
          <label v-if="history.length && tab !== 3">查看批次<select class="select" :value="run?.id || ''" :disabled="waiting" @change="selectRun($event.target.value)">
            <option v-if="!run" disabled value="">选择已保存的批次</option>
            <option v-for="item in history" :key="item.id" :value="item.id">{{ item.set_name }} · {{ new Date(item.started_at*1000).toLocaleString() }} · {{ item.id.slice(0,8) }}</option>
          </select></label>
          <span v-if="link" role="status">{{ link }}</span><span v-else-if="note" role="status">{{ note }}</span>
          <button v-if="active && tab === 1" class="btn" :disabled="waiting || run.status !== 'running'" @click="control('stop')">
            {{ run.status === 'stopping' ? '正在中止…' : '中止' }}
          </button>
          <button v-if="resumable && tab === 1" class="btn" :disabled="busy || waiting" @click="control('resume')">
            {{ run.done === run.total ? '补生成报告' : '续跑未完成题' }}
          </button>
          <a v-if="rows.length" class="btn" :href="api.download(run.id,'json')" download>导出 JSON</a>
        </div>
        <p v-if="active && tab === 1" class="ev-hint">中止将在当前题的全部追问完成后生效。</p>
        <template v-if="run">
          <p><strong>{{ runLabel(run.status) }}</strong>　{{ run.set_name }} · {{ run.mode }} · {{ run.driver === 'fake' ? '演示' : '真实' }} / {{ run.model }} · {{ run.elapsed_s.toFixed(1) }} 秒</p>
          <div class="ev-line"><progress :value="progress" max="1" aria-label="跑批进度"/><span>{{ run.done }} / {{ run.total }} 题　{{ percentage(progress) }}</span></div>
          <p v-if="run.current">正在执行 {{ run.current.id }}　{{ run.current.question }}</p>
          <p v-if="run.error_code" class="ev-error">{{ run.error_code === 'profile_changed' ? '执行配置发生变化，请恢复原配置后续跑。' : run.done === run.total ? '题目已保存，请补生成报告。' : '批次中断，可从未完成的题目续跑。' }}（{{ run.error_code }}）</p>
          <p v-if="tab !== 3" class="ev-hint">验收通过仅表示满足系统验收条件，不能证明法律结论正确。综合合格率排除待人工核的题。</p>
        </template>
      </section>
      <section v-else-if="tab === 2 && !error" class="ev-panel">
        暂无批次数据。<button class="btn" @click="switchTab(0)">选择测试集</button>
      </section>
      <template v-if="tab === 1 && run">
        <div class="ev-stats"><div v-for="card in cards" :key="card[0]" class="ev-panel"><small>{{ card[0] }}</small><strong>{{ card[1] }}</strong><small>样本 {{ card[2] ?? 0 }} 题</small></div></div>
        <section class="ev-panel">
          <div class="ev-header">
            <h3>逐题结果</h3>
            <input v-if="rows.length" v-model="rowQuery" type="search" class="input"
              aria-label="搜索题号或问题" placeholder="搜索题号或问题" />
          </div>
          <p v-if="!rows.length">{{ active ? '正在等待首题结果。' : '此批次还没有逐题结果。' }}</p>
          <template v-else>
            <div class="ev-filters" role="group" aria-label="筛选逐题结果">
              <button v-for="item in filterCounts" :key="item.key" type="button" class="btn sm"
                :aria-pressed="filter === item.key" @click="filter = item.key">
                {{ item.label }} {{ item.count }}
              </button>
            </div>
            <p v-if="!visibleRows.length" role="status">
              没有符合条件的题目。<button class="btn sm" @click="resetFilter">清空筛选</button>
            </p>
            <ol v-else class="ev-results">
              <li v-for="r in visibleRows" :key="r.position">
                <div class="ev-question">
                  <strong>{{ r.id }}　{{ r.question }}</strong>
                  <small>{{ categoryLabel(r.category, r.multi) }} · {{ r.rounds }} 轮 · 引用准确 / 覆盖 {{ percentage(r.precision) }} / {{ percentage(r.recall) }}</small>
                </div>
                <div class="ev-judgment">
                  <span class="tag" :class="r.ok == null ? 'warn' : r.ok ? 'ok' : 'bad'">
                    {{ r.ok == null ? '待人工核' : r.ok ? '合格' : '不合格' }}
                  </span>
                  <small :title="r.status">{{ codeLabel(r.status) }}</small>
                  <small v-if="r.review_required">需复核</small>
                  <small v-if="r.stripped_count">剔除 {{ r.stripped_count }} 处引用</small>
                </div>
                <button class="btn sm" :aria-label="'查看过程，' + r.id" @click="position = r.position">查看过程</button>
              </li>
            </ol>
          </template>
        </section>
        <EvalProcess v-if="position" :id="run.id" :position="position"
          :previous="visibleRows[rowIndex - 1]?.position" :next="visibleRows[rowIndex + 1]?.position"
          @change="position = $event" @close="position = null" />
      </template>
      <EvalCharts v-if="tab === 2 && run" :run="run" :summary="summary" :trend="trend" :rows="rows" @select="selectRun($event,2)" />
      <EvalReports v-if="tab === 3" :run="run" :history="history" :busy="busy || waiting" @select="selectRun" @resume="control('resume',$event)" @refresh="refresh" />
    </template>
  </div>
</template>

<style>
.eval-workbench .ev-new > summary { cursor: pointer; font-weight: 600; color: var(--accent); }
.eval-workbench .ev-new[open] > summary { margin-block-end: 16px; }
.eval-workbench { display:grid; gap:16px; grid-template-columns:minmax(0,1fr); color:var(--text); line-height:1.6; font-size:14px; --ev-series:var(--accent) }
.eval-workbench .ev-origin { display:flex; align-items:center; gap:8px 18px; flex-wrap:wrap; font-size:14px; overflow-wrap:anywhere }
.eval-workbench .ev-origin a { color:var(--accent); font-weight:600 }
.eval-workbench .ev-tabs { display:flex; gap:1.3rem; overflow:auto; border-bottom:1px solid var(--line) }
.eval-workbench .ev-tabs button { background:none; border:0; cursor:pointer; border-bottom:3px solid transparent; color:var(--muted); padding:10px 2px; white-space:nowrap; font:inherit }
.eval-workbench .ev-tabs [aria-pressed=true] { border-color:var(--accent); color:var(--text); font-weight:600 }
.eval-workbench .ev-panel,.eval-workbench dialog { min-width:0; padding:20px; border:0; border-radius:var(--radius-lg); background:var(--panel); color:var(--text); overflow-wrap:anywhere }
.eval-workbench h3,.eval-workbench h4 { margin:0 0 10px; font-weight:500; font-size:18px }
.eval-workbench .ev-line { display:flex; flex-wrap:wrap; align-items:flex-end; gap:10px; margin:8px 0 }
.eval-workbench .ev-line :is(.select,.btn) { min-height:38px }
.eval-workbench .ev-upload { display:grid; gap:8px; padding:18px; margin:16px 0; border:1px dashed var(--muted); background:var(--bg); border-radius:12px }
.eval-workbench .ev-upload input { min-width:0; width:100%; font:inherit; color:var(--text) }
.eval-workbench .ev-upload input::file-selector-button { padding:9px 16px; margin-right:12px; border:1px solid var(--accent); border-radius:8px; background:var(--panel); color:var(--text); font:inherit; cursor:pointer }
.eval-workbench .ev-upload:focus-within { outline:2px solid var(--accent) }
.eval-workbench .ev-line>label { display:grid; gap:6px; min-width:0; max-width:100% }
.eval-workbench .select { max-width:100% }
.eval-workbench .ev-hint,.eval-workbench small { font-size:13px; color:var(--muted) }
.eval-workbench p { margin:10px 0 }
.eval-workbench .ev-error { color:var(--bad); font-weight:600 }
.eval-workbench .ev-issues { max-height:14rem; overflow:auto; padding-left:1.5rem }
.eval-workbench .ev-scroll { overflow:auto; margin:10px 0 }
.eval-workbench table { width:100%; border-collapse:collapse; font-size:13px; font-variant-numeric:tabular-nums }
.eval-workbench td,.eval-workbench th { padding:10px; text-align:left; border-bottom:1px solid var(--line); white-space:nowrap }
.eval-workbench th { color:var(--muted) }
.eval-workbench .ev-clip { max-width:28ch; overflow:hidden; text-overflow:ellipsis }
.eval-workbench .ev-stats { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(135px,100%),1fr)); background:var(--panel); border-radius:var(--radius-lg); gap:4px; padding:8px }
.eval-workbench .ev-stats .ev-panel { padding:12px }
.eval-workbench .ev-stats strong { display:block; font-size:24px; margin:4px 0; font-variant-numeric:tabular-nums }
.eval-workbench progress { width:min(65%,720px); height:12px; accent-color:var(--ev-series) }
.eval-workbench dialog { width:min(760px,96vw); max-height:90dvh; margin:auto; overflow:auto }
.eval-workbench dialog::backdrop { background:var(--mask) }
.eval-workbench .ev-drawer { margin:0 0 0 auto; max-height:100dvh; height:100dvh; border-radius:12px 0 0 12px }
.eval-workbench .ev-text { white-space:pre-wrap; overflow-wrap:anywhere; font:inherit }
.eval-workbench .ev-timeline { border-left:2px solid var(--line); margin:18px; padding-left:24px }
.eval-workbench .ev-timeline li { margin:12px 0 }
.eval-workbench summary { cursor:pointer; padding:8px 0 }
.eval-workbench :focus-visible { outline:2px solid var(--accent); outline-offset:2px }
.ev-header { display:flex; flex-wrap:wrap; align-items:center; gap:10px; justify-content:space-between }
.ev-header .input { max-width:280px }
.ev-header h3 { margin:0 }
.ev-filters { display:flex; flex-wrap:wrap; gap:8px; margin:16px 0 }
.ev-filters .btn[aria-pressed="true"] { background:var(--accent-soft); color:var(--accent-on-soft); border-color:transparent; font-weight:600 }
.ev-results { list-style:none }
.ev-results li { display:grid; grid-template-columns:minmax(0,1fr) minmax(160px,25%) auto; align-items:center; gap:12px 20px; padding:16px 0; border-top:1px solid var(--line-soft) }
.ev-question strong { display:block; font-size:15px; font-weight:500; margin-bottom:4px; white-space:pre-wrap }
.ev-judgment { display:flex; align-items:center; flex-wrap:wrap; gap:4px 8px }
@media (max-width:720px) {
  .eval-workbench .ev-stats { grid-template-columns:repeat(2,minmax(0,1fr)) }
  .eval-workbench .ev-panel { padding:14px }
  .eval-workbench .ev-line>label { width:100% }
  .eval-workbench .ev-tabs { gap:0; justify-content:space-between; font-size:13px }
  .ev-results li { grid-template-columns:minmax(0,1fr) auto; gap:8px }
  .ev-question { grid-column:1 / -1 }
  .ev-header .input { max-width:none; font-size:16px }
  .ev-filters .btn { min-height:38px }
}
</style>
