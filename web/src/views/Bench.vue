<script setup>
import { onMounted, onBeforeUnmount, ref, computed, inject } from 'vue'
import { useRouter } from 'vue-router'
import { useAuth } from '../useAuth'
import { api, openStream, statusMeta, renderAnswer, fmtMs, fmtInt } from '../api'

const auth = useAuth()
const router = useRouter()
const session = inject('adminDebugSession')
const saved = session.value?.bench
const question = ref(session.value?.question || '房东不退押金怎么办？')
const mode = ref(saved?.mode || 'normal')
const submitted = ref(saved?.submitted || null)
const scenarios = ref([])
const running = ref(false)
const stopped = ref(saved?.stopped || false)
const events = ref(saved?.events || [])
const result = ref(saved?.result || null)
const error = ref(saved?.error || '')
const startedAt = ref(0)
const elapsed = ref(0)
const showJson = ref(false)
const scenarioErr = ref('')
let es = null
let timer = null
let generation = 0

function inspectQuestion() {
  const q = question.value.trim()
  if (running.value || !q || !auth.has('admin.retrieval')) return
  session.value = {
    question: q,
    bench: {
      mode: mode.value, submitted: submitted.value, result: result.value, events: events.value,
      stopped: stopped.value, error: error.value
    }
  }
  router.push('/admin/retrieval')
}

const changed = computed(() => submitted.value &&
  (question.value.trim() !== submitted.value.question || mode.value !== submitted.value.mode))
const verdict = computed(() => statusMeta(result.value?.status === 'pass' ? 'passed' : result.value?.status))

const examples = [
  '定金和订金有什么区别？',
  '房东不退押金怎么办？',
  '借款没有写借条还能要回来吗？',
  '楼上装修噪音扰民怎么办？',
  '合同里同时约定违约金和定金，怎么适用？'
]

const modeHint = computed(() => scenarios.value.find(s => s.mode === mode.value)?.desc || '')

function pushEvent(name, data) {
  events.value.push({ name, data, at: (Date.now() - startedAt.value) / 1000 })
}

function labelOf(name) {
  // 与问答页使用同一套步骤名称，避免同一件事在两页叫两个名字
  return {
    start: '收到问题',
    intent: '理解问题',
    decision: '选择下一步',
    search: '查找法条',
    evidence_delta: '补充法条',
    verify: '核对引用',
    gate_triggered: '暂停作答',
    blocked: '不在受理范围',
    nudge: '提醒尽快作答'
  }[name] || name
}

function detailOf(e) {
  const d = e.data || {}
  if (e.name === 'intent') {
    const law = (d.domains || []).map(x => x.name).join('、') || '未识别'
    const chap = (d.chapters || []).join('、') || '未识别'
    return `判断属于「${law}」，相关章节「${chap}」`
  }
  if (e.name === 'decision') {
    // tool 是内部动作名，映射成用户能懂的一步
    const TOOL = {
      submit_plan: '规划查找关键词',
      search_knowledge: '补充查找',
      submit_answer: '开始撰写回答'
    }
    const t = TOOL[d.tool] || d.tool || '—'
    return `${t}${d.valid === false ? '（本次输出未通过检查，已要求重试）' : ''}`
  }
  if (e.name === 'search') return `「${d.query}」找到 ${(d.hits || []).length} 条`
  if (e.name === 'evidence_delta') return `新增 ${d.new} 条，已连续 ${d.no_progress_rounds} 轮没有新发现`
  if (e.name === 'verify') {
    const VERDICT = { pass: '核对通过', fail: '未通过，需修改' }
    const head = VERDICT[d.status] || d.status
    const cut = d.stripped?.length ? ` · 删去 ${d.stripped.length} 处查不到出处的引用` : ''
    return head + cut
  }
  if (e.name === 'gate_triggered') return `${d.reason}`
  if (e.name === 'blocked') return d.reason || ''
  if (e.name === 'nudge') return `已查找 ${d.actions} 轮，要求尽快给出回答`
  return ''
}

// 判定语义保持与后端一致：验收不过 = warn，门控/越界/非法决策 = bad
function evClass(e) {
  if (e.name === 'verify') return e.data.status === 'pass' ? 'ok' : 'warn'
  if (e.name === 'gate_triggered' || e.name === 'blocked') return 'bad'
  if (e.name === 'decision' && e.data.valid === false) return 'bad'
  if (e.name === 'evidence_delta' && !e.data.new) return 'warn'
  return ''
}

function reset() {
  events.value = []
  result.value = null
  error.value = ''
  showJson.value = false
}

function clearTimer() {
  if (timer) { clearInterval(timer); timer = null }
}

function stop() {
  if (running.value && !result.value && !error.value) stopped.value = true
  generation++
  es?.close()
  es = null
  running.value = false
  clearTimer()
}

function run() {
  const q = question.value.trim()
  if (!q || running.value) return
  reset()
  stopped.value = false
  submitted.value = { question: q, mode: mode.value }
  running.value = true
  startedAt.value = Date.now()
  elapsed.value = 0
  clearTimer()
  timer = setInterval(() => { elapsed.value = (Date.now() - startedAt.value) / 1000 }, 100)

  // 关闭 EventSource 后，旧连接已排队的回调也不能改写新一轮。
  const current = ++generation
  try {
    es = openStream(
      `/ask/stream?question=${encodeURIComponent(q)}&mode=${encodeURIComponent(mode.value)}`,
      {
        onEvent(name, data) {
          if (current === generation && name !== 'row') pushEvent(name, data)
        },
        onResult(data) { if (current === generation) result.value = data },
        onError(msg) {
          if (current !== generation) return
          error.value = msg || '连接中断'
          stop()
        },
        onDone() {
          if (current !== generation) return
          if (!result.value) error.value = '连接已结束，未收到作答结果。'
          stop()
        }
      }
    )
  } catch (e) {
    error.value = e.message || '未能连接作答服务。'
    stop()
  }
}

onMounted(async () => {
  try {
    scenarios.value = await api.scenarios()
  } catch (e) {
    scenarioErr.value = e.message
  }
})

onBeforeUnmount(() => { stop() })
</script>

<template>
  <section class="card bench-form" aria-label="作答设置">
    <div class="row wrap between">
      <label for="bn-q">提问内容</label>
      <details class="examples">
        <summary>选择示例</summary>
        <div class="col" role="group" aria-label="示例问题">
          <button v-for="ex in examples" :key="ex" type="button" :disabled="running"
            @click="question = ex; $event.currentTarget.closest('details').open = false">{{ ex }}</button>
        </div>
      </details>
    </div>
    <textarea id="bn-q" v-model="question" class="textarea" placeholder="写下一个民事法律问题"
      :disabled="running" aria-keyshortcuts="Control+Enter Meta+Enter"
      @keydown.ctrl.enter.prevent="!$event.isComposing && run()" @keydown.meta.enter.prevent="!$event.isComposing && run()"></textarea>
    <div class="bench-controls">
      <div>
        <label class="field" for="bn-mode">作答方式</label>
        <select id="bn-mode" v-model="mode" class="select" :disabled="running || !scenarios.length">
          <option v-if="!scenarios.length" :value="mode">{{ mode === 'normal' ? '正常作答' : mode }}</option>
          <option v-for="s in scenarios" :key="s.mode" :value="s.mode">{{ s.label }}</option>
        </select>
      </div>
      <div class="row wrap">
        <button v-if="running" class="btn" @click="stop">停止接收</button>
        <template v-else>
          <button v-if="auth.has('admin.retrieval')" class="btn" :disabled="!question.trim()" @click="inspectQuestion">用此题检索</button>
          <button class="btn primary" :disabled="!question.trim()" title="Ctrl + Enter" @click="run">开始问答</button>
        </template>
      </div>
    </div>
    <p class="field-hint">{{ mode === 'auto' ? '按服务配置运行' : '脚本演示' }}<template v-if="modeHint"> · {{ modeHint }}</template></p>
    <div v-if="scenarioErr" class="state-err" role="alert">作答方式列表读取失败，保留当前方式。{{ scenarioErr }}</div>
    <div v-if="running" class="run-state">
      <span class="tag info" role="status">正在作答</span>
      <span class="mono small">{{ elapsed.toFixed(1) }} 秒 · {{ events.length }} 步</span>
      <span class="small muted">停止接收后，服务端可能继续作答。</span>
    </div>
    <p v-else-if="stopped" class="run-state small" role="status">已停止接收，服务端可能仍在作答。</p>
    <p v-if="changed" class="run-state small" role="status">
      下方为上次运行 · {{ scenarios.find(s => s.mode === submitted.mode)?.label || submitted.mode }} · {{ submitted.question }}
    </p>
  </section>
  <div v-if="error" class="state-err" role="alert" style="margin-top: var(--sp-3)">
    <strong>运行失败</strong> {{ error }}
  </div>

  <div v-if="result" class="bench-output">
    <section class="card tight">
      <header class="card-head">
        回答
        <button class="btn sm ghost" :aria-pressed="showJson" @click="showJson = !showJson">
          {{ showJson ? '查看正文' : '查看原始数据' }}
        </button>
      </header>
      <div class="card-body">
        <pre v-if="showJson" class="pre">{{ JSON.stringify(result, null, 2) }}</pre>
        <template v-else>
          <div v-if="result.answer" class="answer rich" v-html="renderAnswer(result.answer)"></div>
          <p v-else class="muted">没有交付回答正文。{{ result.gate_reason || verdict.text }}</p>
          <template v-if="result.citations?.length">
            <div class="divider"></div>
            <div class="card-sub">引用的法条（{{ result.citations.length }} 条）</div>
            <ul class="cite-list">
              <li v-for="c in result.citations" :key="c.id || c.article_id" class="cite-row">
                <router-link v-if="auth.has('admin.corpus') && (c.id || c.article_id)" class="cite-link"
                  :to="{ path: '/admin/corpus', query: { article: c.id || c.article_id } }">{{ c.id || c.article_id }} · 查原文</router-link>
                <strong v-else>{{ c.id || c.article_id }}</strong>
                <span class="small dim">{{ c.context }}</span>
                <p v-if="c.snippet" class="small muted cite-snippet">{{ c.snippet }}</p>
              </li>
            </ul>
          </template>
          <div class="disclaimer">回答仅供参考，不构成法律意见。具体个案请咨询执业律师。</div>
        </template>
      </div>
    </section>
    <section class="card tight">
      <header class="card-head">
        回答质量检查
        <span class="tag" role="status" :class="verdict.cls">{{ verdict.text }}</span>
      </header>
      <div class="card-body">
        <div class="kv">
          <span class="k">用时</span><span class="v">{{ fmtMs(result.elapsed_s == null ? null : Math.round(result.elapsed_s * 1000)) }}</span>
          <span class="k">查找轮次</span><span class="v">{{ result.rounds }}</span>
          <span class="k">消耗</span><span class="v">{{ fmtInt(result.tokens) }} token</span>
          <span class="k">找到的法条</span><span class="v">{{ (result.evidence_ids || []).length }} 条</span>
          <template v-if="result.gate">
            <span class="k">提前结束原因</span><span class="v warn-text">{{ result.gate_reason || result.gate }}</span>
          </template>
          <span class="k">检查结果</span><span class="v">{{ (result.checks || []).join(' · ') || '暂无检查项' }}</span>
          <span class="k">会话</span><span class="v mono">{{ result.session_id || '—' }}</span>
        </div>
        <router-link v-if="result.trace_id && auth.has('monitor.read')" class="btn sm trace-link"
          :to="'/obs/traces/' + encodeURIComponent(result.trace_id)">查看完整作答记录</router-link>
      </div>
    </section>
  </div>

  <details v-if="running || events.length" class="card bench-events" :open="running">
    <summary>作答过程 · {{ events.length }} 步</summary>
    <p v-if="!events.length" class="small muted">等待第一步…</p>
    <div v-else class="timeline">
      <div v-for="(e, i) in events" :key="i" class="tl-item" :class="evClass(e)">
        <span class="t">{{ e.at.toFixed(2) }}s</span>
        <span class="msg"><b>{{ labelOf(e.name) }}</b>　{{ detailOf(e) }}</span>
      </div>
    </div>
  </details>
</template>

<style scoped>
.bench-form { position: relative; }
.bench-form .textarea { margin: 8px 0 12px; min-height: 110px; font-size: 16px; line-height: 1.7; }
.examples summary, .bench-events summary { cursor: pointer; }
.examples summary { color: var(--accent); font-size: 14px; padding: 6px 0; }
.examples .col { position: absolute; z-index: 2; right: 16px; top: 56px; width: min(420px, calc(100% - 32px)); padding: 8px; gap: 0; background: var(--panel); border-radius: 18px; box-shadow: var(--shadow-3); }
.examples button { display: block; font: inherit; text-align: left; padding: 10px 12px; color: var(--text); background: transparent; border: 0; border-radius: 12px; cursor: pointer; }
.examples button:hover { background: var(--panel-2); }
.bench-controls { display: flex; gap: 12px; align-items: flex-end; justify-content: space-between; flex-wrap: wrap; }
.bench-controls > div:first-child { flex: 0 1 260px; min-width: 0; }
.bench-controls .btn { min-height: 42px; }
.bench-form .field-hint { font-size: 13px; margin-top: 10px; }
.bench-output { display: grid; gap: 16px; grid-template-columns: minmax(0, 1.8fr) minmax(260px, 1fr); align-items: start; margin-top: 16px; }
.bench-output .card { margin-top: 0; }
.bench-events, .trace-link, .bench-events .timeline { margin-top: 16px; }
.run-state { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; margin-top: 16px; padding: 12px; border-radius: 12px; background: var(--panel-2); }
.cite-list { list-style: none; }
.cite-row { padding: 8px 0; border-bottom: 1px solid var(--line-soft); }
.cite-row:last-child { border-bottom: 0; }
.cite-link { color: var(--accent); margin-right: 8px; }
.cite-snippet { margin-top: 3px; line-height: 1.8; }
@media (max-width: 760px) {
  .bench-output { grid-template-columns: minmax(0, 1fr); }
  .bench-controls { display: grid; grid-template-columns: minmax(0, 1fr); }
}
</style>
