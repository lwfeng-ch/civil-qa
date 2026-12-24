<script setup>
import { onMounted, ref } from 'vue'
import { codeLabel, eventLabel, eventStatus, percentage, searchLabel } from '../evalState.mjs'
import { evaluation as api } from '../api'
const props = defineProps({ id: String, position: Number })
const emit = defineEmits(['close'])
const dialog = ref(), detail = ref(null), error = ref('')
const labels = { gold: '标准条号', hits: '引用命中', missing: '未命中', key_points: '必含要点', key_points_missing: '缺失要点', must_not: '禁止出现', must_not_hit: '禁止项命中' }
const fields = {
  domains: '法域', top_domain: '主要法域', route: '检索路由', confidence: '置信度', chapters: '章节',
  explicit_articles: '明示条号', procedural: '程序性问题',
  reason: '原因', query: '检索词', queries: '检索计划', turn: '内部轮次', hits: '命中', new: '新增证据',
  total: '证据总数', kept: '保留条号', dropped: '舍弃条号', rank_first: '按排名优先',
  tool: '工具', step: '步骤', attempt: '尝试', valid: '有效', forced: '强制', checks: '检查',
  status: '状态', citations: '引用', gate: '门控', n: '次数', tokens: 'Token', rounds: '轮次',
  sources: '来源', no_progress_rounds: '无进展轮数',
  retrieval_status: '检索状态', vector_status: '向量检索', rerank_status: '精排'
}
const list = values => values?.join('；') || '—'
const seconds = value => Number.isFinite(value) ? value.toFixed(3) : '—'
function fieldValue(event, key, value) {
  if (event === 'search' && key.endsWith('_status')) return searchLabel(value)
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (key === 'status' && value) return eventStatus(event, value)
  return Array.isArray(value) ? list(value) : value ?? '—'
}
function answerText(answer) {
  if (!answer) return '无回答'
  const refTag = /<ref\s+id\s*=\s*"\s*(《[^"《》<>\r\n]+》)\s*#\s*(第[^"<>\r\n]+?条(?:之[^"\s<>]+)?)\s*"\s*\/?>/g
  let previousEnd = -1
  return answer.replace(refTag, (tag, law, article, offset) => {
    const separator = previousEnd >= 0 && !answer.slice(previousEnd, offset).trim() ? '、' : ''
    previousEnd = offset + tag.length
    return separator + law + article.replace(/\s+/g, '')
  }).replace(/^[ \t]*>[ \t]*(?=以上内容基于公开法条自动检索生成)/gm, '')
}
onMounted(async () => {
  dialog.value.showModal()
  try { detail.value = await api.get(`runs/${props.id}/rows/${props.position}`) }
  catch (e) { error.value = e.message }
})
</script>
<template>
  <dialog class="ev-drawer" ref="dialog" aria-label="逐题过程" @close="emit('close')">
    <div class="ev-line"><h3>第 {{ position }} 题 · 执行过程</h3><button class="btn" @click="dialog.close()">关闭</button></div>
    <p v-if="error" role="alert">{{ error }}</p><p v-else-if="!detail">正在读取本题过程…</p>
    <template v-else>
      <p>{{ detail.row.id }} · {{ detail.row.question }}</p>
      <div class="ev-scroll"><table><thead><tr><th>范围</th><th>引用准确度</th><th>引用覆盖度</th><th>要点覆盖率</th></tr></thead><tbody>
        <tr><td>本题</td><td>{{ percentage(detail.row.precision) }}</td><td>{{ percentage(detail.row.recall) }}</td><td>{{ percentage(detail.row.key_point_rate) }}</td></tr>
        <tr><td>累计 {{ detail.prefix.n }} 题</td><td>{{ percentage(detail.prefix.citation_precision) }} ({{ detail.prefix.denominators.precision }})</td><td>{{ percentage(detail.prefix.citation_recall) }} ({{ detail.prefix.denominators.recall }})</td><td>{{ percentage(detail.prefix.key_point_rate) }} ({{ detail.prefix.denominators.key_point_rate }})</td></tr>
      </tbody></table></div>
      <section v-for="turn in detail.turns" :key="turn.index" class="ev-panel">
        <h4>第 {{ turn.index }} 轮 · {{ turn.status ? `${codeLabel(turn.status)}（${turn.status}）` : '未执行' }}</h4><p>{{ turn.question }}</p>
        <p class="ev-hint">本轮检索 · {{ searchLabel(turn.retrieval_status) }}</p>
        <p class="ev-hint">本批过程标识　{{ turn.trace_id || '不可用' }}</p>
        <ol class="ev-timeline" style="list-style:none"><li v-for="(event, i) in turn.events" :key="i">
          <strong>{{ event.seq }} · {{ eventLabel(event.event) }}</strong> <small>{{ seconds(event.ts) }} 秒</small>
          <div v-for="(value, key) in event.fields" :key="key">{{ fields[key] || key }}　{{ fieldValue(event.event, key, value) }}</div>
        </li></ol>
        <p v-for="msg in turn.missing" :key="msg" class="ev-hint">{{ msg }}</p>
        <h4>本轮回答</h4><p class="ev-text">{{ answerText(turn.answer) }}</p><p>引用　{{ list(turn.citations) }}</p>
        <small>{{ turn.rounds ?? '—' }} 轮 · {{ turn.tokens ?? '—' }} Token · {{ seconds(turn.elapsed) }} 秒</small>
      </section>
      <h4>判分依据 · {{ detail.basis.ok === null ? '待人工核' : detail.basis.ok ? '合格' : '不合格' }}</h4>
      <p>预期　{{ detail.basis.refusal_expected ? '应拒答' : '可作答' }}</p>
      <p v-for="(label, key) in labels" :key="key">{{ label }}　{{ list(detail.basis[key]) }}</p>
      <p v-if="detail.row.stripped_count">已剔除 {{ detail.row.stripped_count }} 处悬空引用，可在原始检查项中复核。</p>
      <p v-else-if="detail.row.stripped_count == null" class="ev-hint">旧批次保留原始判定，引用修正未单列。</p>
      <p>失败原因　{{ detail.basis.defects?.map(code => `${codeLabel(code)}（${code}）`).join('；') || '无已归因的缺陷' }}</p><p>验收检查（原码）　{{ list(detail.row.checks) }}</p>
    </template>
  </dialog>
</template>
