<script setup>
/**
 * 外部接口调用记录。
 *
 * 改造点：
 *   1. 筛选条与 /obs/traces 同构（左 seg 时间范围 / 中间类型与状态 / 右侧关键词 + 查询），
 *      两个列表页用同一套肌肉记忆；筛选摘要与命中条数落在 card-foot 的 .hint 里；
 *   2. 展开行原来的内联深色底改成 `.expand-cell`（comps.css 已有），不再写字面色值;
 *      并给展开按钮补 :aria-expanded / aria-controls；
 *   3. 展开行整体由「▾ 图标 + 点击行」改为行内显式按钮，键盘与读屏都能操作。
 */
import { computed, onUnmounted, reactive, ref } from 'vue'
import MonitorGate from '../components/MonitorGate.vue'
import { monitor, fmtInt, fmtMs, fmtTime } from '../api'

const SIZE = 30

// hours=0 表示不限时间，与后端 list_calls 的 since 语义一致（hours=0 → 不传 since）
const RANGES = [
  { v: 1, label: '1h' },
  { v: 24, label: '24h' },
  { v: 168, label: '7d' },
  { v: 0, label: '全部' }
]

const TYPES = [
  { v: '', label: '全部类型' },
  { v: 'generation', label: 'LLM 生成' },
  { v: 'embedding', label: '向量化' },
  { v: 'rerank', label: '精排' }
]

const STATUSES = [
  { v: '', label: '全部状态' },
  { v: 'ok', label: '成功' },
  { v: 'error', label: '失败' }
]

const filters = reactive({ type: '', status: '', q: '', hours: 24 })
const rows = ref([])
const total = ref(0)
const page = ref(0)
const err = ref('')
const loading = ref(false)
const expanded = ref('')
const cache = reactive({})

// 列宽有限：类型用短标签，模型与端点压进同一行，全文放 title，
// 保证 1280 宽度下不横向溢出（表格仍保留 table-scroll 兜底）。
const CALL_SHORT = { generation: 'LLM', embedding: '向量', rerank: '精排' }

const rangeLabel = computed(() => RANGES.find(r => r.v === filters.hours)?.label || `${filters.hours}h`)

const filterHint = computed(() => {
  const parts = [rangeLabel.value]
  const type = TYPES.find(t => t.v === filters.type)
  const status = STATUSES.find(s => s.v === filters.status)
  parts.push(type && type.v ? type.label : '全部类型')
  parts.push(status && status.v ? status.label : '全部状态')
  if (filters.q.trim()) parts.push(`关键词「${filters.q.trim()}」`)
  return parts.join(' · ')
})

// 失败率只用于一句话概览，分子分母都来自本页返回的行，不做跨窗口推断
const failCount = computed(() => rows.value.filter(r => r.status !== 'ok').length)

function shortModel(m) {
  return String(m || '').split('/').pop() || '—'
}

function shortHost(u) {
  const s = String(u || '').replace(/^https?:\/\//, '')
  return s.length > 46 ? `${s.slice(0, 32)}…${s.slice(-10)}` : s
}

let requestVersion = 0
async function load() {
  const version = ++requestVersion
  loading.value = true
  err.value = ''
  try {
    const data = await monitor.calls({
      type: filters.type,
      status: filters.status,
      q: filters.q,
      hours: filters.hours,
      limit: SIZE,
      offset: page.value * SIZE
    })
    if (version !== requestVersion) return
    rows.value = data.items || []
    total.value = data.total || 0
    // 翻页/改筛选后展开态属于上一次结果，收起以免串行
    expanded.value = ''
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

async function toggle(row) {
  if (expanded.value === row.id) {
    expanded.value = ''
    return
  }
  expanded.value = row.id
  if (!cache[row.id]) {
    try {
      cache[row.id] = await monitor.call(row.id)
    } catch (e) {
      cache[row.id] = { error: e.message }
    }
  }
}

function pretty(v) {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'string') {
    try { return JSON.stringify(JSON.parse(v), null, 2) } catch (e) { return v }
  }
  return JSON.stringify(v, null, 2)
}

onUnmounted(() => { requestVersion++ })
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
        <label class="sr-only" for="call-type">调用类型</label>
        <select id="call-type" v-model="filters.type" class="select" @change="apply">
          <option v-for="t in TYPES" :key="t.v" :value="t.v">{{ t.label }}</option>
        </select>

        <label class="sr-only" for="call-status">调用状态</label>
        <select id="call-status" v-model="filters.status" class="select" @change="apply">
          <option v-for="s in STATUSES" :key="s.v" :value="s.v">{{ s.label }}</option>
        </select>
      </div>

      <div class="filter-search">
        <label class="sr-only" for="call-q">搜索调用</label>
        <input
          id="call-q"
          v-model="filters.q"
          class="input"
          placeholder="搜索模型 / 端点 / 链路 ID"
          @keyup.enter="apply"
        />
        <button class="btn primary" @click="apply">查询</button>
      </div>
    </div>
    <div class="card-foot">
      <span class="hint-inline">{{ filterHint }}</span>
      <span class="spacer"></span>
      <span class="hint-inline mono">匹配 {{ total }} 条 · 本页失败 {{ failCount }}</span>
    </div>
  </div>

  <div class="card tight">
    <div class="card-head">
      外部接口调用记录
      <span class="hint">{{ total }} 条 · 展开行看完整输入输出</span>
    </div>

    <div v-if="err" class="state-err" role="alert">
      <span>加载失败：{{ err }}</span>
      <span class="spacer"></span>
      <button class="btn sm" @click="load">重试</button>
    </div>

    <div v-else-if="loading && !rows.length" class="card-body" aria-busy="true" aria-live="polite">
      <div class="sk-line skeleton" aria-hidden="true"></div>
      <div class="sk-line skeleton" aria-hidden="true"></div>
      <div class="sk-line skeleton" aria-hidden="true"></div>
      <div class="empty sm">正在查询外部调用…</div>
    </div>

    <div v-else-if="!rows.length" class="empty">
      窗口内没有外部调用。放宽时间范围或清空关键词再试；
      若观测层刚启用，历史调用不会被回填。
    </div>

    <div v-else class="table-scroll">
      <table class="table calls-table">
        <caption class="sr-only">外部接口调用记录，展开行查看完整输入输出</caption>
        <thead>
          <tr>
            <th class="col-toggle"></th>
            <th>类型</th>
            <th>调用 / 模型</th>
            <th class="num">状态</th>
            <th class="num">耗时</th>
            <th class="num">Token 入/出</th>
            <th class="num">时间</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="r in rows" :key="r.id">
            <tr :class="{ selected: expanded === r.id }">
              <td class="col-toggle">
                <button
                  type="button"
                  class="btn sm ghost toggle-btn"
                  :aria-expanded="expanded === r.id"
                  :aria-controls="`call-io-${r.id}`"
                  :aria-label="`${expanded === r.id ? '收起' : '展开'}调用 ${r.name} 的输入输出`"
                  @click="toggle(r)"
                >{{ expanded === r.id ? '▾' : '▸' }}</button>
              </td>
              <td><span class="tag" :class="r.type === 'generation' ? 'accent' : 'neutral'">{{ CALL_SHORT[r.type] || r.type }}</span></td>
              <td>
                <div class="strong mono small nowrap">{{ r.name }}</div>
                <div class="small dim clip" :title="`${r.model} · ${r.endpoint}`">
                  {{ shortModel(r.model) }} · {{ shortHost(r.endpoint) }}
                </div>
              </td>
              <td class="num">
                <span class="tag" :class="r.status === 'ok' ? 'ok' : 'bad'">{{ r.status_code || '—' }}</span>
              </td>
              <td class="num nowrap">{{ fmtMs(r.latency_ms) }}</td>
              <td class="num mono small nowrap">{{ fmtInt(r.input_tokens) }} / {{ fmtInt(r.output_tokens) }}</td>
              <td class="num mono small dim nowrap">{{ fmtTime(r.started_at) }}</td>
            </tr>

            <tr v-if="expanded === r.id" :id="`call-io-${r.id}`" class="expand-cell">
              <td colspan="7">
                <div class="row wrap io-meta">
                  <span class="small dim">链路</span>
                  <router-link :to="`/obs/traces/${r.trace_id}`" class="mono small">{{ r.trace_id }}</router-link>
                  <span class="small dim">模型</span>
                  <span class="mono small">{{ r.model || '—' }}</span>
                  <span class="small dim">体积</span>
                  <span class="mono small">{{ fmtInt(r.request_chars) }} → {{ fmtInt(r.response_chars) }} 字符</span>
                  <span v-if="r.truncated" class="tag warn">已截断</span>
                </div>

                <div v-if="!cache[r.id]" class="empty sm" aria-live="polite">正在读取完整输入输出…</div>
                <div v-else-if="cache[r.id].error" class="state-err" role="alert">
                  <span>调用详情加载失败：{{ cache[r.id].error }}</span>
                </div>
                <div v-else class="grid grid-2 io-grid">
                  <div>
                    <div class="small dim io-label">请求输入</div>
                    <pre class="pre">{{ pretty(cache[r.id].request) }}</pre>
                  </div>
                  <div>
                    <div class="small dim io-label">响应输出</div>
                    <pre class="pre">{{ pretty(cache[r.id].response) }}</pre>
                  </div>
                </div>
              </td>
            </tr>
          </template>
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
/* 与 /obs/traces 同构的三段式筛选条；样式只做布局，颜色/尺寸全部走令牌 */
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

/* 展开列：窄列只放一个 28px 的按钮，不挤占「调用 / 模型」的宽度 */
.col-toggle { width: 3em; padding-right: 0; }
.toggle-btn { min-width: 26px; padding: 2px 6px; font-family: var(--font-mono); }
/* 展开中的主行加一点底，和展开行连成一块；不用第二种卡片 */
tr.selected td { background: var(--row-hover); box-shadow: inset 2px 0 0 var(--accent-line); }

.io-meta { padding: var(--sp-2) 0 var(--sp-2); gap: var(--sp-3); }
.io-grid { padding: 0 0 var(--sp-2); gap: var(--sp-3); }
.io-label { margin-bottom: 6px; }

@media (max-width: 720px) {
  .filter-bar { padding: var(--sp-2); }
  .filter-selects { width: 100%; }
  .filter-selects .select { flex: 1; min-width: 0; width: auto; }
  .filter-search { width: 100%; }
  .filter-search .input { flex: 1 1 100%; }
  .col-toggle { width: 2.4em; }
}
</style>
