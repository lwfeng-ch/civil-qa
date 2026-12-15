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
  { v: 'normal', label: '正常作答（基线）', note: '真实链路跑完整流程，用于基线跑分。' },
  { v: 'fabricate', label: '编造条号（应被拦截）', note: '模型编造不存在的条号，应由条文锚定拦下。' },
  { v: 'repealed', label: '引用废止法（应被拦截）', note: '引用《合同法》等已废止法律，应由时效守卫拦下。' },
  { v: 'no_answer', label: '违规拒答（应被打回）', note: '有依据却拒答，应被验收层打回重写。' },
  { v: 'auto', label: '真实模型', note: '走真实模型端点（需网络与 API Key）。' }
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
        <label class="field" for="ev-mode">驱动模式</label>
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

    <!-- 跑批进度：题数 + 百分比 + 已耗时，三样都在，才能判断「在跑」还是「卡住了」 -->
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
      <div class="field-hint">逐题结果会实时追加到下方表格；中止只停止后续题目，已跑完的保留。</div>
    </div>

    <div v-if="error" class="state-err" role="alert" style="margin-top: var(--sp-3)">
      <span class="strong">评测未完成</span>
      <span class="small">{{ error }}</span>
    </div>
  </div>

  <!-- ② 结果账本：六项指标 -->
  <div v-if="summary" class="card tight" style="margin-top: var(--sp-3)">
    <div class="card-head">
      汇总
      <span class="hint">{{ summary.n }} 题 · 模式 {{ summary.mode }} · 口径与 judge.py 一致</span>
    </div>
    <div class="card-body">
      <div class="grid grid-3">
        <div class="stat accent">
          <div class="label">完成率</div>
          <div class="value sm">{{ fmtPct(summary.completion_rate) }}</div>
          <div class="foot">{{ summary.n }} 题中通过验收并给出答案的比例</div>
        </div>
        <div class="stat">
          <div class="label">引用精确率 P</div>
          <div class="value sm">{{ fmtNum(summary.citation_precision, 2) }}</div>
          <div class="foot">|预测 ∩ gold| / |预测|，与 gold_articles 比对</div>
        </div>
        <div class="stat">
          <div class="label">引用召回率 R</div>
          <div class="value sm">{{ fmtNum(summary.citation_recall, 2) }}</div>
          <div class="foot">|预测 ∩ gold| / |gold|</div>
        </div>
        <div class="stat">
          <div class="label">拒答准确率</div>
          <div class="value sm">{{ fmtPct(summary.refusal_accuracy) }}</div>
          <div class="foot">
            分母 {{ fmtInt(summary.refusal_accuracy_denominator) }} 题（仅已自动判定）· 拦截率
            {{ fmtPct(summary.blocked_rate) }}
          </div>
        </div>
        <div class="stat">
          <div class="label">平均成本</div>
          <div class="value sm">{{ summary.avg_rounds }} 轮</div>
          <div class="foot">
            {{ fmtInt(summary.avg_tokens) }} tokens · {{ fmtMs((summary.avg_elapsed || 0) * 1000) }}
          </div>
        </div>
        <div class="stat">
          <div class="label">待人工核</div>
          <div class="value sm">{{ fmtInt(summary.n_refusal_needs_review) }}</div>
          <div class="foot">拒答题中两个信号都不可靠的题数，不计入准确率</div>
        </div>
      </div>
    </div>
  </div>

  <!-- ③ 逐题表 -->
  <div class="card tight" style="margin-top: var(--sp-3)">
    <div class="card-head">
      逐题结果
      <span class="hint">{{ rows.length }} / {{ total }} 题</span>
    </div>

    <div v-if="loadingQ" class="empty sm">正在读取评测题集…</div>
    <div v-else-if="!total" class="empty">
      评测集为空。<span class="mono">data/eval/questions.jsonl</span> 不存在或没有内容。
    </div>
    <div v-else-if="!rows.length" class="empty">
      尚未运行评测 · 共 {{ total }} 题。选择模式后点「开始评测」。
    </div>

    <div v-else class="table-scroll">
      <table class="table">
        <caption>P / R 为 0–1 比例，条形按满分 1.0 绘制</caption>
        <thead>
          <tr>
            <th class="num" style="width: 58px">题号</th>
            <th style="width: 96px">类型</th>
            <th>问题</th>
            <th style="width: 96px">状态</th>
            <th style="width: 128px">P</th>
            <th style="width: 128px">R</th>
            <th class="num" style="width: 62px">轮次</th>
            <th style="width: 150px">引用</th>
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
