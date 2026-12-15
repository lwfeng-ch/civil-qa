<script setup>
/**
 * 问答测试台。
 *
 * 信息层级（改造前「输入区 / 决策过程 / 验收结果 / 答案」四块几乎等权，
 * 读者看不出「先输入、再看过程、最后看答案」这条顺序）：
 *   ① 输入卡：问题 + 模式（模式说明紧跟选择器）+ 示例 chip + 运行态（正在跑 / 已跑 12.3s）；
 *   ② 双栏：左「决策过程时间轴」、右「验收结果」——过程是事实流，判定是对它的结论；
 *   ③ 答案区：正文 + 引用条文 + 免责声明，最后才是它，因为答案必须由过程与判定支撑。
 *
 * 语义不变：仍走 /ask/stream 的 SSE；事件判定 cls 逻辑（evClass）原样保留。
 */
import { onMounted, onBeforeUnmount, ref, computed } from 'vue'
import { api, openStream, statusMeta, renderAnswer, fmtMs, fmtInt } from '../api'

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
const scenarioErr = ref('')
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

function pushEvent(name, data) {
  events.value.push({ name, data, at: (Date.now() - startedAt.value) / 1000 })
}

function labelOf(name) {
  return {
    start: '受理问题',
    intent: '查询理解',
    decision: '模型决策',
    search: '执行检索',
    evidence_delta: '证据入池',
    verify: '确定性验收',
    gate_triggered: '门控触发',
    blocked: '超范围拦截',
    nudge: '预算提醒'
  }[name] || name
}

function detailOf(e) {
  const d = e.data || {}
  if (e.name === 'intent') {
    return `编先验 ${(d.domains || []).map(x => x.name).join('、') || '无'}　章 ${(d.chapters || []).join('、') || '无'}`
  }
  if (e.name === 'decision') {
    return `${d.tool || '—'}${d.valid === false ? '（' + (d.error || '非法输出') + '）' : ''}`
  }
  if (e.name === 'search') return `「${d.query}」命中 ${(d.hits || []).length} 条`
  if (e.name === 'evidence_delta') return `新增 ${d.new} 条，无进展轮次 ${d.no_progress_rounds}`
  if (e.name === 'verify') {
    return `${d.status} · ${d.step} ${d.stripped?.length ? '· 剥离 ' + d.stripped.length : ''}`
  }
  if (e.name === 'gate_triggered') return `${d.gate}：${d.reason}`
  if (e.name === 'blocked') return d.reason || ''
  if (e.name === 'nudge') return `已调用 ${d.actions} 次工具`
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
  if (es) { es.close(); es = null }
  running.value = false
  clearTimer()
}

function run() {
  const q = question.value.trim()
  if (!q || running.value) return
  reset()
  running.value = true
  startedAt.value = Date.now()
  elapsed.value = 0
  clearTimer()
  timer = setInterval(() => { elapsed.value = (Date.now() - startedAt.value) / 1000 }, 100)

  es = openStream(
    `/ask/stream?question=${encodeURIComponent(q)}&mode=${mode.value}`,
    {
      onEvent: (name, data) => {
        if (name === 'row') return
        pushEvent(name, data)
      },
      onResult: (data) => { result.value = data },
      onError: (msg) => { error.value = msg; running.value = false; clearTimer() },
      onDone: () => {
        running.value = false
        clearTimer()
        es = null
      }
    }
  )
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
  <!-- ① 输入卡 -->
  <div class="card">
    <label class="field" for="bn-q">用户问题</label>
    <textarea
      id="bn-q"
      v-model="question"
      class="textarea"
      placeholder="用日常语言描述民事法律问题…（Ctrl + Enter 直接运行）"
      :disabled="running"
      @keydown.ctrl.enter="run"
    ></textarea>

    <div class="chip-list" style="margin-top: var(--sp-2)">
      <button v-for="ex in examples" :key="ex" class="chip" :disabled="running" @click="question = ex">
        {{ ex }}
      </button>
    </div>

    <div class="divider"></div>

    <div class="row wrap" style="align-items: flex-end">
      <div style="flex: 0 1 260px; min-width: 180px">
        <label class="field" for="bn-mode">驱动模式</label>
        <select id="bn-mode" v-model="mode" class="select" :disabled="running">
          <option v-for="s in scenarios" :key="s.mode" :value="s.mode">{{ s.label }} · {{ s.mode }}</option>
        </select>
      </div>
      <span class="spacer"></span>
      <button class="btn" :disabled="!running" @click="stop">中止</button>
      <button class="btn primary" :disabled="running || !question.trim()" @click="run">
        {{ running ? '运行中…' : '开始问答' }}
      </button>
    </div>

    <!-- 模式说明紧跟选择器：不同模式是「故意让链路出错」的对照，选错会误判系统坏了 -->
    <div class="field-hint">
      {{ modeHint || '选择驱动模式后会显示它的用途。' }}
    </div>
    <div v-if="scenarioErr" class="state-err" role="alert" style="margin-top: var(--sp-3)">
      <span class="strong">模式列表加载失败</span>
      <span class="small">{{ scenarioErr }}（仍可用普通模式运行）</span>
    </div>

    <!-- 运行态：正在跑 / 已跑多少秒。没有这条，长首字延迟会被当成卡死 -->
    <div v-if="running" class="run-state" role="status">
      <span class="tag info">正在跑</span>
      <span class="mono strong" style="margin-left: var(--sp-2)">已跑 {{ elapsed.toFixed(1) }}s</span>
      <span class="dim small" style="margin-left: var(--sp-2)">{{ events.length }} 个事件</span>
      <span class="spacer"></span>
      <span class="small dim">真实模型首轮决策常需十几秒，不是卡住</span>
    </div>
    <div v-else-if="result" class="run-state">
      <span class="tag" :class="statusMeta(result.status).cls">{{ statusMeta(result.status).text }}</span>
      <span class="mono small dim" style="margin-left: var(--sp-2)">
        已跑 {{ result.elapsed_s }}s · {{ result.rounds }} 轮 · {{ fmtInt(result.tokens) }} tokens
      </span>
    </div>
  </div>

  <div v-if="error" class="state-err" role="alert" style="margin-top: var(--sp-3)">
    <span class="strong">运行失败</span>
    <span class="small">{{ error }}</span>
  </div>

  <!-- ② 双栏：决策过程（左） + 验收结果（右） -->
  <div class="split" style="margin-top: var(--sp-3)">
    <div class="card tight">
      <div class="card-head">
        决策过程
        <span class="hint">{{ events.length }} 个事件 · 时间轴按发生顺序</span>
      </div>
      <div class="card-body">
        <div v-if="!events.length" class="empty sm">
          尚未运行。点「开始问答」后，这里逐条显示受理、理解、检索、入池与验收。
        </div>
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
        <span v-if="result" class="tag" :class="statusMeta(result.status).cls">
          {{ statusMeta(result.status).text }}
        </span>
        <span v-else class="hint">确定性判定，不采信模型自评</span>
      </div>
      <div class="card-body">
        <div v-if="!result" class="empty sm">
          等待结果。验收层会逐条核对引用的条号、法名、原文与时效，四项都是代码判定。
        </div>
        <template v-else>
          <div class="grid grid-3" style="margin-bottom: var(--sp-3)">
            <div>
              <div class="xsmall dim">轮次</div>
              <div class="mono strong">{{ result.rounds }}</div>
            </div>
            <div>
              <div class="xsmall dim">tokens</div>
              <div class="mono strong">{{ fmtInt(result.tokens) }}</div>
            </div>
            <div>
              <div class="xsmall dim">耗时</div>
              <div class="mono strong">{{ fmtMs((result.elapsed_s || 0) * 1000) }}</div>
            </div>
          </div>
          <div class="kv">
            <span class="k">会话</span><span class="v mono small">{{ result.session_id }}</span>
            <span class="k">检查项</span>
            <span class="v small">{{ (result.checks || []).join(' · ') || '—' }}</span>
            <template v-if="result.gate">
              <span class="k">门控</span>
              <span class="v small warn-text">{{ result.gate }} — {{ result.gate_reason }}</span>
            </template>
            <span class="k">证据池</span>
            <span class="v small">{{ (result.evidence_ids || []).length }} 条</span>
          </div>
          <div v-if="result.trace_id" class="row" style="margin-top: var(--sp-3)">
            <router-link class="btn sm ghost" :to="`/obs/traces/${result.trace_id}`">查看执行链路 →</router-link>
          </div>
        </template>
      </div>
    </div>
  </div>

  <!-- ③ 答案区 -->
  <div v-if="result" class="card tight" style="margin-top: var(--sp-3)">
    <div class="card-head">
      答案
      <button class="btn sm ghost" @click="showJson = !showJson">
        {{ showJson ? '看正文' : '看 JSON' }}
      </button>
    </div>
    <div class="card-body">
      <pre v-if="showJson" class="pre">{{ JSON.stringify(result, null, 2) }}</pre>
      <template v-else>
        <div class="answer" v-html="renderAnswer(result.answer)"></div>

        <template v-if="result.citations?.length">
          <div class="divider"></div>
          <div class="card-sub">引用条文（{{ result.citations.length }}）</div>
          <ul class="cite-list">
            <li v-for="c in result.citations" :key="c.id || c.article_id" class="cite-row">
              <span class="tag accent mono">{{ c.id || c.article_id }}</span>
              <span class="small dim">{{ c.context }}</span>
              <div class="small muted cite-snippet">{{ c.snippet }}…</div>
            </li>
          </ul>
        </template>

        <div class="disclaimer">回答仅基于现行有效法条生成，不构成法律意见；具体个案请咨询执业律师。</div>
      </template>
    </div>
  </div>
</template>

<style scoped>
/* 只做版式，零色值 */
.run-state {
  display: flex;
  align-items: center;
  gap: var(--sp-1);
  flex-wrap: wrap;
  margin-top: var(--sp-3);
  padding-top: 10px;
  border-top: 1px solid var(--line-soft);
}

.cite-list { list-style: none; margin: 0; padding: 0; }
.cite-row { padding: 8px 0; border-bottom: 1px solid var(--line-soft); }
.cite-row:last-child { border-bottom: 0; }
.cite-snippet { margin-top: 3px; line-height: 1.8; }

@media (max-width: 720px) {
  .cite-row .tag { display: inline-block; margin-bottom: 4px; }
}
</style>
