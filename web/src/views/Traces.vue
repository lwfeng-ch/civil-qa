<script setup>
import { onMounted, ref, computed } from 'vue'
import { api, statusMeta } from '../api'

const sessions = ref([])
const current = ref(null)
const events = ref([])
const err = ref('')
const filter = ref('')
const loading = ref(false)

const filtered = computed(() => {
  const k = filter.value.trim().toLowerCase()
  if (!k) return sessions.value
  return sessions.value.filter(s =>
    (s.question || '').toLowerCase().includes(k) || (s.session || '').toLowerCase().includes(k)
  )
})

const eventLabel = {
  start: '开始', intent: '查询理解', decision: '模型决策', search: '检索',
  evidence_delta: '证据入池', verify: '验收', gate_triggered: '门控',
  blocked: '超范围', final: '结束'
}

function payloadOf(e) {
  const rest = { ...e }
  ;['ts', 'session', 'seq', 'event'].forEach(k => delete rest[k])
  const keys = Object.keys(rest)
  if (!keys.length) return ''
  return keys.map(k => {
    const v = rest[k]
    const s = typeof v === 'object' ? JSON.stringify(v) : String(v)
    return `${k}=${s.length > 70 ? s.slice(0, 70) + '…' : s}`
  }).join('  ')
}

function cls(e) {
  if (e.event === 'verify') return e.status === 'pass' ? 'ok' : 'warn'
  if (e.event === 'gate_triggered' || e.event === 'blocked') return 'bad'
  if (e.event === 'decision' && e.valid === false) return 'bad'
  return ''
}

async function open(sid) {
  loading.value = true
  err.value = ''
  try {
    const d = await api.trace(sid)
    current.value = sid
    events.value = d.events
  } catch (e) {
    err.value = e.message
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  try {
    sessions.value = (await api.traces()).sessions || []
    if (sessions.value.length) open(sessions.value[0].session)
  } catch (e) { err.value = e.message }
})
</script>

<template>
  <div class="split" style="grid-template-columns: 340px minmax(0, 1fr)">
    <div class="card tight">
      <div class="card-head">会话 <span class="hint">{{ filtered.length }}</span></div>
      <div style="padding: 10px 12px">
        <input v-model="filter" class="input" placeholder="搜索问题或会话号" />
      </div>
      <div style="max-height: 600px; overflow: auto">
        <div
          v-for="s in filtered"
          :key="s.session"
          style="padding: 10px 14px; border-top: 1px solid var(--line-soft); cursor: pointer"
          :style="current === s.session ? 'background: var(--accent-soft)' : ''"
          @click="open(s.session)"
        >
          <div class="row" style="justify-content: space-between; gap: 8px">
            <span class="mono small dim">{{ s.session }}</span>
            <span class="tag" :class="statusMeta(s.status).cls">{{ statusMeta(s.status).text }}</span>
          </div>
          <div class="small" style="color: var(--text); margin-top: 3px">{{ s.question || '—' }}</div>
          <div class="small dim">{{ s.rounds }} 轮 · {{ s.events }} 事件</div>
        </div>
        <div v-if="!filtered.length" class="empty">暂无轨迹</div>
      </div>
    </div>

    <div class="card tight">
      <div class="card-head">
        事件流
        <span class="hint" v-if="current">{{ current }} · {{ events.length }} 条</span>
      </div>
      <div v-if="err" class="empty">{{ err }}</div>
      <div v-else-if="loading" class="empty">加载中…</div>
      <div v-else class="card-body">
        <div v-if="!events.length" class="empty">选择左侧会话查看</div>
        <div v-else class="timeline">
          <div v-for="e in events" :key="e.seq" class="tl-item" :class="cls(e)">
            <div>
              <span class="t">{{ e.ts.toFixed(2) }}s</span>
              <b style="color: var(--text); font-size: 12.5px">{{ eventLabel[e.event] || e.event }}</b>
              <span class="mono dim" style="font-size: 11px; margin-left: 8px">#{{ e.seq }}</span>
            </div>
            <div class="msg mono" style="font-size: 11.5px; margin-top: 2px; word-break: break-all">{{ payloadOf(e) }}</div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
