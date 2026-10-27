<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { monitor, statusMeta, fmtMs, fmtTime, fmtInt, KIND_LABEL, renderAnswer } from '../api'

const route = useRoute()
const router = useRouter()
const data = ref(null)
const err = ref('')
const loading = ref(true)
const open = reactive({})

const EVENT_LABEL = {
  start: '开始', intent: '查询理解', decision: '模型决策', search: '检索',
  evidence_delta: '证据入池', verify: '验收', gate_triggered: '门控',
  blocked: '超范围', final: '结束', nudge: '预算提醒'
}

const totalMs = computed(() => {
  const d = data.value
  if (!d) return 1
  const spansEnd = Math.max(0, ...(d.spans || []).map(s => (s.started_at || 0) - (d.started_at || 0) + (s.latency_ms || 0) / 1000))
  return Math.max((d.latency_ms || 0) / 1000, spansEnd, 0.001)
})

const spans = computed(() => data.value?.spans || [])
const events = computed(() => data.value?.events || [])
const finalEvent = computed(() => [...events.value].reverse().find(e => e.event === 'final'))
const citations = computed(() => finalEvent.value?.payload?.citations || [])
const checks = computed(() => (data.value?.checks || []).filter(Boolean))

function barStyle(span) {
  const d = data.value
  const start = Math.max(0, (span.started_at || 0) - (d.started_at || 0))
  const width = Math.max(0.004, (span.latency_ms || 0) / 1000)
  return {
    left: (start / totalMs.value) * 100 + '%',
    width: Math.min(100, (width / totalMs.value) * 100) + '%'
  }
}

function pretty(v) {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'string') {
    try { return JSON.stringify(JSON.parse(v), null, 2) } catch (e) { return v }
  }
  return JSON.stringify(v, null, 2)
}

function payloadOf(e) {
  const rest = { ...(e.payload || {}) }
  const keys = Object.keys(rest)
  if (!keys.length) return ''
  return keys.map(k => {
    const v = rest[k]
    const s = typeof v === 'object' ? JSON.stringify(v) : String(v)
    return `${k}=${s.length > 80 ? s.slice(0, 80) + '…' : s}`
  }).join('  ')
}

function cls(e) {
  if (e.event === 'verify') return e.payload?.status === 'pass' ? 'ok' : 'warn'
  if (e.event === 'gate_triggered' || e.event === 'blocked') return 'bad'
  if (e.event === 'decision' && e.payload?.valid === false) return 'bad'
  return ''
}

function typeTag(type) {
  if (type === 'generation') return 'accent'
  if (type === 'retrieval') return 'info'
  if (type === 'embedding' || type === 'rerank') return 'neutral'
  return 'neutral'
}

async function load() {
  loading.value = true
  err.value = ''
  try {
    const d = await monitor.trace(route.params.id)
    data.value = d
    // 默认展开出错的 span，正常的不打扰
    ;(d.spans || []).forEach(s => { if (s.status !== 'ok') open[s.id] = true })
  } catch (e) {
    err.value = e.message
  } finally {
    loading.value = false
  }
}

watch(() => route.params.id, load)
onMounted(load)
</script>

<template>
  <div class="row" style="margin-bottom: 14px">
    <button class="btn sm" @click="router.push('/obs/traces')">← 返回链路列表</button>
    <span v-if="data" class="mono dim small">{{ data.id }}</span>
    <div class="spacer"></div>
    <button class="btn sm" @click="load">刷新</button>
  </div>

  <div v-if="err" class="card"><div class="empty">加载失败：{{ err }}</div></div>
  <div v-else-if="loading" class="card"><div class="empty">加载中…</div></div>

  <template v-else-if="data">
    <div class="card" style="margin-bottom: 14px">
      <div class="row" style="justify-content: space-between; margin-bottom: 12px">
        <div class="row">
          <span class="tag" :class="statusMeta(data.status).cls">{{ statusMeta(data.status).text }}</span>
          <span class="tag neutral">{{ KIND_LABEL[data.kind] || data.kind }}</span>
          <span v-if="data.gate" class="tag warn">门控 {{ data.gate }}</span>
        </div>
        <span class="mono small dim">{{ fmtTime(data.started_at) }} → {{ fmtTime(data.ended_at) }}</span>
      </div>
      <div class="kv" style="grid-template-columns: 88px 1fr 88px 1fr">
        <span class="k">会话</span>
        <span class="v mono">
          <router-link v-if="data.session_id" :to="`/obs/sessions?session=${data.session_id}`">{{ data.session_id }}</router-link>
          <span v-else class="dim">—</span>
        </span>
        <span class="k">模型</span><span class="v mono">{{ data.model || '—' }}</span>
        <span class="k">耗时</span><span class="v">{{ fmtMs(data.latency_ms) }}</span>
        <span class="k">轮次</span><span class="v">{{ data.rounds }} 轮 · 验收 {{ data.attempts }} 次</span>
        <span class="k">外部调用</span><span class="v">{{ data.external_calls }} 次<span v-if="data.errors" style="color: var(--bad)"> · 失败 {{ data.errors }}</span></span>
        <span class="k">Token</span><span class="v mono">入 {{ fmtInt(data.tokens_in) }} / 出 {{ fmtInt(data.tokens_out) }}（估算 {{ fmtInt(data.tokens) }}）</span>
        <span class="k">Provider</span><span class="v mono">{{ data.provider || '—' }}</span>
      </div>
      <div v-if="data.error" style="margin-top: 12px; color: var(--bad)" class="small mono">{{ data.error }}</div>
      <div v-if="checks.length" class="chip-list" style="margin-top: 12px">
        <span v-for="c in checks" :key="c" class="chip">{{ c }}</span>
      </div>
    </div>

    <div class="card" style="margin-bottom: 14px" v-if="data.question">
      <div class="card-head" style="padding: 0 0 10px; border: 0">用户问题</div>
      <div class="answer">{{ data.question }}</div>
      <div v-if="data.answer" class="divider"></div>
      <div v-if="data.answer" class="card-head" style="padding: 0 0 10px; border: 0">最终回答</div>
      <div v-if="data.answer" class="answer rich" style="font-size: 13.5px" v-html="renderAnswer(data.answer)"></div>
      <div v-if="citations.length" class="chip-list" style="margin-top: 12px">
        <span v-for="c in citations" :key="c" class="chip">{{ c }}</span>
      </div>
    </div>

    <div class="card tight" style="margin-bottom: 14px">
      <div class="card-head">
        调用瀑布
        <span class="hint">{{ spans.length }} 个 span · 括号为占总时长比例</span>
      </div>
      <div v-if="!spans.length" class="empty">这次运行没有内部 span（可能是超范围拦截或纯编排）</div>
      <div v-else style="padding: 6px 0">
        <div v-for="s in spans" :key="s.id">
          <div class="wf-row" @click="open[s.id] = !open[s.id]">
            <div class="wf-name" :style="{ paddingLeft: 14 + (s.depth || 0) * 16 + 'px' }">
              <span class="tag" :class="typeTag(s.type)">{{ s.type }}</span>
              <span class="mono small" style="margin-left: 8px; color: var(--text)">{{ s.name }}</span>
              <span v-if="s.status !== 'ok'" class="tag bad" style="margin-left: 6px">失败</span>
              <span v-if="s.status_code" class="tag neutral" style="margin-left: 6px">{{ s.status_code }}</span>
            </div>
            <div class="wf-track">
              <div class="wf-bar" :class="s.status === 'ok' ? '' : 'bad'" :style="barStyle(s)"></div>
            </div>
            <div class="wf-ms mono small dim">{{ fmtMs(s.latency_ms) }}</div>
          </div>
          <div v-if="open[s.id]" class="wf-io">
            <div class="small dim" style="margin-bottom: 6px">
              输入<span v-if="s.request_chars"> · {{ fmtInt(s.request_chars) }} 字符</span>
              <span v-if="s.truncated" class="tag warn" style="margin-left: 6px">已截断</span>
            </div>
            <pre class="pre" style="max-height: 260px">{{ pretty(s.request) }}</pre>
            <div class="small dim" style="margin: 10px 0 6px">
              输出<span v-if="s.response_chars"> · {{ fmtInt(s.response_chars) }} 字符</span>
              <span v-if="s.input_tokens" class="tag neutral" style="margin-left: 6px">入 {{ s.input_tokens }}</span>
              <span v-if="s.output_tokens" class="tag neutral" style="margin-left: 4px">出 {{ s.output_tokens }}</span>
            </div>
            <pre class="pre" style="max-height: 320px">{{ pretty(s.response) }}</pre>
            <div v-if="s.error" class="small mono" style="color: var(--bad); margin-top: 8px">{{ s.error }}</div>
          </div>
        </div>
      </div>
    </div>

    <div class="card tight">
      <div class="card-head">编排事件 <span class="hint">{{ events.length }} 条 · 与 logs/traces.jsonl 同源</span></div>
      <div class="card-body">
        <div v-if="!events.length" class="empty">没有编排事件</div>
        <div v-else class="timeline">
          <div v-for="e in events" :key="e.seq" class="tl-item" :class="cls(e)">
            <div>
              <span class="t">{{ (e.ts || 0).toFixed(2) }}s</span>
              <b style="color: var(--text); font-size: 12.5px">{{ EVENT_LABEL[e.event] || e.event }}</b>
              <span class="mono dim" style="font-size: 11px; margin-left: 8px">#{{ e.seq }}</span>
            </div>
            <div class="msg mono" style="font-size: 11.5px; margin-top: 2px; word-break: break-all">{{ payloadOf(e) }}</div>
          </div>
        </div>
      </div>
    </div>
  </template>
</template>
