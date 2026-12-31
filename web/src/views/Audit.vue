<script setup>
/**
 * 审计日志。
 *
 * 设计取舍：
 *   1. **actor 精确匹配**、`q` 模糊匹配 target/before/after。审计场景下「查 u:1 的
 *      全部动作」必须不能把 u:12 混进来，所以 actor 不做模糊——这条由后端保证，
 *      前端在输入框旁明确提示。
 *   2. 变更类记录（配置、授权、用户）展开 after 是主要动作，所以行可点开看完整
 *      before/after；不弹新页，避免丢掉当前筛选。
 *   3. 时间范围用固定档位而不是日期选择器：审计排障几乎总是「刚才」「今天」「本周」，
 *      日期选择器在这种场景下要多点两三次。
 */
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'

const items = ref([])
const total = ref(0)
const page = ref(1)
const size = ref(50)
const action = ref('')
const actor = ref('')
const result = ref('')
const q = ref('')
const hours = ref(24)
const loading = ref(false)
const err = ref('')
const actions = ref([])
const expanded = ref(null)

const RANGES = [
  { h: 1, label: '1 小时' },
  { h: 24, label: '24 小时' },
  { h: 24 * 7, label: '7 天' },
  { h: 0, label: '全部' }
]

const RESULT_LABEL = { ok: '成功', denied: '被拒', error: '异常' }

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / size.value)))

function fmt(ts) {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

async function loadActions() {
  try {
    const body = await api.auditActions()
    actions.value = body.items || []
  } catch (e) {
    actions.value = []
  }
}

async function load() {
  loading.value = true
  err.value = ''
  try {
    const body = await api.audit({
      action: action.value,
      actor: actor.value,
      result: result.value,
      q: q.value,
      hours: hours.value,
      page: page.value,
      size: size.value
    })
    items.value = body.items || []
    total.value = body.total || 0
  } catch (e) {
    err.value = e.message || '加载失败'
  } finally {
    loading.value = false
  }
}

function pick(h) {
  hours.value = h
  page.value = 1
  load()
}

function reset() {
  action.value = ''
  actor.value = ''
  result.value = ''
  q.value = ''
  hours.value = 24
  page.value = 1
  load()
}

function go(p) {
  if (p < 1 || p > totalPages.value) return
  page.value = p
  load()
}

function pretty(v) {
  if (!v) return '—'
  try {
    return JSON.stringify(JSON.parse(v), null, 2)
  } catch (e) {
    return v
  }
}

onMounted(async () => {
  await Promise.all([loadActions(), load()])
})
</script>

<template>
  <div class="stack">
    <section class="card tight">
      <div class="card-head">
        审计记录
        <span class="hint">共 {{ total }} 条</span>
      </div>
      <div class="card-body">
        <div class="row wrap toolbar">
          <div class="seg" role="group" aria-label="时间范围">
            <button
              v-for="r in RANGES"
              :key="r.h"
              :class="{ on: hours === r.h }"
              :aria-pressed="hours === r.h"
              @click="pick(r.h)"
            >{{ r.label }}</button>
          </div>
          <select v-model="action" aria-label="筛选动作" class="select" @change="page = 1; load()">
            <option value="">全部动作</option>
            <option v-for="a in actions" :key="a.action" :value="a.action">
              {{ a.action }}（{{ a.count }}）
            </option>
          </select>
          <select v-model="result" aria-label="筛选结果" class="select" @change="page = 1; load()">
            <option value="">全部结果</option>
            <option value="ok">成功</option>
            <option value="denied">被拒</option>
            <option value="error">异常</option>
          </select>
          <div class="search-field">
            <label for="audit-actor" class="field">操作者（精确匹配）</label>
            <input id="audit-actor" v-model="actor" class="input" placeholder="例如 u:1" @keyup.enter="page = 1; load()" />
          </div>
          <div class="search-field">
            <label for="audit-query" class="field">关键字</label>
            <input id="audit-query" v-model="q" class="input" placeholder="目标或变更内容" @keyup.enter="page = 1; load()" />
          </div>
          <button class="btn primary" @click="page = 1; load()">查询</button>
          <button class="btn ghost" @click="reset">重置</button>
        </div>

        <div v-if="err" class="state-err" role="alert">{{ err }}</div>
        <div v-if="loading" class="skeleton">加载中…</div>
        <div v-else-if="!items.length" class="empty sm">该条件下没有审计记录</div>
        <div v-else class="table-scroll">
          <table class="table">
            <thead>
              <tr>
                <th>时间</th>
                <th>动作</th>
                <th>操作者</th>
                <th>角色</th>
                <th>目标</th>
                <th>结果</th>
                <th>IP</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              <template v-for="r in items" :key="r.id">
                <tr>
                  <td class="dim xsmall nowrap">{{ fmt(r.ts) }}</td>
                  <td><span class="mono small">{{ r.action }}</span></td>
                  <td class="small">{{ r.actor }}</td>
                  <td class="small">{{ r.role }}</td>
                  <td class="small clip">{{ r.target || '—' }}</td>
                  <td>
                    <span class="tag" :class="r.result === 'ok' ? 'ok' : (r.result === 'denied' ? 'warn' : 'bad')">
                      {{ RESULT_LABEL[r.result] || r.result }}
                    </span>
                  </td>
                  <td class="dim xsmall">{{ r.ip || '—' }}</td>
                  <td>
                    <button
                      v-if="r.before || r.after"
                      class="btn sm ghost"
                      :aria-expanded="expanded === r.id"
                      @click="expanded = expanded === r.id ? null : r.id"
                    >{{ expanded === r.id ? '收起' : '详情' }}</button>
                  </td>
                </tr>
                <tr v-if="expanded === r.id" class="detail-row">
                  <td colspan="8">
                    <div class="split even">
                      <div>
                        <div class="field">变更前</div>
                        <pre class="pre cli">{{ pretty(r.before) }}</pre>
                      </div>
                      <div>
                        <div class="field">变更后</div>
                        <pre class="pre cli">{{ pretty(r.after) }}</pre>
                      </div>
                    </div>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
      </div>
      <div class="card-foot">
        <div class="pager">
          <button class="btn sm ghost" :disabled="page <= 1" @click="go(page - 1)">上一页</button>
          <span class="dim small">{{ page }} / {{ totalPages }}</span>
          <button class="btn sm ghost" :disabled="page >= totalPages" @click="go(page + 1)">下一页</button>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.stack { display: flex; flex-direction: column; gap: var(--sp-4); }
.toolbar { gap: var(--sp-2); align-items: flex-end; margin-bottom: var(--sp-4); }
.toolbar .select, .toolbar .search-field { min-width: 0; flex: 1 1 150px; }
.toolbar .select { width: auto; max-width: 100%; }
.toolbar .seg button { min-height: 36px; }
@media (max-width: 720px) {
  .toolbar .seg, .toolbar .search-field { flex-basis: 100%; }
  .toolbar .select { width: 100%; flex-basis: 46%; }
  .toolbar .seg button, .toolbar .btn { flex: 1; min-height: 44px; padding-inline: 4px; }
}
.mono { font-family: var(--font-mono); }
.nowrap { white-space: nowrap; }
.detail-row td { background: var(--bg-2); }
.detail-row .field {
  font-family: var(--font-mono);
  font-size: var(--fs-2xs);
  letter-spacing: 0.14em;
  color: var(--dim);
  margin-bottom: 6px;
}
.pre.cli { margin: 0; max-height: 220px; overflow: auto; }
</style>
