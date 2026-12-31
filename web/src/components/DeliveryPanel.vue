<script setup>
import { computed, onMounted, ref } from 'vue'
import { monitor, fmtTime, statusMeta } from '../api'

const rows = ref([])
const error = ref(false)
const loading = ref(false)
const filter = ref('all')
const ttl = ref(0)
const names = { queued: '排队', running: '执行中', cancelling: '取消中', cancelled: '已取消', completed: '已完成', failed: '失败' }
const reason = { empty: '空稿', no_citation: '缺少引用', number_anchor: '数值核对', basis_gap: '依据遗漏',
  issue_gap: '争点核对', too_many_refs: '引文超限', anchor_blocking: '条号核对', all_dangling: '引文不在证据中' }
const outcome = key => key === 'give_up' ? '暂未作答' : key ? statusMeta(key).text : '—'
const pending = r => r.status === 'completed' && !r.delivered
const problem = r => ['failed', 'cancelled'].includes(r.status) ||
  (r.status === 'completed' && (r.answer_status !== 'passed' || r.engine_status !== r.answer_status))
const filters = computed(() => [
  { value: 'all', label: '全部', rows: rows.value },
  { value: 'pending', label: '待回执', rows: rows.value.filter(pending) },
  { value: 'problem', label: '异常或未作答', rows: rows.value.filter(problem) },
  { value: 'retry', label: '有打回', rows: rows.value.filter(r => r.evidence?.verify_retries > 0) }
])
const visible = computed(() => filters.value.find(g => g.value === filter.value).rows)
function sessionLink(item) {
  const query = { session: item.session_id }
  if (item.message_id) query.message = String(item.message_id)
  return { path: '/obs/sessions', query }
}
async function refresh() {
  if (loading.value) return
  loading.value = true
  error.value = false
  try {
    const data = await monitor.deliveries(128)
    rows.value = data.items
    ttl.value = Math.round(data.ttl_s / 60)
  } catch {
    error.value = true
  } finally { loading.value = false }
}
onMounted(refresh)
</script>

<template>
  <section class="card deliveries" aria-label="问答交付核对">
    <div class="card-head">
      <h2>问答交付核对</h2>
      <span class="spacer"></span>
      <button type="button" class="btn sm" :disabled="loading" @click="refresh">{{ loading ? '更新中' : '刷新任务' }}</button>
    </div>
    <div class="card-body">
      <p v-if="error" class="state-err" role="alert">无法获取本进程的任务，请重试。</p>
      <template v-else>
        <p class="small muted">当前进程的近期任务<span v-if="ttl">，结束后最多保留 {{ ttl }} 分钟</span>。回执表示页面已处理结果。检索、回填与正式引用按每问不同条文计数。</p>
        <div v-if="rows.length" class="filters" role="group" aria-label="筛选任务">
          <button v-for="g in filters" :key="g.value" class="btn sm" :aria-pressed="filter === g.value"
                  @click="filter = g.value">{{ g.label }} {{ g.rows.length }}</button>
        </div>
        <p v-if="!loading && !visible.length" class="muted small" role="status">{{ rows.length ? '当前筛选没有任务。' : '从问答页发起一条咨询后，在这里刷新查看。' }}</p>
        <div v-if="visible.length" class="table-scroll" tabindex="0">
          <table class="table">
            <caption class="sr-only">问答任务的引擎、存储与页面回执</caption>
            <thead><tr><th>任务 / 时间</th><th>处理</th><th>引擎 → 最终</th><th>检索 / 回填 / 引用</th><th>验收打回</th><th>保存 / 回执</th><th>复核</th></tr></thead>
            <tbody>
              <tr v-for="r in visible" :key="r.job_id">
                <td><span class="mono" :title="r.job_id">{{ r.job_id.slice(0, 10) }}</span><small>{{ fmtTime(r.created_at) }}</small></td>
                <td><span class="tag" :class="problem(r) ? 'warn' : 'neutral'">{{ names[r.status] || r.status }}</span><small v-if="r.error">{{ r.error.message }}</small></td>
                <td>{{ outcome(r.engine_status) }} → {{ outcome(r.answer_status) }}</td>
                <td>{{ r.evidence?.retrieved ?? '—' }} / {{ r.evidence?.kept ?? '—' }} / {{ r.evidence?.cited ?? '—' }}</td>
                <td>{{ r.evidence?.verify_retries ?? '—' }}<small v-if="r.evidence?.reasons?.length">{{ r.evidence.reasons.map(k => reason[k] || k).join('、') }}</small></td>
                <td>{{ r.stored ? '已保存' : '—' }} / {{ r.delivered ? '已回执' : pending(r) ? '待回执' : '—' }}</td>
                <td>
                  <router-link v-if="r.stored" :to="sessionLink(r)">定位答复</router-link>
                  <router-link v-if="r.trace_id" :to="'/obs/traces/' + encodeURIComponent(r.trace_id)">查看链路</router-link>
                  <span v-if="!r.stored && !r.trace_id">—</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
    </div>
  </section>
</template>

<style scoped>
.deliveries { margin: 0 0 16px; min-width: 0; }
h2 { margin: 0; font-size: var(--fs-md); }
.filters { display: flex; flex-wrap: wrap; gap: 8px; margin: 12px 0; }
.filters [aria-pressed="true"] { background: var(--accent-soft); color: var(--accent); border-color: var(--accent); }
td { white-space: nowrap; }
td a { display: block; }
td small { display: block; font-size: var(--fs-xs); color: var(--muted); max-width: 185px; white-space: normal; overflow-wrap: anywhere; }
.table-scroll { max-height: 355px; overflow: auto; }
.card-body p { margin: 0 0 8px; line-height: 1.7; }
</style>
