<script setup>
/**
 * 评测集。
 *
 * 信息层级：
 *   ① 控制卡：模式选择（说明紧跟选择器）+ 运行/中止/导出；跑批期间给出进度条与已完成题数，
 *      而不是只有一句「评测中…」——100 题跑批可能要好几分钟，没有进度就无法判断是否卡死；
 *   ② 结果账本：六项指标用 `.stat` 细线账本，每个值带分母或口径脚注；
 *   ③ 逐题表：P/R 用 `.meter` 表达（0–1 是比例，条形比两位小数更容易扫），
 *      数值保留统一两位小数。
 */
import { onMounted, ref, computed, onBeforeUnmount } from 'vue'
import { api, openStream, statusMeta, fmtPct, fmtNum, fmtInt, fmtMs } from '../api'

const questions = ref([])
const mode = ref('normal')
const rows = ref([])
const summary = ref(null)
const running = ref(false)
const error = ref('')
const loadingQ = ref(true)
const startedAt = ref(0)
const elapsed = ref(0)
let es = null
let timer = null

const categoryLabel = {
  single: '单条检索',
  multi: '跨条综合',
  unanswerable: '无答案',
  smalltalk: '寒暄'
}

// 模式说明紧跟选择器：这些模式是「故意出错」的对照，选错会让人误以为系统坏了
const MODES = [
  { v: 'normal', label: '正常作答', note: '跑完整流程，作为对比基准。' },
  { v: 'fabricate', label: '故意编造条号', note: '让模型编一个不存在的条号，检验系统能否识别并拦下。' },
  { v: 'repealed', label: '故意引用已废止法律', note: '让模型引用《合同法》等已废止法律，检验系统能否识别失效条文。' },
  { v: 'no_answer', label: '故意拒答', note: '明明有法条依据却拒答，检验系统能否发现并要求重写。' },
  { v: 'auto', label: '接入真实模型', note: '使用在线模型作答（需已配置模型密钥）。' }
]
const modeNote = computed(() => MODES.find(m => m.v === mode.value)?.note || '')

const total = computed(() => questions.value.length)
const progress = computed(() => total.value ? Math.round(rows.value.length / total.value * 100) : 0)

function clearTimer() {
  if (timer) { clearInterval(timer); timer = null }
}

function run() {
  if (running.value) return
  rows.value = []
  summary.value = null
  error.value = ''
  running.value = true
  startedAt.value = Date.now()
  elapsed.value = 0
  clearTimer()
  timer = setInterval(() => { elapsed.value = (Date.now() - startedAt.value) / 1000 }, 200)

  es = openStream(`/eval/run?mode=${mode.value}`, {
    onEvent: (name, data) => { if (name === 'row') rows.value = [...rows.value, data] },
    onResult: (data) => { summary.value = data.summary || null },
    onError: (msg) => { error.value = msg; running.value = false; clearTimer() },
    onDone: () => { running.value = false; es = null; clearTimer() }
  })
}

function stop() {
  if (es) { es.close(); es = null }
  running.value = false
  clearTimer()
}

function exportJson() {
  const payload = { summary: summary.value, rows: rows.value }
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = `eval-${mode.value}-${Date.now()}.json`
  a.click()
  URL.revokeObjectURL(a.href)
}

onMounted(async () => {
  try {
    questions.value = (await api.evalQuestions()).items || []
  } catch (e) {
    error.value = e.message
  } finally {
    loadingQ.value = false
  }
})

onBeforeUnmount(() => { stop() })
</script>

<template>
  <!-- ① 控制卡 -->
  <div class="card">
    <div class="row wrap" style="align-items: flex-end">
      <div style="flex: 1 1 240px; min-width: 0; max-width: 340px">
        <label class="field" for="ev-mode">评测方式</label>
        <select id="ev-mode" v-model="mode" class="select" :disabled="running">
          <option v-for="m in MODES" :key="m.v" :value="m.v">{{ m.label }}</option>
        </select>
      </div>
      <span class="spacer"></span>
      <button class="btn" :disabled="!running" @click="stop">中止</button>
      <button class="btn" :disabled="!rows.length" @click="exportJson">导出 JSON</button>
      <button class="btn primary" :disabled="running || !total" @click="run">
        {{ running ? '评测中…' : '开始评测' }}
      </button>
    </div>

    <div class="field-hint">{{ modeNote }}</div>

    <!-- 进度：题数 + 百分比 + 已耗时，三样都在，才能判断「在跑」还是「卡住了」 -->
    <div v-if="running" class="run-progress" role="status">
      <div class="row between" style="margin-bottom: var(--sp-1)">
        <span class="small">
          <span class="tag info">进行中</span>
          <span class="mono strong" style="margin-left: var(--sp-2)">{{ rows.length }} / {{ total }} 题</span>
          <span class="dim">（{{ progress }}%）</span>
        </span>
        <span class="small mono dim">{{ elapsed.toFixed(1) }}s</span>
      </div>
      <div class="bar-track">
        <div class="bar-fill" :style="{ width: progress + '%' }"></div>
      </div>
      <div class="field-hint">每题结果会实时出现在下方表格；点「中止」只停止后续题目，已完成的保留。</div>
    </div>

    <div v-if="error" class="state-err" role="alert" style="margin-top: var(--sp-3)">
      <span class="strong">评测未完成</span>
      <span class="small">{{ error }}</span>
    </div>
  </div>

  <!-- ② 结果账本：六项指标 -->
  <div v-if="summary" class="card tight" style="margin-top: var(--sp-3)">
    <div class="card-head">
      评测汇总
      <span class="hint">共 {{ summary.n }} 题 · 方式：{{ summary.mode }}</span>
    </div>
    <div class="card-body">
      <div class="grid grid-3">
        <div class="stat accent">
          <div class="label">答出的比例</div>
          <div class="value sm">{{ fmtPct(summary.completion_rate) }}</div>
          <div class="foot">{{ summary.n }} 题中，通过质量检查并给出答案的比例</div>
        </div>
        <div class="stat">
          <div class="label">引用准确度</div>
          <div class="value sm">{{ fmtNum(summary.citation_precision, 2) }}</div>
          <div class="foot">系统给出的条号中，正确条号所占比例（越接近 1 越准）</div>
        </div>
        <div class="stat">
          <div class="label">引用覆盖度</div>
          <div class="value sm">{{ fmtNum(summary.citation_recall, 2) }}</div>
          <div class="foot">标准答案应有的条号中，系统找出来的比例（越接近 1 越全）</div>
        </div>
        <div class="stat">
          <div class="label">该拒答时拒答</div>
          <div class="value sm">{{ fmtPct(summary.refusal_accuracy) }}</div>
          <div class="foot">
            基于可自动判定的 {{ fmtInt(summary.refusal_accuracy_denominator) }} 题 · 问题超出范围并被拦下
            {{ fmtPct(summary.blocked_rate) }}
          </div>
        </div>
        <div class="stat">
          <div class="label">平均作答成本</div>
          <div class="value sm">{{ summary.avg_rounds }} 轮查找</div>
          <div class="foot">
            消耗 {{ fmtInt(summary.avg_tokens) }} 个单位 · 用时 {{ fmtMs((summary.avg_elapsed || 0) * 1000) }}
          </div>
        </div>
        <div class="stat">
          <div class="label">待人工复核</div>
          <div class="value sm">{{ fmtInt(summary.n_refusal_needs_review) }}</div>
          <div class="foot">这些题系统无法自动判断对错，未计入上面的准确率</div>
        </div>
      </div>
    </div>
  </div>

  <!-- ③ 逐题表 -->
  <div class="card tight" style="margin-top: var(--sp-3)">
    <div class="card-head">
      每题结果
      <span class="hint">已完成 {{ rows.length }} / {{ total }} 题</span>
    </div>

    <div v-if="loadingQ" class="empty sm">正在读取评测题目…</div>
    <div v-else-if="!total" class="empty">
      还没有可用的评测题目，请联系管理员导入题集。
    </div>
    <div v-else-if="!rows.length" class="empty">
      尚未开始 · 共 {{ total }} 题。选择评测方式后点「开始评测」。
    </div>

    <div v-else class="table-scroll">
      <table class="table">
        <caption>准确度与覆盖度为 0–1 之间的小数，条形以 1.0 为满分</caption>
        <thead>
          <tr>
            <th class="num" style="width: 58px">题号</th>
            <th style="width: 96px">题型</th>
            <th>问题</th>
            <th style="width: 96px">结果</th>
            <th style="width: 128px">准确度</th>
            <th style="width: 128px">覆盖度</th>
            <th class="num" style="width: 62px">查找轮次</th>
            <th style="width: 150px">引用的法条</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in rows" :key="r.id">
            <td class="num mono dim">{{ r.id }}</td>
            <td><span class="tag neutral">{{ categoryLabel[r.category] || r.category }}</span></td>
            <td class="strong">{{ r.question }}</td>
            <td><span class="tag" :class="statusMeta(r.status).cls">{{ statusMeta(r.status).text }}</span></td>
            <td>
              <div v-if="r.precision === null || r.precision === undefined" class="mono dim">—</div>
              <div v-else class="meter">
                <div class="bar-track">
                  <div class="bar-fill" :style="{ width: Math.min(100, r.precision * 100) + '%' }"></div>
                </div>
                <span class="val">{{ r.precision.toFixed(2) }}</span>
              </div>
            </td>
            <td>
              <div v-if="r.recall === null || r.recall === undefined" class="mono dim">—</div>
              <div v-else class="meter">
                <div class="bar-track">
                  <div class="bar-fill" :style="{ width: Math.min(100, r.recall * 100) + '%' }"></div>
                </div>
                <span class="val">{{ r.recall.toFixed(2) }}</span>
              </div>
            </td>
            <td class="num mono">{{ r.rounds }}</td>
            <td class="small mono dim">
              {{ (r.citations || []).map(c => String(c).split('#')[1]).filter(Boolean).join(', ') || '—' }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<style scoped>
/* 只做版式，零色值 */
.run-progress { margin-top: var(--sp-3); }
</style>
