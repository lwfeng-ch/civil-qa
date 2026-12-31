<script setup>
/**
 * 运行轨迹：左列表 + 右事件流。
 *
 * 信息层级：
 *   - 左栏是「索引」（哪个会话），右栏是「事实」（该会话一行一事件）；
 *   - 当前项通过选中背景和侧边标记定位。
 *   - 事件沿用 `.tl-item` 的 ok/warn/bad 语义（cls() 保留原判定）。
 *
 * 深链：/admin/traces?session=<id> 直接定位到某次运行（概览页「最近运行」点进来就落在这一条）。
 */
import { onMounted, onUnmounted, ref, computed, watch } from 'vue'
import { useRoute } from 'vue-router'
import { api, statusMeta, fmtInt } from '../api'
import { useAuth } from '../useAuth'

const route = useRoute()
const auth = useAuth()

const sessions = ref([])
const current = ref(null)
const events = ref([])
const err = ref('')
const filter = ref('')
const loading = ref(false)
const listLoading = ref(true)
const listError = ref('')
const onlyIssues = ref(false)
const eventGroup = ref('all')
let activeRead = 0
let listVersion = 0

function outcome(status) {
  if (status === 'give_up') return { cls: 'warn', text: '未能作答' }
  if (!status || status === 'incomplete') return { cls: 'neutral', text: '未结束' }
  return statusMeta(status === 'pass' ? 'passed' : status)
}

const filtered = computed(() => {
  const k = filter.value.trim().toLowerCase()
  return sessions.value.filter(s => {
    if (onlyIssues.value && ['pass', 'passed'].includes(s.status)) return false
    return !k || (s.question || '').toLowerCase().includes(k) || s.session.toLowerCase().includes(k)
  })
})

const eventLabel = {
  start: '开始', intent: '查询理解', decision: '模型决策', search: '检索',
  evidence_delta: '证据入池', verify: '验收', gate_triggered: '门控',
  blocked: '超范围', final: '结束', observation: '回填证据', plan: '检索计划',
  answer_repeated: '重复提交', decision_invalid: '决策格式无效', retry: '重试', nudge: '收敛提示'
}

const activeSession = computed(() => filtered.value.find(s => s.session === current.value))
const timeline = computed(() => {
  let turn = 0
  return events.value.map((event, order) => {
    if (event.event === 'start') turn++
    return { event, turn: Math.max(turn, 1), order }
  })
})
const alerts = computed(() => timeline.value.filter(({ event }) => ['bad','warn'].includes(cls(event))))
const groups = computed(() => [
  { id: 'all', name: '全部步骤', entries: timeline.value },
  { id: 'attention', name: '需关注', entries: alerts.value },
  { id: 'search', name: '检索与回填', entries: timeline.value.filter(({ event }) =>
    ['search','evidence_delta','observation'].includes(event.event)) },
  { id: 'verify', name: '验收', entries: timeline.value.filter(({ event }) => event.event === 'verify') }
])
const visibleEvents = computed(() => groups.value.find(g => g.id === eventGroup.value)?.entries || [])

const reasons = {
  number_anchor: '数值缺少依据', basis_gap: '正文遗漏已选依据', issue_gap: '争点或引文待核对',
  too_many_refs: '引用超出上限', no_citation: '正文没有引文', empty: '缺少正文',
  pass: '验收通过', anchor_blocking: '条号或时效核验失败'
}
function summary(e) {
  if (e.event === 'start') return e.question
  if (e.event === 'search') return (e.query || '检索') + ' · 命中 ' + (Array.isArray(e.hits) ? e.hits.length : e.hits ?? 0) + ' 条'
  if (e.event === 'observation') return '回填 ' + (e.kept?.length ?? 0) + ' 条，证据池共 ' + (e.total ?? 0) + ' 条'
  if (e.event === 'verify') return '第 ' + e.attempt + ' 次提交 · ' + (reasons[e.step] || e.step || (e.status === 'pass' ? '通过' : '待修订'))
  if (e.event === 'final') return outcome(e.status).text + ' · 引用 ' + (e.citations?.length ?? 0) + ' 条'
  if (e.event === 'decision') return ({ submit_answer: '提交答复', submit_plan: '规划检索', search_knowledge: '追加检索' })[e.tool] || '检查工具调用'
  if (e.event === 'evidence_delta') return '新增 ' + (e.new ?? 0) + ' 条依据'
  return e.reason || e.error || payloadOf(e)
}

function payloadOf(e) {
  const rest = { ...e }
  ;['ts', 'session', 'seq', 'event'].forEach(k => delete rest[k])
  const keys = Object.keys(rest)
  if (!keys.length) return '（无附加字段）'
  return keys.map(k => {
    const v = rest[k]
    const s = typeof v === 'object' ? JSON.stringify(v) : String(v)
    return `${k}=${s.length > 70 ? s.slice(0, 70) + '…' : s}`
  }).join('  ')
}

// 判定语义保持与后端一致：验收不过 = warn，门控/越界/非法决策 = bad
function cls(e) {
  if (e.event === 'verify') return e.status === 'pass' ? 'ok' : 'warn'
  if (e.event === 'gate_triggered' || e.event === 'blocked') return 'bad'
  if (e.event === 'decision' && e.valid === false) return 'bad'
  if (e.event === 'final' && !['pass', 'passed'].includes(e.status)) return 'warn'
  return ''
}

async function open(sid) {
  const version = ++activeRead
  loading.value = Boolean(sid)
  err.value = ''
  current.value = sid
  events.value = []
  eventGroup.value = 'all'
  if (!sid) return
  try {
    const d = await api.trace(sid)
    if (version === activeRead) events.value = d.events || []
  } catch (e) {
    if (version === activeRead) err.value = e.message
  } finally {
    if (version === activeRead) loading.value = false
  }
}

async function refresh() {
  const version = ++listVersion
  listLoading.value = true
  listError.value = ''
  try {
    const result = await api.traces()
    if (version !== listVersion) return
    sessions.value = result.sessions || []
    const linked = !filter.value.trim() && !onlyIssues.value && typeof route.query.session === 'string'
      ? route.query.session : ''
    const want = linked || current.value
    const hit = filtered.value.find(s => s.session === want)
    open(linked || (hit || filtered.value[0])?.session || null)
  } catch (e) {
    if (version === listVersion) listError.value = e.message
  } finally {
    if (version === listVersion) listLoading.value = false
  }
}
watch([filter, onlyIssues], () => {
  if (!activeSession.value && !listLoading.value) open(filtered.value[0]?.session || null)
})
watch(() => route.query.session, sid => {
  if (sid) {
    filter.value = ''
    onlyIssues.value = false
    open(String(sid))
  }
})
onMounted(refresh)
onUnmounted(() => { activeRead++; listVersion++ })
</script>

<template>
  <div class="split sidebar">
    <!-- 左：会话索引 -->
    <div class="card tight">
      <div class="card-head">
        会话
        <span class="hint">{{ filtered.length }} / {{ sessions.length }}</span>
        <button type="button" class="btn sm ghost" :disabled="listLoading" @click="refresh">刷新</button>
      </div>
      <div class="card-body tight">
        <label class="field" for="tr-filter">搜索问题或会话号</label>
        <input id="tr-filter" v-model="filter" class="input" placeholder="例如：押金 / tr_9f21ab" />
        <label class="trace-toggle"><input type="checkbox" v-model="onlyIssues" />只看末问未通过的会话</label>
      </div>

      <div v-if="listError" class="state-err" role="alert">{{ listError }}</div>
      <div v-else-if="listLoading" class="empty sm">正在读取作答记录…</div>
      <div v-else-if="!sessions.length" class="empty">
        还没有作答记录。
        <router-link v-if="auth.has('admin.bench')" to="/admin/bench">打开单次作答</router-link>
      </div>
      <div v-else-if="!filtered.length" class="empty sm">
        没有符合条件的会话。
        <button class="btn sm ghost" style="margin-top: 8px" @click="filter = ''; onlyIssues = false">清空筛选</button>
      </div>

      <div v-else class="trace-list">
        <button
          v-for="s in filtered"
          :key="s.session"
          class="trace-item"
          :class="{ on: current === s.session }"
          :aria-current="current === s.session ? 'true' : undefined"
          @click="open(s.session)"
        >
          <span class="row between" style="gap: var(--sp-2)">
            <span class="mono xsmall dim">{{ s.session }}</span>
            <span class="tag" :class="outcome(s.status).cls">{{ outcome(s.status).text }}</span>
          </span>
          <span class="small strong trace-q">{{ s.question || '—' }}</span>
          <span class="xsmall dim">{{ s.turns || 1 }} 问 · {{ fmtInt(s.events) }} 步</span>
        </button>
      </div>
    </div>

    <!-- 右：事件流 -->
    <div class="card tight">
      <div class="card-head">
        作答过程
        <span class="hint" v-if="current">{{ current }} · {{ events.length }} 条</span>
      </div>

      <div v-if="err" class="card-body">
        <div class="state-err" role="alert">
          <span class="strong">轨迹读取失败</span>
          <span class="small">{{ err }}</span>
        </div>
      </div>
      <div v-else-if="loading" class="empty">加载中…</div>
      <div v-else-if="!current" class="empty">从左侧选一次会话，这里按时间顺序展开它的每一步。</div>
      <div v-else-if="!events.length" class="empty sm">这次会话没有留下事件。</div>
      <div v-else class="card-body">
        <div class="trace-tabs" role="group" aria-label="按步骤类型筛选">
          <button v-for="group in groups" :key="group.id" class="btn sm" type="button"
                  :aria-pressed="eventGroup === group.id" @click="eventGroup = group.id">{{ group.name }} {{ group.entries.length }}</button>
        </div>
        <div v-if="!visibleEvents.length" class="empty sm">本次会话没有此类步骤。</div>
        <div v-else class="timeline">
          <div v-for="{ event: e, order, turn } in visibleEvents" :key="order" class="tl-item" :class="cls(e)">
            <div class="row wrap" style="gap: var(--sp-1)">
              <span class="t">{{ Number(e.ts).toFixed(2) }}s</span>
              <b class="strong small">{{ eventLabel[e.event] || e.event }}</b>
              <span class="dim xsmall">第 {{ turn }} 问 · 第 {{ e.seq }} 步</span>
            </div>
            <div class="trace-summary">{{ summary(e) }}</div>
            <details v-if="e.event !== 'start'" class="trace-payload">
              <summary>技术详情</summary>
              <pre>{{ JSON.stringify(e, null, 2) }}</pre>
            </details>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.trace-list { overflow: auto; max-height: 64dvh; }
.trace-toggle { display: flex; align-items: center; gap: 8px; margin-top: 12px; font-size: 13px; color: var(--muted); }
.trace-tabs { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 18px; }
.trace-tabs .btn { border-radius: 24px; }
.trace-tabs .btn[aria-pressed=true] { background: var(--accent-soft); color: var(--accent); border-color: transparent; }
.trace-summary { margin-block: 5px; overflow-wrap: anywhere; }
.trace-payload summary { font-size: 12px; cursor: pointer; color: var(--accent); }
.trace-payload pre { padding: 12px; white-space: pre-wrap; overflow-wrap: anywhere; font: 12px/1.65 var(--font-mono); background: var(--panel-2); border-radius: 12px; }

.trace-item {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  min-height: 56px;
  padding: 10px 14px 10px 16px;
  background: transparent;
  border: 0;
  border-top: 1px solid var(--line-soft);
  border-radius: 0;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background var(--dur-fast) ease-out;
}
.trace-item::before {
  content: "";
  position: absolute;
  left: 0;
  top: 0;
  bottom: 0;
  width: 2px;
  background: transparent;
  transition: background var(--dur-fast) ease-out;
}
.trace-item:hover { background: var(--row-hover); }
.trace-item:hover::before { background: var(--accent-line); }
.trace-item.on { background: var(--accent-soft); }
.trace-item.on::before { background: var(--accent); }
.trace-item.on .trace-q { color: var(--accent); }

.trace-q {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@media (max-width: 720px) {
  .trace-list { max-height: 320px; }
}
</style>
