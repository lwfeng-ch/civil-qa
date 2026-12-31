<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, renderAnswer } from '../api'
import { useAuth } from '../useAuth'
import { codeLabel } from '../evalState.mjs'
import { feedbackReason, filterFeedback } from '../feedbackState.mjs'
import EvalRegression from '../components/EvalRegression.vue'

const route = useRoute()
const router = useRouter()
const auth = useAuth()
const states = { open: '待审阅', accepted: '已采纳', rejected: '已驳回', all: '全部' }
const pageSize = 20
const status = ref('open'), query = ref(''), offset = ref(0), total = ref(0)
const rows = ref([]), selected = ref(null), note = ref('')
const loading = ref(false), saving = ref(false), stale = ref(false)
const loadError = ref(''), saveError = ref(''), notice = ref('')
const section = ref(null), search = ref(null)
const matches = computed(() => filterFeedback(rows.value, query.value))
const current = computed(() => matches.value.find(row => row.id === selected.value))
const pinned = computed(() => typeof route.query.feedback === 'string' && /^[1-9]\d*$/.test(route.query.feedback)
  ? route.query.feedback : '')
const canEvaluate = computed(() => auth.has('admin.eval'))
const canMonitor = computed(() => auth.has('monitor.read'))
let generation = 0
let disposed = false

function date(value) {
  return value ? new Date(value * 1000).toLocaleString('zh-CN', { hour12: false }) : '时间未知'
}
function citeId(c) {
  return typeof c === 'string' ? c : c?.article_id || c?.id || ''
}
function historyLabel(state) {
  return states[state] || '状态未知'
}
function select(row, focus = false) {
  if (focus && row?.id === selected.value) {
    section.value?.focus()
    return
  }
  selected.value = row?.id ?? null
  note.value = row?.review_note || ''
  stale.value = false
  saveError.value = ''
  if (focus) nextTick(() => section.value?.focus())
}
watch(query, () => {
  if (!current.value) select(matches.value[0])
})
async function load(state = status.value, start = offset.value, preferred = selected.value) {
  const token = ++generation
  const id = pinned.value
  loading.value = true
  loadError.value = ''
  status.value = id ? 'all' : state
  offset.value = start
  try {
    const data = await api.feedbackList(status.value, {
      offset: start, limit: pageSize, ...(id ? { feedback_id: id } : {})
    })
    if (token !== generation || disposed) return
    if (start > 0 && !data.items.length) {
      await load(state, Math.max(0, start - pageSize))
      return
    }
    rows.value = data.items
    total.value = data.total
    select(matches.value.find(r => r.id === preferred) || matches.value[0])
  } catch (e) {
    if (token !== generation || disposed) return
    loadError.value = e.message || '反馈读取失败，请重试。'
    rows.value = []
    total.value = 0
    select(null)
  } finally {
    if (token === generation) loading.value = false
  }
}
function changeState(state) {
  notice.value = query.value = ''
  status.value = state
  if (pinned.value) router.replace('/admin/feedback')
  else load(state, 0, null)
}
watch(pinned, () => { query.value = ''; load(status.value, 0, null) })
onMounted(() => load())
onBeforeUnmount(() => { disposed = true; generation++ })

function markStale(msg) {
  stale.value = true
  saveError.value = msg || '反馈已更新，请刷新后重新核对。'
}
async function refreshSelected(id) {
  if (disposed || current.value?.id !== id) return
  if (pinned.value) await load('all', 0, id)
  else await router.replace({ path: '/admin/feedback', query: { feedback: String(id) } })
}
async function review(decision) {
  const item = current.value
  if (!item || item.status !== 'open' || saving.value || loading.value || stale.value) return
  saving.value = true
  saveError.value = notice.value = ''
  try {
    await api.reviewFeedback(item.id, { status: decision, revision: item.revision, review_note: note.value.trim() })
    if (disposed || current.value?.id !== item.id) return
    notice.value = '反馈 #' + item.id + ' ' + states[decision] + '。'
    await refreshSelected(item.id)
  } catch (e) {
    if (e.status === 409) markStale(e.message)
    else saveError.value = e.message || '审阅提交失败，请重试。'
  } finally {
    saving.value = false
  }
}
function created(result) {
  notice.value = result.created ? '已创建回归题。请选择评测方式并手动开始跑批。' : '已找到本次反馈关联的回归题。'
  return refreshSelected(current.value?.id)
}
</script>

<template>
  <div class="feedback-view">
    <header class="tools">
      <div role="group" aria-label="按审阅状态筛选" class="tabs">
        <button v-for="(text,key) in states" :key="key" type="button" :disabled="saving || loading"
          :aria-pressed="!pinned && status === key" @click="changeState(key)">{{ text }}</button>
      </div>
      <div class="actions">
        <button class="btn" type="button" :disabled="saving || loading" @click="load()">刷新</button>
        <a class="btn" href="/api/feedback/export" download="已采纳反馈.jsonl">导出已采纳 JSONL</a>
      </div>
    </header>
    <div v-if="pinned" class="pinned">
      <button class="btn sm" :disabled="saving || loading" @click="changeState('open')">← 返回待审列表</button>
      <span>反馈 #{{ pinned }}</span>
    </div>
    <p v-if="notice" role="status" class="notice">{{ notice }}</p>
    <p v-if="loading" role="status" class="loading">正在读取反馈…</p>
    <div v-else-if="loadError" class="state-err" role="alert">{{ loadError }} <button class="btn" @click="load()">重试</button></div>
    <section v-else-if="!rows.length" class="card empty">
      <strong>{{ pinned ? '这条反馈已不可用' : status === 'open' ? '当前没有待审阅反馈' : '当前分类暂无反馈' }}</strong>
      <p v-if="!pinned && status === 'open'">用户在答复下选择“有帮助”或“没帮助”后，意见会出现在这里。</p>
      <button v-if="status !== 'all' || pinned" class="btn" @click="changeState('all')">查看全部反馈</button>
      <router-link v-else class="btn" to="/">打开问答页</router-link>
    </section>
    <div v-else class="workspace" :class="{ single: pinned }">
      <aside v-if="!pinned" aria-label="反馈列表" class="queue">
        <div class="queue-head">
          <label for="feedback-filter">{{ historyLabel(status) }} · 共 {{ total }} 条</label>
          <input id="feedback-filter" class="input" type="search" v-model="query" ref="search" :disabled="saving"
            placeholder="在本页搜索问题、原因或编号">
        </div>
        <div class="entries">
          <p v-if="!matches.length" class="nohit">本页无匹配结果。<button class="btn sm" @click="query = ''">清除搜索</button></p>
          <button v-for="row in matches" :key="row.id" class="entry" :aria-current="current?.id === row.id ? 'true' : undefined"
            type="button" :disabled="saving" @click="select(row, true)">
            <span class="entry-meta"><strong :class="row.rating === 1 ? 'ok-text' : 'warn-text'">{{ feedbackReason(row) }}</strong>
              <span>{{ historyLabel(row.status) }} · #{{ row.id }}</span>
            </span>
            <span class="entry-question">{{ row.question || '原问题已不可用' }}</span>
            <span class="entry-meta"><time>{{ date(row.created_at) }}</time><span v-if="row.regression">{{ row.regression.run_id ? '有复测' : '已建题' }}</span></span>
          </button>
        </div>
        <footer v-if="total > pageSize" class="pagination">
          <button type="button" class="btn sm" :disabled="saving || offset === 0" @click="load(status,offset-pageSize)">上一页</button>
          <span>{{ offset/pageSize+1 }} / {{ Math.ceil(total/pageSize) }}</span>
          <button type="button" class="btn sm" :disabled="saving || offset + pageSize >= total" @click="load(status,offset+pageSize)">下一页</button>
        </footer>
      </aside>
      <article v-if="current" :key="current.id + '-' + current.revision" ref="section" tabindex="-1" class="detail" aria-label="反馈详情">
        <header class="detail-top">
          <h2>反馈 #{{ current.id }}</h2>
          <span class="tag" :class="current.status === 'open' ? 'warn' : 'neutral'">{{ historyLabel(current.status) }}</span>
          <span class="muted">第 {{ current.revision }} 版 · {{ date(current.created_at) }}</span>
          <button v-if="!pinned" class="btn sm jump-list" @click="search?.focus()">回到列表</button>
        </header>
        <div class="reason">
          <strong>{{ current.rating === 1 ? '有帮助' : '没帮助 · ' + feedbackReason(current) }}</strong>
          <p v-if="current.comment">{{ current.comment }}</p>
        </div>
        <details v-if="current.context?.length">
          <summary>此前问答</summary>
          <p v-for="(turn,i) in current.context" :key="i" class="prose">{{ turn.role === 'user' ? '提问' : '回答' }}　{{ turn.content }}</p>
        </details>
        <section>
          <h3>原问题</h3>
          <p class="prose">{{ current.question || '原问题已不可用' }}</p>
          <h3>实际答复 <span v-if="current.answer_status" class="muted">{{ codeLabel(current.answer_status) }}</span></h3>
          <div v-if="current.answer" class="rich answer" tabindex="0" aria-label="已交付答复"
               v-html="renderAnswer(current.answer, { citations: current.citations })"></div>
          <p v-else class="prose">原答复已不可用</p>
          <div v-if="current.citations?.length" class="cites">
            <template v-for="c in current.citations" :key="citeId(c)">
              <router-link v-if="auth.has('admin.corpus') && citeId(c)" class="btn sm"
                :to="{path:'/admin/corpus', query:{article: citeId(c)}}">{{ citeId(c).replace('#','') }}</router-link>
              <span v-else>{{ citeId(c).replace('#','') }}</span>
            </template>
          </div>
          <div v-if="canMonitor" class="links">
            <router-link :to="{path:'/obs/sessions',query:{session:current.session_id,message:String(current.message_id)}}">查看会话原文 ↗</router-link>
            <router-link v-if="current.trace_id" :to="'/obs/traces/' + encodeURIComponent(current.trace_id)">查看作答链路 ↗</router-link>
            <span v-else class="muted">暂无观测链路</span>
          </div>
        </section>
        <details v-if="current.history?.length">
          <summary>历史版本与审阅记录（{{ current.history.length }}）</summary>
          <div v-for="(previous,index) in current.history" :key="index" class="log">
            <strong>第 {{ previous.revision }} 版 · {{ feedbackReason(previous) }} · {{ historyLabel(previous.status) }}</strong>
            <p v-if="previous.review_note">{{ previous.review_note }}</p>
          </div>
        </details>
        <section v-if="current.status === 'open'" class="decision">
          <label for="review-note">审阅意见 <span class="muted">用户可见，请勿填写内部信息</span></label>
          <textarea id="review-note" v-model="note" class="textarea" rows="2" maxlength="300"
            placeholder="说明处理结果或需要补充的情况" :disabled="saving || stale"></textarea>
          <div class="actions">
            <button class="btn primary" type="button" :disabled="saving || stale" @click="review('accepted')">采纳反馈</button>
            <button class="btn" type="button" :disabled="saving || stale" @click="review('rejected')">驳回反馈</button>
            <span class="muted">{{ note.length }} / 300</span>
          </div>
        </section>
        <section v-else class="decision">
          <h3>审阅意见 <span class="muted">{{ date(current.reviewed_at) }}</span></h3>
          <p class="prose">{{ current.review_note || '未填写意见' }}</p>
        </section>
        <p v-if="saveError" class="err-text" role="alert">{{ saveError }}
          <button v-if="stale" type="button" class="btn sm" @click="load()">刷新反馈</button>
        </p>
        <template v-if="current.status === 'accepted' && !stale">
          <EvalRegression v-if="canEvaluate" :item="current" @busy="saving = $event" @created="created" @stale="markStale" />
          <p v-else class="muted">需要质量评测权限才能创建或查看本账号的回归测试集。</p>
        </template>
      </article>
    </div>
  </div>
</template>

<style scoped>
.feedback-view { display:grid; grid-template-columns:minmax(0,1fr); gap:16px; color:var(--text); font-size:14px; line-height:1.65 }
.tools,.pinned,.tabs,.actions,.detail-top,.entry-meta,.cites,.links,.pagination { display:flex; align-items:center; gap:8px; flex-wrap:wrap }
.tools,.entry-meta,.pagination { justify-content:space-between }
.tabs { gap:16px }
.tabs button { font:inherit; background:none; border:0; padding:8px 2px; border-bottom:3px solid transparent; color:var(--muted); cursor:pointer }
.tabs button[aria-pressed=true] { color:var(--accent); font-weight:650; border-bottom-color:currentColor }
.tabs button:disabled,.entry:disabled { cursor:wait }
.notice,.loading,.reason,.log { background:var(--accent-soft); color:var(--accent-on-soft); padding:12px 16px; border-radius:9px }
.workspace { display:grid; grid-template-columns:minmax(260px,31%) minmax(0,1fr); align-items:start; gap:16px }
.workspace.single { grid-template-columns:minmax(0,1fr) }
.detail,.queue { border:1px solid var(--line); border-radius:12px; background:var(--panel); min-width:0; overflow-wrap:anywhere }
.queue { position:sticky; top:14px; overflow:hidden }
.queue-head { padding:16px; display:grid; gap:9px; font-weight:600 }
.entries { overflow-y:auto; max-height:clamp(210px,calc(100dvh - 270px),720px) }
.entry { display:grid; gap:5px; width:100%; font:inherit; color:var(--text); text-align:left; padding:14px 16px; background:transparent; border:0; border-top:1px solid var(--line-soft); cursor:pointer }
.entry:hover,.log { background:var(--panel-2) }
.entry[aria-current=true] { background:var(--accent-soft); box-shadow:inset 3px 0 0 var(--accent) }
.entry:focus-visible { outline-offset:-4px }
.entry-meta,.muted,.pagination { font-size:12px; font-weight:400; color:var(--muted) }
.entry-question { display:-webkit-box; -webkit-box-orient:vertical; -webkit-line-clamp:2; overflow:hidden; line-height:1.6 }
.pagination,.nohit { padding:12px; border-top:1px solid var(--line) }
.detail { padding:clamp(15px,2.3vw,28px); display:grid; grid-template-columns:minmax(0,1fr); gap:16px; scroll-margin-top:85px }
.detail:focus { outline:none }
.detail h2 { font-size:19px }
.detail h3, .decision label { font-size:15px; font-weight:620 }
.jump-list { margin-left:auto }
.detail summary { color:var(--accent); font-weight:550; cursor:pointer }
.log { margin-top:9px; color:var(--text) }
.prose,.reason p,.log p { margin-top:6px; white-space:pre-wrap; line-height:1.85 }
.prose + h3 { margin-top:16px }
.decision, .decision textarea { scroll-margin-top: 96px; }
.answer { margin-top: 8px; line-height: 1.8; overflow-wrap: anywhere; }
.answer { max-height:25rem; overflow:auto; padding:13px 15px; color:var(--text); background:var(--panel-2); border-radius:9px; font-size:15px }
.cites,.links { margin-top:12px }
.cites .btn { white-space:normal; overflow-wrap:anywhere }
.links { gap:8px 20px }
.links a { color:var(--accent); font-size:13px; font-weight:550 }
.decision { padding-top:16px; border-top:1px solid var(--line); display:grid; gap:9px; grid-template-columns:minmax(0,1fr) }
.decision textarea { min-height:78px }
.empty { display:grid; justify-items:center; gap:10px }
@media(max-width:820px) {
  .workspace { grid-template-columns:minmax(0,1fr); gap:12px }
  .queue { position:static }
  .entries { max-height:228px }
  .tabs { justify-content:space-between; gap:8px; width:100% }
  .tools .actions { justify-content:space-between; width:100% }
  .btn, .btn.sm { min-height:40px; white-space:normal }
  .entry { padding:12px }
  .links a { display:inline-flex; align-items:center; min-height:40px }
}
</style>
