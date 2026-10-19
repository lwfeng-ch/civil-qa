<script setup>
import { onMounted, ref, computed } from 'vue'
import { api, openStream, statusMeta, fmtPct, fmtNum } from '../api'

const questions = ref([])
const mode = ref('normal')
const rows = ref([])
const summary = ref(null)
const running = ref(false)
const error = ref('')
let es = null

const categoryLabel = {
  single: '单条检索',
  multi: '跨条综合',
  unanswerable: '无答案',
  smalltalk: '寒暄'
}

const progress = computed(() => questions.value.length
  ? Math.round(rows.value.length / questions.value.length * 100)
  : 0)

function run() {
  if (running.value) return
  rows.value = []
  summary.value = null
  error.value = ''
  running.value = true
  es = openStream(`/eval/run?mode=${mode.value}`, {
    onEvent: (name, data) => { if (name === 'row') rows.value.push(data) },
    onResult: (data) => { summary.value = data.summary || null },
    onError: (msg) => { error.value = msg; running.value = false },
    onDone: () => { running.value = false; es = null }
  })
}

function stop() {
  if (es) { es.close(); es = null }
  running.value = false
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
  try { questions.value = (await api.evalQuestions()).items } catch (e) { error.value = e.message }
})
</script>

<template>
  <div class="card">
    <div class="row wrap">
      <div style="width: 240px">
        <label class="field">驱动模式</label>
        <select v-model="mode" class="select">
          <option value="normal">正常作答（基线）</option>
          <option value="fabricate">编造条号（应被拦截）</option>
          <option value="repealed">引用废止法（应被拦截）</option>
          <option value="no_answer">违规拒答（应被打回）</option>
          <option value="auto">真实模型</option>
        </select>
      </div>
      <div class="spacer"></div>
      <button class="btn" :disabled="!running" @click="stop">中止</button>
      <button class="btn" :disabled="!rows.length" @click="exportJson">导出 JSON</button>
      <button class="btn primary" :disabled="running" @click="run">{{ running ? '评测中…' : '开始评测' }}</button>
    </div>
    <div v-if="running" style="margin-top: 12px">
      <div class="bar-track"><div class="bar-fill" :style="{ width: progress + '%' }"></div></div>
      <div class="small dim" style="margin-top: 6px">{{ rows.length }} / {{ questions.length }} 题</div>
    </div>
    <div v-if="error" class="small" style="color: var(--bad); margin-top: 10px">{{ error }}</div>
  </div>

  <div v-if="summary" class="grid grid-4" style="margin-top: 14px">
    <div class="stat accent">
      <div class="label">完成率</div>
      <div class="value">{{ fmtPct(summary.completion_rate) }}</div>
      <div class="foot">{{ summary.n }} 题 · 模式 {{ summary.mode }}</div>
    </div>
    <div class="stat">
      <div class="label">引用精确率 / 召回率</div>
      <div class="value" style="font-size: 21px">{{ fmtNum(summary.citation_precision, 2) }} / {{ fmtNum(summary.citation_recall, 2) }}</div>
      <div class="foot">与 gold_articles 比对</div>
    </div>
    <div class="stat">
      <div class="label">拒答准确率</div>
      <div class="value">{{ fmtPct(summary.refusal_accuracy) }}</div>
      <div class="foot">拦截率 {{ fmtPct(summary.blocked_rate) }}</div>
    </div>
    <div class="stat">
      <div class="label">平均成本</div>
      <div class="value" style="font-size: 21px">{{ summary.avg_rounds }} 轮</div>
      <div class="foot">{{ summary.avg_tokens }} tokens · {{ summary.avg_elapsed }}s</div>
    </div>
  </div>

  <div class="card tight" style="margin-top: 14px">
    <div class="card-head">逐题结果 <span class="hint">点击行可在测试台复现</span></div>
    <table class="table">
      <thead>
        <tr>
          <th style="width: 56px">题号</th>
          <th style="width: 90px">类型</th>
          <th>问题</th>
          <th style="width: 96px">状态</th>
          <th class="num" style="width: 70px">P</th>
          <th class="num" style="width: 70px">R</th>
          <th class="num" style="width: 60px">轮次</th>
          <th>引用</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="r in rows" :key="r.id">
          <td class="mono dim">{{ r.id }}</td>
          <td><span class="tag neutral">{{ categoryLabel[r.category] || r.category }}</span></td>
          <td class="strong">{{ r.question }}</td>
          <td><span class="tag" :class="statusMeta(r.status).cls">{{ statusMeta(r.status).text }}</span></td>
          <td class="num mono" :style="{ color: r.precision >= 0.5 ? 'var(--ok)' : 'var(--muted)' }">{{ r.precision.toFixed(2) }}</td>
          <td class="num mono" :style="{ color: r.recall >= 0.5 ? 'var(--ok)' : 'var(--muted)' }">{{ r.recall.toFixed(2) }}</td>
          <td class="num mono">{{ r.rounds }}</td>
          <td class="small mono dim">{{ r.citations.map(c => c.split('#')[1]).join(', ') || '—' }}</td>
        </tr>
      </tbody>
    </table>
    <div v-if="!rows.length" class="empty">尚未运行评测 · 共 {{ questions.length }} 题</div>
  </div>
</template>
