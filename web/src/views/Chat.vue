<script setup>
import { onMounted, onUnmounted, ref, nextTick, computed } from 'vue'
import { useRoute } from 'vue-router'
import { api, openStream, statusMeta, renderAnswer, fmtTime } from '../api'

const route = useRoute()

const messages = ref([])
const input = ref('')
const sending = ref(false)
const sessionId = ref(localStorage.getItem('civilqa_session') || '')
const listEl = ref(null)
const detail = ref(null)
const provider = ref('')

const examples = [
  { t: '定金和订金有什么区别？', d: '合同订立 · 违约责任' },
  { t: '房东不退押金怎么办？', d: '租赁合同 · 返还义务' },
  { t: '楼上装修噪音扰民怎么办？', d: '相邻关系 · 侵权责任' },
  { t: '借钱没写借条还能要回来吗？', d: '借款合同 · 证据' }
]

const isEmpty = computed(() => messages.value.length === 0)

/* ── 计时：真实模型首轮决策要十几到几十秒，界面上必须有一个「还在动」的证据 ──
   200ms 只推送一个 ref，不会重渲染整棵树，但足以让秒数平滑跳动。 */
const now = ref(Date.now())
let clock = null
function startClock() {
  if (!clock) clock = setInterval(() => { now.value = Date.now() }, 200)
}
function stopClock() {
  if (clock) { clearInterval(clock); clock = null }
}
onUnmounted(() => {
  stopClock()
  window.removeEventListener('keydown', onEsc)
})

async function scrollBottom() {
  await nextTick()
  if (!listEl.value) return
  listEl.value.scrollTop = listEl.value.scrollHeight
  // 步骤卡片自己也会滚动，新步骤必须落在可视区里
  const steps = listEl.value.querySelector('.steps-wrap.live .steps')
  if (steps) steps.scrollTop = steps.scrollHeight
}

/**
 * 把引擎事件翻译成用户能读的一步。
 *
 * 只讲「系统做了什么」：检索了哪些词、命中几条、核验卡在哪一步。
 * 不展示模型的原始推理与 submit_answer 的正文——
 * 法律场景里未经核验的推理会被当成结论，而过程是确定性代码产出的、可核验的事实。
 */
function describe(e) {
  const d = e.data || {}
  if (e.name === 'start') return { label: '受理问题', detail: '开始一次受控作答', tone: '' }

  if (e.name === 'intent') {
    const parts = []
    const domains = (d.domains || []).map(x => x.name)
    if (domains.length) parts.push(`案由指向 ${domains.join('、')}`)
    const chapters = d.chapters || []
    if (chapters.length) parts.push(`章线索 ${chapters.join('、')}`)
    const explicit = d.explicit_articles || []
    if (explicit.length) parts.push(`点名第 ${explicit.join('、')} 条`)
    if (d.procedural) parts.push('检测到程序法信号')
    return { label: '理解问题', detail: parts.join(' · ') || '未识别出明确案由，按通用检索处理', tone: '' }
  }

  if (e.name === 'decision') {
    const args = d.args || {}
    if (d.valid === false) return { label: '协议纠偏', detail: d.error || '模型输出不符合协议，已要求重试', tone: 'warn' }
    if (d.tool === 'submit_plan') {
      const qs = args.queries || []
      return { label: '规划检索', detail: `${qs.length} 条查询：${qs.map(q => `「${q}」`).join(' ')}`, tone: '' }
    }
    if (d.tool === 'search_knowledge') return { label: '补充检索', detail: `「${args.query || ''}」`, tone: '' }
    if (d.tool === 'submit_answer') return { label: '组织答案', detail: '按证据池作答，交由验收层核验引用', tone: '' }
    return { label: '模型决策', detail: d.tool || '—', tone: '' }
  }

  if (e.name === 'search') {
    const hits = d.hits || []
    const head = hits.slice(0, 3).map(h => String(h).replace('《民法典》#', '')).join('、')
    return {
      label: '检索条文',
      detail: `「${d.query}」命中 ${hits.length} 条${head ? `：${head}${hits.length > 3 ? ' 等' : ''}` : ''}`,
      tone: hits.length ? 'ok' : 'warn'
    }
  }

  if (e.name === 'evidence_delta') {
    const miss = d.no_progress_rounds
    return {
      label: '证据入池',
      detail: `新增 ${d.new} 条${miss ? ` · 连续 ${miss} 轮无新增` : ''}`,
      tone: d.new ? 'ok' : 'warn'
    }
  }

  if (e.name === 'verify') {
    const checks = (d.checks || []).slice(0, 2).join(' · ')
    if (d.status === 'pass') {
      return { label: '核验引用', detail: `通过${d.citations?.length ? ` · 引用 ${d.citations.length} 条` : ''}`, tone: 'ok' }
    }
    return { label: '核验引用', detail: `打回（${d.step || '未通过'}）${checks ? ` · ${checks}` : ''}`, tone: 'bad' }
  }

  if (e.name === 'gate_triggered') return { label: '资源门控', detail: `${d.gate} — ${d.reason}`, tone: 'bad' }
  if (e.name === 'blocked') return { label: '范围检查', detail: `超出受理范围：${d.reason}`, tone: 'bad' }
  if (e.name === 'nudge') return { label: '预算提醒', detail: `已调用 ${d.actions} 次工具，要求模型尽快交卷`, tone: 'warn' }
  return { label: e.name, detail: '', tone: '' }
}

// 相邻事件的 ts 差值 = 这一步真实花掉的时间（含等待模型的时间）
function stepCost(m, i) {
  const list = m.events || []
  const cur = list[i]?.data?.ts ?? 0
  const prev = i > 0 ? (list[i - 1]?.data?.ts ?? 0) : 0
  const cost = Math.max(0, cur - prev)
  // 低于 50ms 的步骤计时没有意义（假模型、纯本地命中），显示占位符而不是 0.0s
  return cost < 0.05 ? '—' : `${cost.toFixed(1)}s`
}

function elapsedOf(m) {
  if (m.streaming && m.startedAt) return (now.value - m.startedAt) / 1000
  return m.elapsed || 0
}

/** 没有新事件时告诉用户「在等什么」，这是首字延迟里最关键的一行字。 */
function waitingLabel(m) {
  const last = (m.events || [])[m.events.length - 1]
  if (!last) return '正在建立链路…'
  if (last.name === 'start') return '正在理解问题…'
  if (last.name === 'intent') return '模型正在规划检索…'
  if (last.name === 'verify') return '按核验意见重写答案…'
  if (last.name === 'decision' && last.data?.tool === 'submit_answer') return '正在逐条核验引用…'
  if (last.name === 'blocked' || last.name === 'gate_triggered') return '正在收尾…'
  return '模型正在决定下一步…'
}

const showSteps = (m) => m.streaming || (m.events && m.events.length > 0)

function send(text) {
  const q = (text ?? input.value).trim()
  if (!q || sending.value) return
  input.value = ''
  sending.value = true
  startClock()

  // 新问题进来时收起上一条的过程：用户已经在看新任务，旧步骤不该继续占屏
  messages.value.forEach(m => { if (m.role === 'assistant') m.showProcess = false })
  messages.value.push({ role: 'user', content: q })

  const item = {
    role: 'assistant', content: '', citations: [], events: [],
    status: 'running', streaming: true, showProcess: true,
    message_id: null,
    startedAt: Date.now(), rounds: 0, tokens: 0, elapsed: 0, trace_id: ''
  }
  messages.value.push(item)
  scrollBottom()

  openStream(`/chat/stream?question=${encodeURIComponent(q)}&session_id=${sessionId.value}&mode=auto`, {
    onEvent: (name, data) => {
      if (name === 'row') return
      item.events.push({ name, data })
      scrollBottom()
    },
    onResult: (data) => {
      sessionId.value = data.session_id
      localStorage.setItem('civilqa_session', data.session_id)
      item.content = data.answer
      item.message_id = data.message_id || null
      item.citations = data.citations || []
      item.status = data.status
      item.rounds = data.rounds
      item.tokens = data.tokens
      item.elapsed = data.elapsed_s
      item.trace_id = data.trace_id || ''
      scrollBottom()
    },
    onError: (msg) => {
      item.status = 'error'
      item.content = `请求失败：${msg}`
      item.streaming = false
      sending.value = false
      stopClock()
    },
    onDone: () => {
      item.streaming = false
      sending.value = false
      stopClock()
      scrollBottom()
    }
  })
}

async function openArticle(id) {
  try { detail.value = await api.article(id) } catch (e) { /* ignore */ }
}

/* ── 回答反馈 ──
   只有带 message_id 的 assistant 消息可反馈；点踩先选原因再提交。
   提交失败把状态还原，让用户能重试，而不是静默丢失。 */
const FB_REASONS = [
  { v: 'wrong_article', t: '引用不准' },
  { v: 'wrong_conclusion', t: '结论有误' },
  { v: 'missing_info', t: '信息不全' },
  { v: 'too_long', t: '太啰嗦' },
  { v: 'other', t: '其他' }
]

async function rate(m, rating, reason = '') {
  if (!m.message_id || m.fbSent) return
  const prevFb = m.feedback
  const prevSent = m.fbSent
  m.feedback = rating
  if (rating === 1) m.fbSent = true
  try {
    await api.feedback({
      session_id: sessionId.value,
      message_id: m.message_id,
      rating,
      reason
    })
    if (rating === -1) m.fbSent = true
  } catch (e) {
    m.feedback = prevFb
    m.fbSent = prevSent
  }
}

function newChat() {
  sessionId.value = ''
  localStorage.removeItem('civilqa_session')
  messages.value = []
  input.value = ''
}

/* ── 历史会话抽屉 ──
   会话只挂在本机的匿名标识下：清缓存或换设备就找不回来。
   所以抽屉里必须同时说清「存在哪」和「能删」，不能让人误以为有云端账号。 */
const histOpen = ref(false)
const sessions = ref([])
const histLoading = ref(false)
const histArmed = ref('')   // 待二次确认删除的会话 id
const histCloseEl = ref(null)
let armTimer = null

/** 服务端消息 → 画布消息。回放历史与打开抽屉共用一份映射，避免两处渲染不一致。 */
function renderMessages(list) {
  messages.value = (list || []).map(m => ({
    role: m.role,
    content: m.content,
    message_id: m.message_id || null,
    citations: m.citations || [],
    status: m.role === 'assistant' ? (m.meta?.status || 'passed') : '',
    events: [], showProcess: false, streaming: false,
    trace_id: m.meta?.trace_id || '',
    rounds: m.meta?.rounds || 0, tokens: m.meta?.tokens || 0, elapsed: 0
  }))
}

async function loadSessions() {
  histLoading.value = true
  try {
    sessions.value = (await api.chatSessions()).sessions || []
  } catch (e) {
    sessions.value = []
  } finally {
    histLoading.value = false
  }
}

async function openHistory() {
  histOpen.value = true
  await loadSessions()
  await nextTick()
  if (histCloseEl.value) histCloseEl.value.focus()
}

function closeHistory() {
  histOpen.value = false
  histArmed.value = ''
  if (armTimer) { clearTimeout(armTimer); armTimer = null }
}

async function openSession(sid) {
  if (sid === sessionId.value) { closeHistory(); return }
  try {
    const s = await api.chatSession(sid)
    renderMessages(s.messages)
    sessionId.value = sid
    localStorage.setItem('civilqa_session', sid)
    closeHistory()
    scrollBottom()
  } catch (e) {
    // 会话已被删或不属于当前标识：本地指针失效，直接清掉避免反复报错
    localStorage.removeItem('civilqa_session')
    sessionId.value = ''
    closeHistory()
  }
}

/** 删除走两段确认：第一次点亮按钮，再点一次才真删，3 秒后自动复位。 */
async function removeSession(s) {
  if (sending.value) return
  if (histArmed.value !== s.id) {
    histArmed.value = s.id
    if (armTimer) clearTimeout(armTimer)
    armTimer = setTimeout(() => { histArmed.value = ''; armTimer = null }, 3000)
    return
  }
  if (armTimer) { clearTimeout(armTimer); armTimer = null }
  histArmed.value = ''
  try {
    await api.chatDeleteSession(s.id)
    if (s.id === sessionId.value) {
      sessionId.value = ''
      localStorage.removeItem('civilqa_session')
      messages.value = []
    }
    await loadSessions()
  } catch (e) {
    /* 删不掉就留在列表里，不静默失败 */
  }
}

function onEsc(e) {
  if (e.key === 'Escape' && histOpen.value) closeHistory()
}

onMounted(async () => {
  window.addEventListener('keydown', onEsc)
  try {
    const h = await api.health()
    provider.value = h.provider
  } catch (e) { /* ignore */ }
  if (sessionId.value) {
    try {
      const s = await api.chatSession(sessionId.value)
      renderMessages(s.messages)
      scrollBottom()
    } catch (e) {
      localStorage.removeItem('civilqa_session')
      sessionId.value = ''
    }
  }
  // 深链接：/?q=问题 直接开问，便于分享与演示
  const preset = String(route.query.q || '').trim()
  if (preset && !messages.value.length && !sending.value) send(preset)
})
</script>

<template>
  <div class="chat-shell">
    <header class="chat-head">
      <div class="row" style="gap: 12px">
        <span class="mark" aria-hidden="true">法</span>
        <div>
          <div class="brand-line">民法典智能问答</div>
          <div class="small dim">《中华人民共和国民法典》1260 条 · 引用可核验</div>
        </div>
      </div>
      <div class="row" style="gap: 8px">
        <button class="btn sm ghost" @click="openHistory">
          <span class="hist-btn-no">§</span>历史会话
        </button>
        <button class="btn sm ghost" @click="newChat">新对话</button>
        <router-link to="/admin/dashboard" class="btn sm">管理控制台</router-link>
      </div>
    </header>

    <div v-if="histOpen" class="drawer-mask" @click="closeHistory"></div>
    <aside
      v-if="histOpen"
      class="hist-drawer"
      role="dialog"
      aria-modal="true"
      aria-label="历史会话"
    >
      <div class="hist-head">
        <div>
          <div class="hist-title">历史会话</div>
          <div class="hist-sub">保存在本机 · 可随时删除</div>
        </div>
        <button ref="histCloseEl" class="btn sm ghost" @click="closeHistory">关闭</button>
      </div>

      <div class="hist-list">
        <div v-if="histLoading" class="hist-empty">正在载入…</div>
        <div v-else-if="!sessions.length" class="hist-empty">
          还没有历史会话。<br />开始一次咨询后，它会留在这里。
        </div>
        <ul v-else class="hist-ul">
          <li
            v-for="(s, i) in sessions"
            :key="s.id"
            class="hist-item"
            :class="{ current: s.id === sessionId }"
            :style="{ animationDelay: Math.min(i, 5) * 60 + 'ms' }"
          >
            <button class="hist-main" @click="openSession(s.id)">
              <span class="hist-no">§{{ String(i + 1).padStart(2, '0') }}</span>
              <span class="hist-body">
                <span class="hist-name">{{ s.title || '未命名会话' }}</span>
                <span class="hist-meta">{{ s.n }} 条 · {{ fmtTime(s.updated_at) }}</span>
              </span>
            </button>
            <button
              class="hist-del"
              :class="{ armed: histArmed === s.id }"
              :disabled="sending"
              :aria-label="`删除会话：${s.title || '未命名会话'}`"
              @click="removeSession(s)"
            >
              {{ histArmed === s.id ? '确认删除' : '删除' }}
            </button>
          </li>
        </ul>
      </div>

      <div class="hist-foot">
        <button class="btn sm" @click="newChat(); closeHistory()">开新对话</button>
        <span class="hist-note">清除浏览器数据会一并清掉这里的记录</span>
      </div>
    </aside>

    <div v-if="provider === 'fake'" class="banner">
      离线演示模式：未配置模型 API，回答由「条文抽取」模拟生成，仅用于验证链路与引用核验。
    </div>

    <div ref="listEl" class="chat-list">
      <div v-if="isEmpty" class="welcome">
        <div class="w-overline">民事法律咨询 · 检索先行 · 引用核验</div>
        <h2>遇到民事纠纷，<br />先把法条找对。</h2>
        <p class="muted">
          用日常语言描述你的问题。系统会先规划检索、再逐条核对引用；
          找不到依据时宁可拒答，也不会编造条文号。
        </p>
        <div class="ex-grid">
          <button v-for="(ex, i) in examples" :key="ex.t" class="ex-card" @click="send(ex.t)">
            <span class="ex-i">{{ String(i + 1).padStart(2, '0') }}</span>
            <span class="ex-t">{{ ex.t }}</span>
            <span class="ex-d">{{ ex.d }}</span>
          </button>
        </div>
      </div>

      <div v-for="(m, i) in messages" :key="i" class="msg" :class="m.role">
        <div v-if="m.role === 'user'" class="bubble user">{{ m.content }}</div>

        <div v-else class="answer-block">
          <div class="ans-head">
            <span v-if="m.streaming" class="tag neutral live-tag">进行中</span>
            <span v-else class="tag" :class="statusMeta(m.status).cls">{{ statusMeta(m.status).text }}</span>
            <span v-if="m.rounds" class="small dim">{{ m.rounds }} 轮 · {{ m.tokens }} tokens · {{ m.elapsed }}s</span>
            <div class="spacer"></div>
            <router-link v-if="m.trace_id" :to="`/obs/traces/${m.trace_id}`" class="small link-quiet">执行链路 →</router-link>
          </div>

          <!-- 执行过程：等待期间默认展开，让用户知道此刻在做什么、已经到第几步 -->
          <div v-if="showSteps(m)" class="steps-wrap" :class="{ live: m.streaming }">
            <button class="steps-head" :aria-expanded="m.showProcess" @click="m.showProcess = !m.showProcess">
              <span class="steps-title">执行过程</span>
              <span class="steps-meta">{{ (m.events || []).length }} 步 · {{ elapsedOf(m).toFixed(1) }}s</span>
              <span class="spacer"></span>
              <span class="steps-toggle">{{ m.showProcess ? '收起' : '展开' }}</span>
            </button>

            <div v-if="m.showProcess" class="steps">
              <div
                v-for="(e, j) in m.events"
                :key="j"
                class="step"
                :class="[describe(e).tone, { live: m.streaming && j === m.events.length - 1 }]"
              >
                <span class="step-no">{{ String(j + 1).padStart(2, '0') }}</span>
                <span class="step-label">{{ describe(e).label }}</span>
                <span class="step-detail">{{ describe(e).detail }}</span>
                <span class="step-ms">{{ stepCost(m, j) }}</span>
              </div>
              <div v-if="m.streaming" class="step-wait">
                <span class="pulse"></span>
                <span>{{ waitingLabel(m) }}</span>
                <span class="step-wait-ms">{{ elapsedOf(m).toFixed(0) }}s</span>
              </div>
            </div>
          </div>

          <div v-if="m.content" class="answer" v-html="renderAnswer(m.content)"></div>
          <div v-else-if="m.streaming" class="typing"><span></span><span></span><span></span></div>

          <div v-if="m.citations?.length" class="cites">
            <div class="cites-title">引用条文 · {{ m.citations.length }}</div>
            <div v-for="c in m.citations" :key="c.id || c.article_id" class="cite-item" @click="openArticle(c.id || c.article_id)">
              <div class="cite-id">{{ c.id || c.article_id }}</div>
              <div class="cite-txt">{{ c.snippet }}…</div>
            </div>
          </div>

          <div v-if="m.role === 'assistant' && m.message_id && !m.streaming" class="fb-row">
            <template v-if="m.feedback === undefined">
              <span class="fb-label">这个回答有帮助吗？</span>
              <button class="fb-btn" title="有帮助" @click="rate(m, 1)">👍</button>
              <button class="fb-btn" title="没帮助" @click="rate(m, -1)">👎</button>
            </template>
            <template v-else-if="m.feedback === -1 && !m.fbSent">
              <span class="fb-label">哪里没帮助？</span>
              <button v-for="opt in FB_REASONS" :key="opt.v" class="fb-btn fb-reason" @click="rate(m, -1, opt.v)">{{ opt.t }}</button>
            </template>
            <span v-else class="fb-label dim">已反馈，谢谢</span>
          </div>
        </div>
      </div>
    </div>

    <div class="composer">
      <div class="comp-box">
        <textarea
          v-model="input"
          rows="1"
          :placeholder="sending ? '正在检索与核验，请稍候…' : '描述你遇到的民事法律问题…（Enter 发送，Shift+Enter 换行）'"
          @keydown.enter.exact.prevent="send()"
        ></textarea>
        <button class="send" :disabled="sending || !input.trim()" @click="send()">
          {{ sending ? '…' : '发送' }}
        </button>
      </div>
      <div class="small dim" style="text-align: center; margin-top: 8px">
        回答基于现行有效法条生成，不构成法律意见；具体个案请咨询执业律师。
      </div>
    </div>
  </div>

  <div v-if="detail" class="drawer-mask" @click="detail = null"></div>
  <div v-if="detail" class="drawer">
    <div class="dh">
      <div>
        <div style="font-size: 14px; font-weight: 600">{{ detail.id }}</div>
        <div class="small dim">{{ detail.part }} / {{ detail.chapter }}</div>
      </div>
      <button class="btn sm ghost" @click="detail = null">关闭</button>
    </div>
    <div class="db"><div class="answer">{{ detail.text }}</div></div>
  </div>
</template>

<style scoped>
/* 问答页是唯一面向外部用户的界面：留白更大、标题用宋体、示例带编号，
   与后台的「仪表盘密度」形成同一套字体与朱砂色的两种语气。 */
.chat-shell {
  max-width: 940px;
  margin: 0 auto;
  padding: 0 28px;
  height: 100vh;
  display: flex;
  flex-direction: column;
  position: relative;
  z-index: 1;
}

.chat-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 20px 0 16px;
  border-bottom: 1px solid var(--line);
}
/* 朱砂方章：与后台侧栏同一枚「典」章的字形替代，形成品牌连续 */
.mark {
  flex: none;
  width: 34px;
  height: 34px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-family: var(--font-display);
  font-size: 17px;
  line-height: 1;
  color: var(--accent);
  border: 1px solid var(--accent-line);
  border-radius: 2px;
  background: var(--accent-soft);
  box-shadow: inset 0 0 0 3px rgba(224, 112, 72, 0.06);
}
.brand-line {
  font-family: var(--font-display);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0.03em;
}

.banner {
  margin-top: 12px;
  font-size: var(--fs-xs);
  color: var(--warn);
  background: var(--warn-soft);
  border: 1px solid rgba(207, 165, 82, 0.2);
  border-left: 2px solid var(--warn);
  border-radius: 2px;
  padding: 7px 12px;
  letter-spacing: 0.02em;
}

.chat-list { flex: 1; overflow-y: auto; padding: 26px 2px 20px; }

/* —— 首屏：宋体大标题 + 编号示例，破格点在首卡横跨两列 —— */
.welcome { padding-top: 8vh; }
.w-overline {
  font-family: var(--font-mono);
  font-size: var(--fs-2xs);
  letter-spacing: 0.22em;
  color: var(--dim);
  text-transform: uppercase;
}
.welcome h2 {
  font-family: var(--font-display);
  font-size: 40px;
  font-weight: 600;
  line-height: 1.28;
  letter-spacing: 0.012em;
  margin: 14px 0 16px;
}
.welcome p { max-width: 580px; line-height: 2; font-size: 14px; }

.ex-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
  margin-top: 36px;
  max-width: 700px;
}
.ex-card {
  position: relative;
  overflow: hidden;
  text-align: left;
  display: grid;
  grid-template-columns: 26px 1fr;
  gap: 3px 10px;
  align-items: baseline;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  padding: 13px 15px;
  cursor: pointer;
  font: inherit;
  transition: border-color var(--dur-fast) ease-out, background var(--dur-fast) ease-out,
              transform var(--dur-fast) ease-out;
}
/* 悬停时朱砂细线自下而上扫过左边缘 */
.ex-card::before {
  content: "";
  position: absolute;
  left: 0; top: 0; bottom: 0;
  width: 2px;
  background: var(--accent);
  transform: scaleY(0);
  transform-origin: bottom;
  transition: transform var(--dur-base) var(--ease-out);
}
.ex-card:hover { border-color: #3a3329; background: var(--panel-2); transform: translateY(-1px); }
.ex-card:hover::before { transform: scaleY(1); }
.ex-card:first-child, .ex-card:last-child { grid-column: 1 / -1; }
.ex-i {
  grid-row: span 2;
  font-family: var(--font-mono);
  font-size: var(--fs-2xs);
  color: var(--dim);
  letter-spacing: 0.08em;
  transition: color var(--dur-fast) ease-out;
}
.ex-card:hover .ex-i { color: var(--accent); }
.ex-t { font-size: 14px; color: var(--text); line-height: 1.6; }
.ex-d { font-size: var(--fs-xs); color: var(--dim); letter-spacing: 0.05em; }

/* —— 对话 —— */
.msg { margin-bottom: 24px; }
.msg.user { display: flex; justify-content: flex-end; }
.bubble.user {
  background: var(--panel-2);
  border: 1px solid var(--line);
  border-right: 2px solid var(--accent-line);
  color: var(--text);
  padding: 10px 16px;
  border-radius: var(--radius) 2px var(--radius) var(--radius);
  max-width: 76%;
  font-size: 14px;
  line-height: 1.85;
}

.answer-block {
  position: relative;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  padding: 15px 20px 9px;
  box-shadow: var(--shadow-1);
}
.answer-block::before {
  content: "";
  position: absolute;
  left: 0; top: 0;
  width: 88px;
  height: 1px;
  background: linear-gradient(90deg, var(--accent), transparent);
}
.ans-head { display: flex; align-items: center; gap: 10px; margin-bottom: 11px; flex-wrap: wrap; }
.link-quiet { color: var(--dim); }
.link-quiet:hover { color: var(--accent); }
.live-tag {
  color: var(--accent);
  border-color: var(--accent-line);
  background: var(--accent-soft);
}

/* —— 执行过程 ——
   一张卡片三件事：总步数与总耗时（标题行）、逐步明细、当前在等什么（尾部）。
   进行中默认展开；完成后保留展开，用户可自行收起，避免「刚看到就消失」。 */
.steps-wrap {
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-deep);
  margin-bottom: 13px;
  overflow: hidden;
}
.steps-wrap.live { border-color: var(--accent-line); }
.steps-head {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 8px 12px;
  background: transparent;
  border: 0;
  color: var(--text);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background var(--dur-fast) ease-out;
}
.steps-wrap.live .steps-head { background: rgba(224, 112, 72, 0.05); }
.steps-head:hover { background: rgba(236, 228, 216, 0.03); }
.steps-title {
  font-family: var(--font-display);
  font-size: 12.5px;
  letter-spacing: 0.04em;
}
.steps-meta {
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: var(--dim);
  font-variant-numeric: tabular-nums;
}
.steps-toggle { font-size: 11.5px; color: var(--muted); }

.steps {
  border-top: 1px solid var(--line-soft);
  padding: 6px 0;
  max-height: 268px;
  overflow-y: auto;
}
.step {
  display: grid;
  grid-template-columns: 26px 64px minmax(0, 1fr) 44px;
  gap: 8px;
  align-items: baseline;
  padding: 4px 12px;
  font-size: 12.5px;
  border-left: 2px solid transparent;
}
.step-no {
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: var(--dim);
  letter-spacing: 0.04em;
}
.step-label { color: var(--text); white-space: nowrap; }
.step-detail { color: var(--muted); font-size: 12px; word-break: break-word; }
.step-ms {
  text-align: right;
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: var(--dim);
  font-variant-numeric: tabular-nums;
}
.step.ok { border-left-color: rgba(122, 169, 141, 0.45); }
.step.warn { border-left-color: var(--warn); }
.step.bad { border-left-color: var(--bad); }
.step.warn .step-label { color: var(--warn); }
.step.bad .step-label { color: var(--bad); }
.step.live { border-left-color: var(--accent); background: var(--accent-soft); }
.step.live .step-no, .step.live .step-label { color: var(--accent); }

.step-wait {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 12px 3px 40px;
  font-size: 12px;
  color: var(--muted);
}
.pulse {
  width: 6px; height: 6px;
  border-radius: 50%;
  background: var(--accent);
  flex: none;
  animation: pulse 1.4s ease-in-out infinite;
}
.step-wait-ms {
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: var(--dim);
  font-variant-numeric: tabular-nums;
}
@keyframes pulse {
  0%, 100% { opacity: 0.35; transform: scale(0.8); }
  50% { opacity: 1; transform: scale(1.1); }
}

.answer { font-size: 14.5px; line-height: 2; color: #e6ded1; letter-spacing: 0.015em; }
/* 消息正文里的换行已经由 <br> 承担，这里不再保留原始换行，避免双倍行距 */
.answer-block .answer { white-space: normal; }

.cites { margin-top: 14px; border-top: 1px solid var(--line-soft); padding-top: 11px; }
.fb-row {
  margin-top: 12px;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.fb-label { font-size: var(--fs-2xs); color: var(--dim); }
.fb-label.dim { color: var(--dim); opacity: 0.8; }
.fb-btn {
  border: 1px solid var(--line-soft);
  background: transparent;
  color: var(--text);
  border-radius: 6px;
  padding: 2px 8px;
  font-size: var(--fs-2xs);
  cursor: pointer;
  transition: border-color var(--dur-fast) ease-out, background var(--dur-fast) ease-out;
}
.fb-btn:hover { border-color: var(--accent); background: rgba(224, 112, 72, 0.08); }
.fb-reason { color: var(--muted); }
.cites-title {
  font-family: var(--font-mono);
  font-size: var(--fs-2xs);
  letter-spacing: 0.14em;
  color: var(--dim);
  margin-bottom: 7px;
  text-transform: uppercase;
}
.cite-item {
  padding: 8px 0;
  border-bottom: 1px dashed var(--line-soft);
  cursor: pointer;
  transition: padding-left var(--dur-fast) ease-out;
}
.cite-item:last-child { border-bottom: 0; }
.cite-item:hover { padding-left: 6px; }
.cite-id { font-size: 12.5px; color: var(--accent); font-family: var(--font-mono); }
.cite-txt { font-size: 12.5px; color: var(--muted); margin-top: 3px; line-height: 1.8; }

.typing { display: flex; gap: 5px; padding: 8px 0 14px; }
.typing span {
  width: 4px; height: 4px;
  background: var(--accent);
  animation: blink 1.2s infinite;
}
.typing span:nth-child(2) { animation-delay: 0.2s; }
.typing span:nth-child(3) { animation-delay: 0.4s; }
@keyframes blink { 0%, 60%, 100% { opacity: 0.2 } 30% { opacity: 1 } }

.composer { padding: 10px 0 18px; background: linear-gradient(to top, var(--bg) 72%, transparent); }
.comp-box {
  display: flex;
  align-items: flex-end;
  gap: 8px;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  padding: 8px 8px 8px 15px;
  transition: border-color var(--dur-fast) ease-out, box-shadow var(--dur-fast) ease-out;
}
.comp-box:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}
.comp-box textarea {
  flex: 1;
  background: transparent;
  border: 0;
  outline: none;
  color: var(--text);
  font: inherit;
  font-size: 14px;
  resize: none;
  max-height: 140px;
  line-height: 1.75;
  padding: 6px 0;
}
.comp-box textarea::placeholder { color: var(--dim); }
.send {
  min-height: 36px;
  background: var(--accent-fill);
  color: #170b06;
  border: 0;
  border-radius: 2px;
  padding: 8px 18px;
  font: inherit;
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.04em;
  cursor: pointer;
  transition: background var(--dur-fast) ease-out, transform var(--dur-fast) ease-out;
}
.send:hover:not(:disabled) { background: var(--accent-hi); transform: translateY(-1px); }
.send:disabled { opacity: 0.38; cursor: not-allowed; }

@media (max-width: 720px) {
  .chat-shell { padding: 0 16px; }
  /* 页头在窄屏换行，避免品牌块与按钮互相挤压把整页撑宽 */
  .chat-head { flex-wrap: wrap; row-gap: 10px; }
  .chat-head > .row:first-child { min-width: 0; }
  .ex-grid { grid-template-columns: 1fr; max-width: none; }
  .ex-card:first-child, .ex-card:last-child { grid-column: auto; }
  .welcome h2 { font-size: 30px; }
  /* 步骤行在窄屏收成两行：编号 + 标题 + 耗时，详情换行到第二行 */
  .step { grid-template-columns: 26px minmax(0, 1fr) 44px; row-gap: 2px; }
  .step-no { grid-column: 1; grid-row: 1; }
  .step-label { grid-column: 2; grid-row: 1; }
  .step-ms { grid-column: 3; grid-row: 1; }
  .step-detail { grid-column: 2 / -1; grid-row: 2; }
  .step-wait { padding-left: 40px; }
}
/* ── 历史会话抽屉 ──
   沿用法条列表的语法：等宽编号 §01 + 宋体标题 + 发丝分隔线。
   朱砂只给「当前会话」这一条竖线，其余保持墨色 —— 否则列表会变成一片高亮墙，
   反而看不出哪个是正在进行的会话。 */
.hist-btn-no {
  font-family: var(--font-mono);
  font-size: var(--fs-2xs);
  color: var(--accent);
  letter-spacing: 0.08em;
}

.hist-drawer {
  position: fixed; top: 0; left: 0; bottom: 0;
  width: min(372px, 92vw);
  background: var(--panel);
  border-right: 1px solid var(--line);
  box-shadow: var(--shadow-3);
  z-index: 41;
  display: flex; flex-direction: column;
  animation: histIn var(--dur-base) var(--ease-out) both;
}
@keyframes histIn { from { transform: translateX(-24px); opacity: 0 } to { transform: none; opacity: 1 } }

.hist-head {
  padding: 16px 18px 14px 20px;
  border-bottom: 1px solid var(--line);
  display: flex; align-items: flex-start; justify-content: space-between; gap: 12px;
  background: rgba(236, 228, 216, 0.016);
}
.hist-title { font-family: var(--font-display); font-size: var(--fs-md); letter-spacing: 0.03em; }
.hist-sub {
  margin-top: 4px;
  font-family: var(--font-mono); font-size: var(--fs-2xs);
  color: var(--dim); letter-spacing: 0.04em;
}

.hist-list { flex: 1; overflow-y: auto; padding: 6px 0 12px; }
.hist-ul { list-style: none; margin: 0; padding: 0; }
.hist-empty { padding: 34px 22px; font-size: var(--fs-sm); color: var(--muted); line-height: 1.8; }

.hist-item {
  position: relative;
  display: flex; align-items: stretch;
  border-bottom: 1px solid var(--line-soft);
  animation: histRow var(--dur-base) var(--ease-out) both;
}
@keyframes histRow { from { opacity: 0; transform: translateY(6px) } to { opacity: 1; transform: none } }
.hist-item::before {
  content: ''; position: absolute; left: 0; top: 0; bottom: 0; width: 2px;
  background: transparent;
  transition: background var(--dur-fast) ease-out;
}
.hist-item:hover::before { background: var(--accent-line); }
.hist-item.current::before { background: var(--accent); }
.hist-item.current { background: var(--accent-soft); }

.hist-main {
  flex: 1; min-width: 0;
  display: flex; align-items: center; gap: 12px;
  min-height: 58px; padding: 10px 6px 10px 18px;
  background: transparent; border: 0; text-align: left;
  color: var(--text); font: inherit; cursor: pointer;
  transition: background var(--dur-fast) ease-out;
}
.hist-main:hover { background: var(--panel-2); }
.hist-no {
  flex: none;
  font-family: var(--font-mono); font-size: var(--fs-2xs);
  color: var(--dim); font-variant-numeric: tabular-nums;
  transition: color var(--dur-fast) ease-out, transform var(--dur-fast) var(--ease-out);
}
.hist-item:hover .hist-no { color: var(--accent); transform: translateX(2px); }
.hist-item.current .hist-no { color: var(--accent); }
.hist-body { min-width: 0; display: flex; flex-direction: column; gap: 3px; }
.hist-name {
  font-family: var(--font-display); font-size: var(--fs-base); letter-spacing: 0.02em;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.hist-meta {
  font-family: var(--font-mono); font-size: var(--fs-2xs);
  color: var(--dim); font-variant-numeric: tabular-nums;
}

.hist-del {
  flex: none; align-self: center;
  min-width: 44px; min-height: 44px; margin-right: 8px; padding: 0 10px;
  background: transparent; border: 1px solid transparent; border-radius: var(--radius-sm);
  color: var(--dim); font-family: var(--font-mono); font-size: var(--fs-2xs);
  letter-spacing: 0.06em; cursor: pointer;
  transition: color var(--dur-fast) ease-out, border-color var(--dur-fast) ease-out,
              background var(--dur-fast) ease-out;
}
.hist-del:hover:not(:disabled) { color: var(--bad); border-color: rgba(209, 117, 106, 0.32); background: var(--bad-soft); }
.hist-del.armed { color: #170b06; background: var(--bad); border-color: var(--bad); }
.hist-del:disabled { opacity: 0.38; cursor: not-allowed; }

.hist-foot {
  padding: 14px 20px 18px;
  border-top: 1px solid var(--line);
  display: flex; flex-direction: column; gap: 8px;
  background: rgba(236, 228, 216, 0.016);
}
.hist-note { font-family: var(--font-mono); font-size: var(--fs-2xs); color: var(--dim); line-height: 1.7; }

@media (max-width: 720px) {
  .hist-drawer { width: 92vw; }
}
@media (prefers-reduced-motion: reduce) {
  .ex-card:hover { transform: none; }
  .pulse { animation: none; }
  .hist-drawer, .hist-item { animation: none; }
  .hist-no, .hist-del, .hist-main { transition: none; }
}
</style>
