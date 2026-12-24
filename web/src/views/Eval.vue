<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { evaluation as api } from '../api'
import { categoryLabel, codeLabel, mergeRows, modes, percentage, runLabel } from '../evalState.mjs'
import EvalDataset from '../components/EvalDataset.vue'
import EvalProcess from '../components/EvalProcess.vue'
import EvalCharts from '../components/EvalCharts.vue'
import EvalReports from '../components/EvalReports.vue'

const tabs = ['测试集', '跑批监控', '可视化面板', '历史与报告']
const tab = ref(0), sets = ref([]), history = ref([]), selected = ref('builtin'), mode = ref('auto')
const run = ref(null), rows = ref([]), summary = ref({}), trend = ref([]), position = ref(null)
const busy = ref(false), waiting = ref(false), loading = ref(true), error = ref(''), note = ref(''), link = ref('')
const activeId = ref(null), reconnecting = ref(false)
const source = computed(() => sets.value.find(x => x.id === selected.value))
const active = computed(() => ['running', 'stopping'].includes(run.value?.status))
const resumable = computed(() => ['stopped', 'interrupted'].includes(run.value?.status))
const progress = computed(() => run.value?.total ? run.value.done / run.value.total : 0)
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
  tab.value = index
  const g = ++generation
  position.value = run.value = null
  error.value = note.value = ''
  summary.value = {}; rows.value = []; trend.value = []
  if (!id) return
  link.value = '正在同步…'
  await load(id, g)
}
async function control(action, target = run.value) {
  if (waiting.value) return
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
onMounted(async () => {
  await Promise.all([refresh(), refreshSets()])
  if (!disposed && history.value.length) await selectRun(activeId.value || history.value[0].id, activeId.value ? 1 : 0)
  loading.value = false
})
onBeforeUnmount(() => { disposed = true; generation++; disconnect() })
</script>

<template>
  <div class="eval-workbench">
    <nav aria-label="质量评测" class="ev-tabs">
      <button v-for="(name,i) in tabs" :key="name" :aria-pressed="tab === i" @click="switchTab(i)">{{ name }}</button>
    </nav>
    <p v-if="error" role="alert" class="ev-error">{{ error }}</p>
    <p v-if="loading" role="status">正在读取测试集与历史批次…</p>
    <template v-else>
      <p v-if="busy && !activeId" role="status">评测服务忙碌，请稍后刷新。<button class="btn" @click="refresh">刷新</button></p>
      <p v-else-if="activeId && run?.id !== activeId"><button class="btn" @click="selectRun(activeId,1)">回到正在运行的批次</button></p>
      <EvalDataset v-if="tab === 0" :sets="sets" :active-set="active ? run.set_id : ''" @refresh="refreshSets" @choose="s => { selected = s.id; switchTab(1) }" />
      <template v-if="tab === 1">
        <section class="ev-panel">
          <div class="ev-line">
            <label>测试集<select class="select" v-model="selected" :disabled="active || waiting"><option v-for="s in sets" :key="s.id" :value="s.id">{{ s.name }} · {{ s.count }} 题</option></select></label>
            <label>评测方式<select class="select" v-model="mode" :disabled="active || waiting"><option v-for="m in modes" :key="m[0]" :value="m[0]">{{ m[1] }}</option></select></label>
            <button class="btn primary" :disabled="waiting || busy || active || !source?.count" @click="control('start')">开始跑批</button>
            <button class="btn" :disabled="waiting || run?.status !== 'running'" @click="control('stop')">中止</button>
            <button v-if="resumable" class="btn" :disabled="busy || waiting" @click="control('resume')">{{ run.done === run.total ? '补生成报告' : '续跑未完成题' }}</button>
          </div>
          <p class="ev-hint">{{ modes.find(m => m[0] === mode)?.[2] }}　中止将在当前题的全部追问完成后生效。</p>
        </section>
      </template>
      <section v-if="tab > 0" class="ev-panel">
        <div class="ev-line">
          <label>查看批次<select class="select" :value="run?.id || ''" @change="selectRun($event.target.value)">
            <option v-if="!run" disabled value="">选择批次</option>
            <option v-for="item in history" :key="item.id" :value="item.id">{{ item.set_name }} · {{ new Date(item.started_at*1000).toLocaleString() }} · {{ item.id.slice(0,8) }}</option>
          </select></label>
          <span v-if="link" role="status">{{ link }}</span><span v-else-if="note" role="status">{{ note }}</span>
          <a v-if="rows.length" class="btn" :href="api.download(run.id,'json')" download>导出 JSON</a>
        </div>
        <template v-if="run">
          <p><strong>{{ runLabel(run.status) }}</strong>　{{ run.set_name }} · {{ run.mode }} · {{ run.driver === 'fake' ? '演示' : '真实' }} / {{ run.model }} · {{ run.elapsed_s.toFixed(1) }} 秒</p>
          <div class="ev-line"><progress :value="progress" max="1" aria-label="跑批进度"/><span>{{ run.done }} / {{ run.total }} 题　{{ percentage(progress) }}</span></div>
          <p v-if="run.current">正在执行 {{ run.current.id }}　{{ run.current.question }}</p>
          <p v-if="run.error_code" class="ev-error">{{ run.error_code === 'profile_changed' ? '执行配置发生变化，请恢复原配置后续跑。' : run.done === run.total ? '题目已保存，请补生成报告。' : '批次中断，可从未完成的题目续跑。' }}（{{ run.error_code }}）</p>
          <p v-if="tab !== 3" class="ev-hint">验收通过仅表示满足系统验收条件，不能证明法律结论正确。综合合格率排除待人工核的题。</p>
        </template>
        <p v-else-if="!link">尚无批次。请先选择测试集并开始跑批。</p>
      </section>
      <template v-if="tab === 1 && run">
        <div class="ev-stats"><div v-for="card in cards" :key="card[0]" class="ev-panel"><small>{{ card[0] }}</small><strong>{{ card[1] }}</strong><small>样本 {{ card[2] ?? 0 }} 题</small></div></div>
        <section class="ev-panel"><h3>逐题结果</h3>
          <p v-if="!rows.length">正在等待首题结果。</p>
          <div v-else class="ev-scroll"><table><thead><tr><th>题号</th><th>题型</th><th>问题</th><th>判定</th><th>引用准确 / 覆盖</th><th>轮次</th><th>操作</th></tr></thead>
            <tbody><tr v-for="r in rows" :key="r.position"><td>{{ r.id }}</td><td>{{ categoryLabel(r.category,r.multi) }}</td><td class="ev-clip" :title="r.question">{{ r.question }}</td><td>{{ r.ok === null ? '待人工核' : r.ok ? '合格' : '不合格' }} · <span :title="r.status">{{ codeLabel(r.status) }}</span><span v-if="r.review_required"> · 需复核</span></td><td>{{ percentage(r.precision) }} / {{ percentage(r.recall) }}</td><td>{{ r.rounds }}</td><td><button class="btn" @click="position = r.position">查看过程</button></td></tr></tbody>
          </table></div>
        </section>
        <EvalProcess v-if="position" :id="run.id" :position="position" @close="position = null" />
      </template>
      <EvalCharts v-if="tab === 2 && run" :run="run" :summary="summary" :trend="trend" :rows="rows" @select="selectRun($event,2)" />
      <EvalReports v-if="tab === 3" :run="run" :history="history" :busy="busy || waiting" @select="selectRun" @resume="control('resume',$event)" @refresh="refresh" />
    </template>
  </div>
</template>

<style>
.eval-workbench { display:grid; gap:16px; grid-template-columns:minmax(0,1fr); color:var(--text); line-height:1.6; font-size:14px; --ev-series:#b04a2d }
[data-theme="dark"] .eval-workbench { --ev-series:#d16b48 }
.eval-workbench .ev-tabs { display:flex; gap:1.3rem; overflow:auto; border-bottom:1px solid var(--line) }
.eval-workbench .ev-tabs button { background:none; border:0; cursor:pointer; border-bottom:3px solid transparent; color:var(--muted); padding:10px 2px; white-space:nowrap; font:inherit }
.eval-workbench .ev-tabs [aria-pressed=true] { border-color:var(--accent); color:var(--text); font-weight:600 }
.eval-workbench .ev-panel,.eval-workbench dialog { min-width:0; padding:18px; border:1px solid var(--line); border-radius:14px; background:var(--panel); color:var(--text); overflow-wrap:anywhere }
.eval-workbench h3,.eval-workbench h4 { margin:0 0 10px; font-weight:600 }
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
.eval-workbench .ev-error { color:var(--accent); font-weight:600 }
.eval-workbench .ev-issues { max-height:14rem; overflow:auto; padding-left:1.5rem }
.eval-workbench .ev-scroll { overflow:auto; margin:10px 0 }
.eval-workbench table { width:100%; border-collapse:collapse; font-size:13px; font-variant-numeric:tabular-nums }
.eval-workbench td,.eval-workbench th { padding:10px; text-align:left; border-bottom:1px solid var(--line); white-space:nowrap }
.eval-workbench th { color:var(--muted) }
.eval-workbench .ev-clip { max-width:28ch; overflow:hidden; text-overflow:ellipsis }
.eval-workbench .ev-stats { display:grid; grid-template-columns:repeat(auto-fit,minmax(135px,1fr)); gap:10px }
.eval-workbench .ev-stats strong { display:block; font-size:24px; margin:4px 0; font-variant-numeric:tabular-nums }
.eval-workbench progress { width:min(65%,720px); height:12px; accent-color:var(--ev-series) }
.eval-workbench dialog { width:min(760px,96vw); max-height:90dvh; margin:auto; overflow:auto }
.eval-workbench dialog::backdrop { background:#0006 }
.eval-workbench .ev-drawer { margin:0 0 0 auto; max-height:100dvh; height:100dvh; border-radius:12px 0 0 12px }
.eval-workbench .ev-text { white-space:pre-wrap; overflow-wrap:anywhere; font:inherit }
.eval-workbench .ev-timeline { border-left:2px solid var(--line); margin:18px; padding-left:24px }
.eval-workbench .ev-timeline li { margin:12px 0 }
.eval-workbench summary { cursor:pointer; padding:8px 0 }
.eval-workbench :focus-visible { outline:2px solid var(--accent); outline-offset:2px }
@media(max-width:600px){.eval-workbench .ev-stats{grid-template-columns:1fr}.eval-workbench .ev-panel{padding:12px}.eval-workbench .ev-line>label{width:100%}}
</style>
