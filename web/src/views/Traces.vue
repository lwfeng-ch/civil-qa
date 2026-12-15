<script setup>
/**
 * 运行轨迹：左列表 + 右事件流。
 *
 * 信息层级：
 *   - 左栏是「索引」（哪个会话），右栏是「事实」（该会话一行一事件）；
 *   - 当前项的强调只用**左侧朱砂竖线**，不用整块 accent-soft 背景——
 *     改造前整行填充背景色，列表滚动时一屏里会出现两三块高亮，反而看不出在看哪一条；
 *   - 事件沿用 `.tl-item` 的 ok/warn/bad 语义（cls() 保留原判定）。
 *
 * 深链：/admin/traces?session=<id> 直接定位到某次运行（概览页「最近运行」点进来就落在这一条）。
 */
import { onMounted, ref, computed } from 'vue'
import { useRoute } from 'vue-router'
import { api, statusMeta, fmtInt } from '../api'

const route = useRoute()

const sessions = ref([])
const current = ref(null)
const events = ref([])
const err = ref('')
const filter = ref('')
const loading = ref(false)
const listLoading = ref(true)

const filtered = computed(() => {
  const k = filter.value.trim().toLowerCase()
  if (!k) return sessions.value
  return sessions.value.filter(s =>
    (s.question || '').toLowerCase().includes(k) || (s.session || '').toLowerCase().includes(k)
  )
})

const eventLabel = {
  start: '开始', intent: '查询理解', decision: '模型决策', search: '检索',
  evidence_delta: '证据入池', verify: '验收', gate_triggered: '门控',
  blocked: '超范围', final: '结束'
}

function payloadOf(e) {
  const rest = { ...e }
  ;['ts', 'session', 'seq', 'event'].forEach(k => delete rest[k])
  const keys = Object.keys(rest)
  if (!keys.length) return '（无附加字段）'
  return keys.map(k => {
    const v = rest[k]
    const s = typeof v === 'object' ? JSON.stringify(v) : String(v)
    return `${k}=${s.length > 70 ? s.slice(0, 70) + '…' : s}`
  }).join('  ')
}

// 判定语义保持与后端一致：验收不过 = warn，门控/越界/非法决策 = bad
function cls(e) {
  if (e.event === 'verify') return e.status === 'pass' ? 'ok' : 'warn'
  if (e.event === 'gate_triggered' || e.event === 'blocked') return 'bad'
  if (e.event === 'decision' && e.valid === false) return 'bad'
  return ''
}

async function open(sid) {
  loading.value = true
  err.value = ''
  current.value = sid
  events.value = []
  try {
    const d = await api.trace(sid)
    events.value = d.events || []
  } catch (e) {
    err.value = e.message
    events.value = []
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  try {
    sessions.value = (await api.traces()).sessions || []
    const want = String(route.query.session || '')
    const hit = want && sessions.value.find(s => s.session === want)
    if (hit) open(hit.session)
    else if (sessions.value.length) open(sessions.value[0].session)
  } catch (e) {
    err.value = e.message
  } finally {
    listLoading.value = false
  }
})
</script>

<template>
  <div class="split sidebar">
    <!-- 左：会话索引 -->
    <div class="card tight">
      <div class="card-head">
        会话
        <span class="hint">{{ filtered.length }} / {{ sessions.length }}</span>
      </div>
      <div class="card-body tight">
        <label class="field" for="tr-filter">搜索问题或会话号</label>
        <input id="tr-filter" v-model="filter" class="input" placeholder="例如：押金 / tr_9f21ab" />
      </div>

      <div v-if="listLoading" class="empty sm">正在读取轨迹文件…</div>
      <div v-else-if="!sessions.length" class="empty">
        还没有轨迹。<br />
        <router-link to="/admin/bench">去问答测试台跑一次</router-link>，事件会一行一条落进
        <span class="mono">logs/traces.jsonl</span>。
      </div>
      <div v-else-if="!filtered.length" class="empty sm">
        没有匹配「{{ filter }}」的会话。
        <button class="btn sm ghost" style="margin-top: 8px" @click="filter = ''">清空搜索</button>
      </div>

      <div v-else class="trace-list">
        <button
          v-for="s in filtered"
          :key="s.session"
          class="trace-item"
          :class="{ on: current === s.session }"
          :aria-current="current === s.session ? 'true' : undefined"
          @click="open(s.session)"
        >
          <span class="row between" style="gap: var(--sp-2)">
            <span class="mono xsmall dim">{{ s.session }}</span>
            <span class="tag" :class="statusMeta(s.status).cls">{{ statusMeta(s.status).text }}</span>
          </span>
          <span class="small strong trace-q">{{ s.question || '—' }}</span>
          <span class="xsmall dim">{{ s.rounds }} 轮 · {{ fmtInt(s.events) }} 事件</span>
        </button>
      </div>
    </div>

    <!-- 右：事件流 -->
    <div class="card tight">
      <div class="card-head">
        事件流
        <span class="hint" v-if="current">{{ current }} · {{ events.length }} 条</span>
      </div>

      <div v-if="err" class="card-body">
        <div class="state-err" role="alert">
          <span class="strong">轨迹读取失败</span>
          <span class="small">{{ err }}</span>
        </div>
      </div>
      <div v-else-if="loading" class="empty">加载中…</div>
      <div v-else-if="!current" class="empty">从左侧选一次会话，这里按时间顺序展开它的每一步。</div>
      <div v-else-if="!events.length" class="empty sm">这次会话没有留下事件。</div>
      <div v-else class="card-body">
        <div class="timeline">
          <div v-for="e in events" :key="e.seq" class="tl-item" :class="cls(e)">
            <div class="row wrap" style="gap: var(--sp-1)">
              <span class="t">{{ Number(e.ts).toFixed(2) }}s</span>
              <b class="strong small">{{ eventLabel[e.event] || e.event }}</b>
              <span class="mono dim xsmall">#{{ e.seq }}</span>
            </div>
            <div class="msg mono xsmall" style="margin-top: 2px; word-break: break-all">{{ payloadOf(e) }}</div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 只做版式，零色值：当前项用朱砂竖线（var(--accent)）而不是整块底色 */
.trace-list { overflow: auto; max-height: 600px; }

.trace-item {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  min-height: 56px;
  padding: 10px 14px 10px 16px;
  background: transparent;
  border: 0;
  border-top: 1px solid var(--line-soft);
  border-radius: 0;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background var(--dur-fast) ease-out;
}
.trace-item::before {
  content: "";
  position: absolute;
  left: 0;
  top: 0;
  bottom: 0;
  width: 2px;
  background: transparent;
  transition: background var(--dur-fast) ease-out;
}
.trace-item:hover { background: var(--row-hover); }
.trace-item:hover::before { background: var(--accent-line); }
/* 当前项：整行不加底色，只留一道实心朱砂竖线 + 文字提亮 */
.trace-item.on::before { background: var(--accent); }
.trace-item.on .trace-q { color: var(--accent); }

.trace-q {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@media (max-width: 720px) {
  .trace-list { max-height: 320px; }
}
</style>
