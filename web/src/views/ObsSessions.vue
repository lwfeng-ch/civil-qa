<script setup>
/**
 * 会话与问答记录。
 *
 * 改造点：
 *   1. 左栏列表项补上 .meter（消息数 / 链路数的相对占比）——改造前只有一行「12 条消息 · 9 链路」，
 *      在一屏 20 个会话里看不出哪几个是主要来源；
 *   2. 当前项改为左侧朱砂竖线（inset box-shadow）而不是整块背景色：
 *      长列表里整块填色会和 hover 混淆，竖线更像「书签」；
 *   3. 本会话链路复用 components/TraceRow.vue，与另外两个页面同口径。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { fmtInt, fmtMs, fmtTime, monitor, renderAnswer, statusMeta } from '../api'
import TraceRow from '../components/TraceRow.vue'

const route = useRoute()
const router = useRouter()
const list = ref([])
const keyword = ref('')
const current = ref('')
const detail = ref(null)
const err = ref('')
const loading = ref(false)
const detailErr = ref('')
const detailLoading = ref(false)
let readVersion = 0
const selectedMessage = computed(() => String(route.query.session) === current.value ? String(route.query.message || '') : '')

const filtered = computed(() => {
  const k = keyword.value.trim().toLowerCase()
  if (!k) return list.value
  return list.value.filter(s => (s.title || '').toLowerCase().includes(k) || s.id.includes(k))
})

// 相对占比的分母取「当前列表的最大值」，不是固定上限：
// 会话量级在演示/真实之间差两个数量级，固定分母会让条永远贴底或永远满格。
const maxMessages = computed(() => Math.max(1, ...filtered.value.map(s => s.n || 0)))
const maxTraces = computed(() => Math.max(1, ...filtered.value.map(s => s.traces || 0)))

const traceMaxLatency = computed(() => Math.max(1, ...(detail.value?.traces || []).map(t => t.latency_ms || 0)))

async function loadList() {
  loading.value = true
  err.value = ''
  try {
    const d = await monitor.sessions({ limit: 100 })
    list.value = d.items || []
    const wanted = !keyword.value.trim() && route.query.session
    if (wanted) await open(String(wanted))
    else if (filtered.value.length) await open(filtered.value[0].id)
  } catch (e) {
    err.value = e.message
  } finally {
    loading.value = false
  }
}

async function open(sid) {
  const version = ++readVersion
  current.value = sid
  detail.value = null
  detailLoading.value = true
  detailErr.value = ''
  try {
    const data = await monitor.session(sid)
    if (version === readVersion) detail.value = data
  } catch (e) {
    if (version !== readVersion) return
    detail.value = null
    detailErr.value = e.message
  } finally {
    if (version === readVersion) detailLoading.value = false
  }
  await nextTick()
  if (version !== readVersion || !selectedMessage.value) return
  const target = document.getElementById('answer-' + selectedMessage.value)
  target?.scrollIntoView({ block: 'center' })
  target?.focus({ preventScroll: true })
}

function metaOf(m) {
  return m.meta || {}
}

// 键盘也能切会话：列表项是 button 语义，Enter/Space 由浏览器原生触发
function pick(sid) {
  if (current.value === sid) return
  open(sid)
}

function openTrace(row) {
  router.push(`/obs/traces/${row.id}`)
}

watch(keyword, () => {
  if (loading.value && !list.value.length) return
  if (filtered.value.some(row => row.id === current.value)) return
  if (filtered.value.length) {
    open(filtered.value[0].id)
    return
  }
  readVersion++
  current.value = ''
  detail.value = null
  detailErr.value = ''
  detailLoading.value = false
})
watch(() => [route.query.session, route.query.message], ([v]) => {
  if (v) {
    keyword.value = ''
    open(String(v))
  }
})

onMounted(loadList)
</script>

<template>
  <div v-if="err" class="card">
    <div class="state-err" role="alert">
      <span>会话列表加载失败：{{ err }}</span>
      <span class="spacer"></span>
      <button class="btn sm" @click="loadList">重试</button>
    </div>
  </div>

  <div class="split sidebar">
    <div class="card tight">
      <div class="card-head">会话 <span class="hint">{{ filtered.length }} / {{ list.length }}</span></div>
      <div class="list-search">
        <label class="sr-only" for="sess-q">搜索会话</label>
        <input id="sess-q" v-model="keyword" class="input" placeholder="搜索标题或会话号" />
      </div>

      <div v-if="loading && !list.length" class="list-body" aria-busy="true" aria-live="polite">
        <div class="sk-line skeleton" aria-hidden="true"></div>
        <div class="sk-line skeleton" aria-hidden="true"></div>
        <div class="sk-line skeleton" aria-hidden="true"></div>
        <div class="empty sm">正在读取会话库…</div>
      </div>
      <div v-else-if="!filtered.length" class="empty sm">
        <template v-if="list.length">没有匹配「{{ keyword }}」的会话。</template>
        <template v-else>还没有会话，去 <router-link to="/">问答页</router-link> 提一个问题。</template>
      </div>

      <div v-else class="list-body" role="group" aria-label="会话列表">
        <button
          v-for="s in filtered"
          :key="s.id"
          type="button"
          class="sess-item"
          :class="{ on: current === s.id }"
          :aria-pressed="current === s.id"
          :aria-current="current === s.id ? 'true' : undefined"
          @click="pick(s.id)"
        >
          <span class="row between sess-head">
            <span class="mono xsmall dim clip">{{ s.id }}</span>
            <span v-if="s.last_status" class="tag" :class="statusMeta(s.last_status).cls">{{ statusMeta(s.last_status).text }}</span>
          </span>
          <span class="sess-title">{{ s.title || '（未命名）' }}</span>
          <!-- 这里原来画了两条「消息 / 链路」相对占比条。实际数据里消息数只有 2、
               链路数为 0，条形要么铺满全宽、要么空着，读不出任何东西，
               却把每项撑到 120px 高、挤压了真正有用的标题。
               改成一行紧凑元信息：数量本身已经是最有信息量的表示。 -->
          <span class="xsmall dim sess-meta">
            {{ s.n }} 条消息<template v-if="s.traces"> · {{ s.traces }} 条链路</template>
            · {{ fmtTime(s.updated_at) }}
          </span>
        </button>
      </div>
    </div>

    <div class="card tight">
      <div class="card-head">
        问答记录
        <span class="hint" v-if="detail">{{ detail.session_id }} · {{ detail.stats.messages }} 条消息</span>
      </div>

      <div v-if="detailLoading" class="card-body" aria-busy="true" aria-live="polite">
        <div class="sk-line skeleton" aria-hidden="true"></div>
        <div class="sk-line skeleton" aria-hidden="true"></div>
        <div class="empty sm">正在读取会话正文…</div>
      </div>

      <div v-else-if="detailErr" class="card-body">
        <div class="state-err" role="alert">
          <span>会话正文加载失败：{{ detailErr }}</span>
          <span class="spacer"></span>
          <button class="btn sm" @click="open(current)">重试</button>
        </div>
      </div>

      <div v-else-if="!detail" class="empty">选择左侧会话查看问答记录</div>

      <div v-else class="card-body">
        <div class="grid grid-3 detail-stats">
          <div class="stat">
            <div class="label">链路数</div>
            <div class="value sm">{{ detail.stats.traces }}</div>
            <div class="foot">累计 {{ fmtMs(detail.stats.latency_ms) }}</div>
          </div>
          <div class="stat">
            <div class="label">Token 输入</div>
            <div class="value sm">{{ fmtInt(detail.stats.tokens_in) }}</div>
            <div class="foot">来自接口 usage</div>
          </div>
          <div class="stat">
            <div class="label">Token 输出</div>
            <div class="value sm">{{ fmtInt(detail.stats.tokens_out) }}</div>
            <div class="foot">来自接口 usage</div>
          </div>
        </div>

        <div v-if="!detail.messages.length" class="empty sm">该会话没有消息</div>
        <div v-for="(m, i) in detail.messages" :key="m.id ?? i" class="bubble" tabindex="-1"
             :id="'answer-' + m.message_id" :class="[m.role, { targeted: selectedMessage === String(m.message_id) }]">
          <div class="bubble-head">
            <span class="tag" :class="m.role === 'user' ? 'info' : 'accent'">{{ m.role === 'user' ? '用户' : '助手' }}</span>
            <span class="small dim mono">{{ fmtTime(m.created_at) }}</span>
            <span v-if="metaOf(m).status" class="tag" :class="statusMeta(metaOf(m).status).cls">{{ statusMeta(metaOf(m).status).text }}</span>
            <span v-if="metaOf(m).rounds" class="small dim">{{ metaOf(m).rounds }} 轮</span>
            <span v-if="metaOf(m).tokens" class="small dim">{{ metaOf(m).tokens }} token</span>
            <span class="spacer"></span>
            <router-link v-if="metaOf(m).trace_id" :to="`/obs/traces/${metaOf(m).trace_id}`" class="small mono">查看链路 →</router-link>
          </div>
          <div v-if="m.role === 'assistant' && m.meta?.evidence_stats" class="small muted">
            检索 {{ m.meta.evidence_stats.retrieved ?? '—' }} 条 · 回填 {{ m.meta.evidence_stats.kept ?? '—' }} 条 · 正式引用 {{ m.meta.evidence_stats.cited ?? '—' }} 条 · 打回 {{ m.meta.evidence_stats.verify_retries ?? '—' }} 次
          </div>
          <div class="bubble-body rich" v-html="renderAnswer(m.content, { citations: m.citations })"></div>
          <div v-if="m.citations && m.citations.length" class="chip-list citation-row">
            <span v-for="c in m.citations" :key="c.id || c.article_id" class="chip static" :title="c.snippet">{{ c.id || c.article_id }}</span>
          </div>
        </div>

        <div class="divider"></div>
        <div class="card-sub">本会话链路</div>
        <div v-if="detail.traces.length" class="table-scroll">
          <table class="table">
            <caption class="sr-only">本会话链路，点击行或按回车进入链路详情</caption>
            <thead>
              <tr>
                <th>链路</th><th>类型</th><th>问题</th><th>状态</th>
                <th class="num">轮次</th><th class="num">外部调用</th><th class="num">Token</th>
                <th class="num">耗时</th><th>开始时间</th>
              </tr>
            </thead>
            <tbody>
              <TraceRow
                v-for="t in detail.traces"
                :key="t.id"
                :t="t"
                :max-latency="traceMaxLatency"
                @open="openTrace"
              />
            </tbody>
          </table>
        </div>
        <div v-else class="empty sm">该会话暂无观测链路（可能产生于监控平台启用之前）</div>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 列表项是 button（原生键盘语义），但视觉上必须是「一行条目」而不是按钮：
   去掉默认外观，只留发丝分隔线与左侧朱砂竖线表示当前项。全部走令牌。 */
.list-search { padding: var(--sp-2) var(--sp-3); }
.list-body { max-height: 620px; overflow: auto; }
.sk-line { height: 16px; margin: 0 var(--sp-3) var(--sp-2); }

.sess-item {
  display: block;
  width: 100%;
  text-align: left;
  background: transparent;
  border: 0;
  border-top: 1px solid var(--line-soft);
  border-left: 2px solid transparent;
  padding: 9px var(--sp-3) 11px;
  font: inherit;
  color: inherit;
  cursor: pointer;
  transition: background var(--dur-fast) ease-out, border-left-color var(--dur-fast) ease-out;
}
.sess-item:hover { background: var(--row-hover); }
.sess-item:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: -2px; }
/* 当前项：左侧朱砂竖线定位，不整块填色 —— 长列表里填色会和 hover 撞在一起 */
.sess-item.on {
  border-left-color: var(--accent);
  background: linear-gradient(90deg, var(--accent-soft), transparent 60%);
}

.sess-head { gap: var(--sp-2); }
.sess-title {
  display: block;
  margin-top: 2px;
  font-size: var(--fs-sm);
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.sess-meter { margin-top: 5px; margin-bottom: 3px; }
.sess-meter .meter-head { margin-bottom: 2px; }
/* .meter 本身是 flex（viz.css），不用改；但列表项里为了能嵌进 <button> 用了 span，
   .bar-fill 是内联元素会忽略 height，必须显式块级化，否则条是空白的。 */
.sess-item .bar-track,
.sess-item .bar-fill { display: block; }
.sess-time { display: block; margin-top: 3px; font-variant-numeric: tabular-nums; }

.detail-stats { margin-bottom: var(--sp-4); }
.citation-row { margin-top: var(--sp-2); }
.bubble.targeted { outline: 2px solid var(--accent); outline-offset: 3px; scroll-margin-block: 80px; }
</style>
