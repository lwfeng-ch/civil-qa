<script setup>
import { onMounted, onBeforeUnmount, ref, computed } from 'vue'
import { api, openStream, statusMeta, fmtNum } from '../api'

const question = ref('房东不退押金怎么办？')
const mode = ref('normal')
const scenarios = ref([])
const running = ref(false)
const events = ref([])
const result = ref(null)
const error = ref('')
const startedAt = ref(0)
const elapsed = ref(0)
const showJson = ref(false)
let es = null
let timer = null

const examples = [
  '定金和订金有什么区别？',
  '房东不退押金怎么办？',
  '借款没有写借条还能要回来吗？',
  '楼上装修噪音扰民怎么办？',
  '合同里同时约定违约金和定金，怎么适用？'
]

const modeHint = computed(() => scenarios.value.find(s => s.mode === mode.value)?.desc || '')

function renderAnswer(text) {
  const esc = (text || '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  return esc
    .replace(/&lt;ref id="([^"]+)"\/&gt;/g, '<span class="ref">［$1］</span>')
    .replace(/\n/g, '<br>')
}

function pushEvent(name, data) {
  events.value.push({ name, data, at: (Date.now() - startedAt.value) / 1000 })
}

function labelOf(name) {
  return {
    intent: '查询理解',
    decision: '模型决策',
    search: '执行检索',
    evidence_delta: '证据入池',
    verify: '确定性验收',
    gate_triggered: '门控触发',
    blocked: '超范围拦截'
  }[name] || name
}

function detailOf(e) {
  const d = e.data || {}
  if (e.name === 'intent') return `编先验 ${(d.domains || []).map(x => x.name).join('、') || '无'}　章 ${(d.chapters || []).join('、') || '无'}`
  if (e.name === 'decision') return `${d.tool || '—'}${d.valid === false ? '（' + (d.error || '非法输出') + '）' : ''}`
  if (e.name === 'search') return `「${d.query}」命中 ${(d.hits || []).length} 条`
  if (e.name === 'evidence_delta') return `新增 ${d.new} 条，无进展轮次 ${d.no_progress_rounds}`
  if (e.name === 'verify') return `${d.status} · ${d.step} ${d.stripped?.length ? '· 剥离 ' + d.stripped.length : ''}`
  if (e.name === 'gate_triggered') return `${d.gate}：${d.reason}`
  if (e.name === 'blocked') return d.reason || ''
  return ''
}

function evClass(e) {
  if (e.name === 'verify') return e.data.status === 'pass' ? 'ok' : 'warn'
  if (e.name === 'gate_triggered' || e.name === 'blocked') return 'bad'
  if (e.name === 'decision' && e.data.valid === false) return 'bad'
  return ''
}

function reset() {
  events.value = []
  result.value = null
  error.value = ''
  showJson.value = false
}

function stop() {
  if (es) { es.close(); es = null }
  running.value = false
  if (timer) { clearInterval(timer); timer = null }
}

function run() {
  const q = question.value.trim()
  if (!q || running.value) return
  reset()
  running.value = true
  startedAt.value = Date.now()
  elapsed.value = 0
  timer = setInterval(() => { elapsed.value = (Date.now() - startedAt.value) / 1000 }, 100)

  es = openStream(
    `/ask/stream?question=${encodeURIComponent(q)}&mode=${mode.value}`,
    {
      onEvent: (name, data) => {
        if (name === 'row') return
        pushEvent(name, data)
      },
      onResult: (data) => { result.value = data },
      onError: (msg) => { error.value = msg },
      onDone: () => {
        running.value = false
        if (timer) { clearInterval(timer); timer = null }
        es = null
      }
    }
  )
}

onMounted(async () => {
  try { scenarios.value = await api.scenarios() } catch (e) { error.value = e.message }
})

onBeforeUnmount(stop)
</script>

<template>
  <div class="card">
    <label class="field">用户问题</label>
    <textarea v-model="question" class="textarea" placeholder="用日常语言描述民事法律问题…" @keydown.ctrl.enter="run"></textarea>

    <div class="chip-list" style="margin-top: 10px">
      <span v-for="ex in examples" :key="ex" class="chip" @click="question = ex">{{ ex }}</span>
    </div>

    <div class="divider"></div>

    <div class="row wrap">
      <div style="width: 220px">
        <label class="field">驱动模式</label>
        <select v-model="mode" class="select">
          <option v-for="s in scenarios" :key="s.mode" :value="s.mode">{{ s.label }} · {{ s.mode }}</option>
        </select>
      </div>
      <div class="spacer"></div>
      <span v-if="running" class="small dim mono">{{ elapsed.toFixed(1) }}s</span>
      <button class="btn" :disabled="!running" @click="stop">中止</button>
      <button class="btn primary" :disabled="running || !question.trim()" @click="run">
        {{ running ? '运行中…' : '开始问答' }}
      </button>
    </div>
    <div class="small dim" style="margin-top: 8px">{{ modeHint }}</div>
  </div>

  <div v-if="error" class="card" style="margin-top: 14px; border-color: rgba(207,107,107,.35)">
    <span class="tag bad">错误</span> <span class="muted small">{{ error }}</span>
  </div>

  <div class="split" style="margin-top: 14px">
    <div class="card tight">
      <div class="card-head">决策过程 <span class="hint">{{ events.length }} 个事件</span></div>
      <div class="card-body" style="min-height: 180px">
        <div v-if="!events.length" class="empty">尚未运行</div>
        <div v-else class="timeline">
          <div v-for="(e, i) in events" :key="i" class="tl-item" :class="evClass(e)">
            <span class="t">{{ e.at.toFixed(2) }}s</span>
            <span class="msg"><b>{{ labelOf(e.name) }}</b>　{{ detailOf(e) }}</span>
          </div>
        </div>
      </div>
    </div>

    <div class="card tight">
      <div class="card-head">
        验收结果
        <span v-if="result" class="tag" :class="statusMeta(result.status).cls">{{ statusMeta(result.status).text }}</span>
      </div>
      <div class="card-body">
        <div v-if="!result" class="empty">等待结果</div>
        <template v-else>
          <div class="grid grid-3" style="gap: 10px; margin-bottom: 12px">
            <div><div class="label dim small">轮次</div><div class="mono">{{ result.rounds }}</div></div>
            <div><div class="label dim small">tokens</div><div class="mono">{{ result.tokens }}</div></div>
            <div><div class="label dim small">耗时</div><div class="mono">{{ result.elapsed_s }}s</div></div>
          </div>
          <div class="kv">
            <span class="k">会话</span><span class="v mono">{{ result.session_id }}</span>
            <span class="k">检查项</span><span class="v small">{{ (result.checks || []).join(' · ') || '—' }}</span>
            <span class="k" v-if="result.gate">门控</span><span class="v" v-if="result.gate">{{ result.gate }} — {{ result.gate_reason }}</span>
            <span class="k">证据池</span><span class="v small">{{ (result.evidence_ids || []).length }} 条</span>
          </div>
        </template>
      </div>
    </div>
  </div>

  <div v-if="result" class="card" style="margin-top: 14px">
    <div class="card-head">
      答案
      <button class="btn sm ghost" @click="showJson = !showJson">{{ showJson ? '看正文' : '看 JSON' }}</button>
    </div>
    <div class="card-body">
      <pre v-if="showJson" class="pre">{{ JSON.stringify(result, null, 2) }}</pre>
      <template v-else>
        <div class="answer" v-html="renderAnswer(result.answer)"></div>
        <div v-if="result.citations?.length" class="divider"></div>
        <div v-if="result.citations?.length">
          <div class="small dim" style="margin-bottom: 8px">引用条文（{{ result.citations.length }}）</div>
          <div v-for="c in result.citations" :key="c.article_id" style="padding: 8px 0; border-bottom: 1px solid var(--line-soft)">
            <div class="row" style="gap: 8px">
              <span class="tag accent">{{ c.article_id }}</span>
              <span class="small dim">{{ c.context }}</span>
            </div>
            <div class="small muted" style="margin-top: 3px">{{ c.snippet }}…</div>
          </div>
        </div>
        <div class="disclaimer">回答仅基于现行有效法条生成，不构成法律意见。</div>
      </template>
    </div>
  </div>
</template>
