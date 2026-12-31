<script setup>
/**
 * 调用链路列表。
 *
 * 改造点：
 *   1. 筛选条改成「左段时间范围 / 中间类型与状态 / 右侧关键词 + 查询」的三段结构，
 *      时间范围用 .seg（5 个以内、互斥、高频切换），不再占一行 select；
 *   2. 结果条数、当前窗口、是否在自动刷新都收进 .hint，筛选一变就能确认「我筛的是什么」；
 *   3. 行渲染交给 components/TraceRow.vue，避免与「最近链路」「本会话链路」三份模板漂移。
 */
import { computed, onUnmounted, reactive, ref } from 'vue'
import MonitorGate from '../components/MonitorGate.vue'
import { useRouter } from 'vue-router'
import { monitor } from '../api'
import TraceRow from '../components/TraceRow.vue'

const router = useRouter()
const SIZE = 30

// hours=0 表示不限时间，与后端 list_traces 的 since 语义一致（hours=0 → 不传 since）
const RANGES = [
  { v: 1, label: '1h' },
  { v: 6, label: '6h' },
  { v: 24, label: '24h' },
  { v: 168, label: '7d' },
  { v: 0, label: '全部' }
]

const KINDS = [
  { v: '', label: '全部类型' },
  { v: 'chat', label: '多轮问答' },
  { v: 'qa', label: '单次问答' },
  { v: 'eval', label: '评测' },
  { v: 'external', label: '外部调用' }
]

const STATUSES = [
  { v: '', label: '全部状态' },
  { v: 'passed', label: '通过' },
  { v: 'give_up', label: '已拒答' },
  { v: 'degraded', label: '门控降级' },
  { v: 'blocked', label: '超范围' },
  { v: 'error', label: '异常' },
  { v: 'running', label: '进行中' }
]

const filters = reactive({ kind: '', status: '', q: '', hours: 24 })
const rows = ref([])
const total = ref(0)
const page = ref(0)
const err = ref('')
const loading = ref(false)
// 首屏只是「还没有结果」，与「查询过但筛不到」是两种空态，用 once 区分文案
const once = ref(false)
const auto = ref(false)
let timer = null

const maxLatency = computed(() => Math.max(1, ...rows.value.map(r => r.latency_ms || 0)))
const rangeLabel = computed(() => RANGES.find(r => r.v === filters.hours)?.label || `${filters.hours}h`)

// 当前生效的筛选条件摘要：一旦有人截屏问「这是怎么筛的」，一行就能回答
const filterHint = computed(() => {
  const parts = [rangeLabel.value]
  const kind = KINDS.find(k => k.v === filters.kind)
  const status = STATUSES.find(s => s.v === filters.status)
  parts.push(kind && kind.v ? kind.label : '全部类型')
  parts.push(status && status.v ? status.label : '全部状态')
  if (filters.q.trim()) parts.push(`关键词「${filters.q.trim()}」`)
  return parts.join(' · ')
})

let requestVersion = 0
async function load(opts = {}) {
  const { silent = false } = opts
  if (silent && loading.value) return
  const version = ++requestVersion
  if (!silent) loading.value = true
  err.value = ''
  try {
    const data = await monitor.traces({
      kind: filters.kind,
      status: filters.status,
      q: filters.q,
      hours: filters.hours,
      limit: SIZE,
      offset: page.value * SIZE
    })
    if (version !== requestVersion) return
    rows.value = data.items || []
    total.value = data.total || 0
    once.value = true
  } catch (e) {
    if (version === requestVersion) err.value = e.message
  } finally {
    if (version === requestVersion) loading.value = false
  }
}

function apply() {
  page.value = 0
  load()
}

function setRange(v) {
  if (filters.hours === v) return
  filters.hours = v
  apply()
}

function go(delta) {
  const next = page.value + delta
  if (next < 0 || next * SIZE >= total.value) return
  page.value = next
  load()
}

function open(t) {
  router.push(`/obs/traces/${t.id}`)
}

function toggleAuto() {
  auto.value = !auto.value
  if (timer) { clearInterval(timer); timer = null }
  // 自动刷新走 silent：不闪「加载中」，表格不跳
  if (auto.value) timer = setInterval(() => load({ silent: true }), 5000)
}

onUnmounted(() => { requestVersion++; if (timer) clearInterval(timer) })
</script>

<template>
  <MonitorGate @ready="load">
  <div class="card tight filter-card">
    <div class="filter-bar">
      <div class="seg" role="group" aria-label="时间范围">
        <button
          v-for="r in RANGES"
          :key="r.v"
          type="button"
          :class="{ on: filters.hours === r.v }"
          :aria-pressed="filters.hours === r.v"
          @click="setRange(r.v)"
        >{{ r.label }}</button>
      </div>

      <div class="filter-selects">
        <label class="sr-only" for="trace-kind">链路类型</label>
        <select id="trace-kind" v-model="filters.kind" class="select" @change="apply">
          <option v-for="k in KINDS" :key="k.v" :value="k.v">{{ k.label }}</option>
        </select>

        <label class="sr-only" for="trace-status">链路状态</label>
        <select id="trace-status" v-model="filters.status" class="select" @change="apply">
          <option v-for="s in STATUSES" :key="s.v" :value="s.v">{{ s.label }}</option>
        </select>
      </div>

      <div class="filter-search">
        <label class="sr-only" for="trace-q">搜索链路</label>
        <input
          id="trace-q"
          v-model="filters.q"
          class="input"
          placeholder="搜索链路 ID / 会话 / 问题"
          @keyup.enter="apply"
        />
        <button class="btn primary" @click="apply">查询</button>
        <button class="btn" :class="{ primary: auto }" :aria-pressed="auto" @click="toggleAuto">
          {{ auto ? '自动刷新中' : '自动刷新' }}
        </button>
      </div>
    </div>
    <div class="card-foot">
      <span class="hint-inline">{{ filterHint }}</span>
      <span class="spacer"></span>
      <span class="hint-inline mono">匹配 {{ total }} 条</span>
    </div>
  </div>

  <div class="card tight">
    <div class="card-head">
      调用链路
      <span class="hint">{{ total }} 条 · 第 {{ page + 1 }} 页 · 点击行查看详情</span>
    </div>

    <div v-if="err" class="state-err" role="alert">
      <span>加载失败：{{ err }}</span>
      <span class="spacer"></span>
      <button class="btn sm" @click="load()">重试</button>
    </div>

    <div v-else-if="loading && !rows.length" class="card-body" aria-busy="true" aria-live="polite">
      <div class="sk-line skeleton" aria-hidden="true"></div>
      <div class="sk-line skeleton" aria-hidden="true"></div>
      <div class="sk-line skeleton" aria-hidden="true"></div>
      <div class="empty sm">正在查询链路…</div>
    </div>

    <div v-else-if="!rows.length" class="empty">
      <template v-if="!once">还没有查询过链路。</template>
      <template v-else>没有符合条件的链路。放宽时间范围或清空关键词再试。</template>
    </div>

    <div v-else class="table-scroll">
      <table class="table">
        <caption class="sr-only">调用链路，点击行或按回车进入链路详情</caption>
        <thead>
          <tr>
            <th>链路</th><th>类型</th><th>问题</th><th>状态</th>
            <th class="num">轮次</th><th class="num">外部调用</th><th class="num">Token</th>
            <th class="num">耗时</th><th>开始时间</th>
          </tr>
        </thead>
        <tbody>
          <TraceRow v-for="r in rows" :key="r.id" :t="r" :max-latency="maxLatency" @open="open" />
        </tbody>
      </table>
    </div>

    <div class="pager" v-if="total > SIZE">
      <button class="btn sm" :disabled="page === 0" @click="go(-1)">上一页</button>
      <span>{{ page * SIZE + 1 }}–{{ Math.min((page + 1) * SIZE, total) }} / {{ total }}</span>
      <button class="btn sm" :disabled="(page + 1) * SIZE >= total" @click="go(1)">下一页</button>
    </div>
  </div>
  </MonitorGate>
</template>

<style scoped>
/* 三段式筛选条：左段 seg、中间下拉、右侧关键词与动作；≤720px 折行后仍按这个顺序读。
   只做布局，不碰颜色与尺寸字面量（宽度全部走 flex 与 --sp-*）。 */
.filter-card { margin-bottom: var(--sp-3); }
.filter-bar {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
  padding: var(--sp-3) var(--sp-3);
}
.filter-selects { display: flex; gap: var(--sp-2); flex-wrap: wrap; }
.filter-selects .select { width: auto; min-width: 118px; }
.filter-search { display: flex; gap: var(--sp-2); flex: 1; min-width: 0; flex-wrap: wrap; }
.filter-search .input { flex: 1; min-width: 160px; }
.hint-inline { font-size: var(--fs-xs); color: var(--dim); letter-spacing: 0.02em; }
.sk-line { height: 16px; margin-bottom: var(--sp-2); }

@media (max-width: 720px) {
  .filter-bar { padding: var(--sp-2); }
  .filter-selects { width: 100%; }
  .filter-selects .select { flex: 1; min-width: 0; width: auto; }
  .filter-search { width: 100%; }
  .filter-search .input { flex: 1 1 100%; }
}
</style>
