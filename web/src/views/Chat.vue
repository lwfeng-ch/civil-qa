<script setup>
import { onMounted, ref, nextTick, computed } from 'vue'
import { api, openStream, statusMeta } from '../api'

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

function renderAnswer(text) {
  return (text || '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/&lt;ref id="([^"]+)"\/&gt;/g, '<span class="ref">［$1］</span>')
    .replace(/\n/g, '<br>')
}

async function scrollBottom() {
  await nextTick()
  if (listEl.value) listEl.value.scrollTop = listEl.value.scrollHeight
}

function labelOf(name) {
  return {
    intent: '查询理解', decision: '模型决策', search: '检索条文',
    evidence_delta: '证据入池', verify: '引用核验', gate_triggered: '门控', blocked: '范围检查'
  }[name] || name
}

function detailOf(e) {
  const d = e.data || {}
  if (e.name === 'search') return `「${d.query}」· 命中 ${(d.hits || []).length} 条`
  if (e.name === 'verify') return d.status === 'pass' ? '通过' : '打回重写'
  if (e.name === 'decision') return d.tool || ''
  if (e.name === 'intent') return (d.domains || []).map(x => x.name).join('、') || '未识别案由'
  return ''
}

function send(text) {
  const q = (text ?? input.value).trim()
  if (!q || sending.value) return
  input.value = ''
  sending.value = true

  messages.value.push({ role: 'user', content: q })

  const item = {
    role: 'assistant', content: '', citations: [], events: [],
    status: 'running', streaming: true, showProcess: false, rounds: 0, tokens: 0, elapsed: 0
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
      item.citations = data.citations || []
      item.status = data.status
      item.rounds = data.rounds
      item.tokens = data.tokens
      item.elapsed = data.elapsed_s
      scrollBottom()
    },
    onError: (msg) => {
      item.status = 'error'
      item.content = `请求失败：${msg}`
      sending.value = false
    },
    onDone: () => {
      item.streaming = false
      sending.value = false
      scrollBottom()
    }
  })
}

async function openArticle(id) {
  try { detail.value = await api.article(id) } catch (e) { /* ignore */ }
}

function newChat() {
  sessionId.value = ''
  localStorage.removeItem('civilqa_session')
  messages.value = []
  input.value = ''
}

onMounted(async () => {
  try {
    const h = await api.health()
    provider.value = h.provider
  } catch (e) { /* ignore */ }
  if (sessionId.value) {
    try {
      const s = await api.chatSession(sessionId.value)
      messages.value = (s.messages || []).map(m => ({
        role: m.role,
        content: m.content,
        citations: m.citations || [],
        status: m.role === 'assistant' ? (m.meta?.status || 'passed') : '',
        events: [], showProcess: false, streaming: false,
        rounds: m.meta?.rounds || 0, tokens: m.meta?.tokens || 0, elapsed: 0
      }))
      scrollBottom()
    } catch (e) {
      localStorage.removeItem('civilqa_session')
      sessionId.value = ''
    }
  }
})
</script>

<template>
  <div class="chat-shell">
    <header class="chat-head">
      <div class="row" style="gap: 10px">
        <span class="mark"></span>
        <div>
          <div style="font-size: 14px; font-weight: 600">民法典智能问答</div>
          <div class="small dim">基于《中华人民共和国民法典》1260 条 · 引用可核验</div>
        </div>
      </div>
      <div class="row" style="gap: 8px">
        <button class="btn sm ghost" @click="newChat">新对话</button>
        <router-link to="/admin/dashboard" class="btn sm">管理控制台</router-link>
      </div>
    </header>

    <div v-if="provider === 'fake'" class="banner">
      离线演示模式：未配置模型 API，回答由「条文抽取」模拟生成，仅用于验证链路与引用核验。
    </div>

    <div ref="listEl" class="chat-list">
      <div v-if="isEmpty" class="welcome">
        <h2>遇到民事纠纷，先把法条找对</h2>
        <p class="muted">
          用日常语言描述你的问题。系统会先规划检索、再核对每一条引用，
          找不到依据时宁可拒答，也不会编造条文号。
        </p>
        <div class="ex-grid">
          <button v-for="ex in examples" :key="ex.t" class="ex-card" @click="send(ex.t)">
            <div class="ex-t">{{ ex.t }}</div>
            <div class="ex-d">{{ ex.d }}</div>
          </button>
        </div>
      </div>

      <div v-for="(m, i) in messages" :key="i" class="msg" :class="m.role">
        <div v-if="m.role === 'user'" class="bubble user">{{ m.content }}</div>

        <div v-else class="answer-block">
          <div class="ans-head">
            <span v-if="m.status === 'running'" class="tag neutral">检索与核验中…</span>
            <span v-else class="tag" :class="statusMeta(m.status).cls">{{ statusMeta(m.status).text }}</span>
            <span v-if="m.rounds" class="small dim">{{ m.rounds }} 轮 · {{ m.tokens }} tokens · {{ m.elapsed }}s</span>
            <div class="spacer"></div>
            <button v-if="m.events?.length" class="btn sm ghost" @click="m.showProcess = !m.showProcess">
              {{ m.showProcess ? '收起过程' : '查看过程' }}
            </button>
          </div>

          <div v-if="m.showProcess" class="process">
            <div v-for="(e, j) in m.events" :key="j" class="p-item">
              <span class="p-dot"></span>
              <span class="p-k">{{ labelOf(e.name) }}</span>
              <span class="p-v">{{ detailOf(e) }}</span>
            </div>
          </div>

          <div v-if="m.content" class="answer" v-html="renderAnswer(m.content)"></div>
          <div v-else-if="m.streaming" class="typing"><span></span><span></span><span></span></div>

          <div v-if="m.citations?.length" class="cites">
            <div class="cites-title">引用条文 · {{ m.citations.length }}</div>
            <div v-for="c in m.citations" :key="c.article_id" class="cite-item" @click="openArticle(c.article_id)">
              <div class="cite-id">{{ c.article_id }}</div>
              <div class="cite-txt">{{ c.snippet }}…</div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div class="composer">
      <div class="comp-box">
        <textarea
          v-model="input"
          rows="1"
          placeholder="描述你遇到的民事法律问题…（Enter 发送，Shift+Enter 换行）"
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
.chat-shell { max-width: 860px; margin: 0 auto; padding: 0 24px; height: 100vh; display: flex; flex-direction: column; }
.chat-head { display: flex; align-items: center; justify-content: space-between; padding: 18px 0 14px; border-bottom: 1px solid var(--line); }
.mark { width: 9px; height: 9px; border-radius: 50%; background: var(--accent); box-shadow: 0 0 0 4px var(--accent-soft); }
.banner { margin-top: 10px; font-size: 12px; color: var(--warn); background: var(--warn-soft); border: 1px solid rgba(211,164,78,.2); border-radius: 7px; padding: 7px 12px; }
.chat-list { flex: 1; overflow-y: auto; padding: 24px 2px 20px; }
.welcome { padding-top: 8vh; }
.welcome h2 { font-size: 26px; font-weight: 600; letter-spacing: -0.02em; margin-bottom: 10px; }
.welcome p { max-width: 560px; line-height: 1.9; }
.ex-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 28px; }
.ex-card { text-align: left; background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 14px 16px; cursor: pointer; transition: border-color .15s, background .15s; }
.ex-card:hover { border-color: #3a4250; background: var(--panel-2); }
.ex-t { font-size: 13.5px; color: var(--text); }
.ex-d { font-size: 11.5px; color: var(--dim); margin-top: 3px; }
.msg { margin-bottom: 22px; }
.msg.user { display: flex; justify-content: flex-end; }
.bubble.user { background: var(--accent-soft); border: 1px solid rgba(217,119,87,.22); color: var(--text); padding: 10px 15px; border-radius: 12px 12px 2px 12px; max-width: 78%; font-size: 14px; }
.answer-block { background: var(--panel); border: 1px solid var(--line); border-radius: 12px; padding: 14px 18px 8px; }
.ans-head { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
.process { background: #0b0d11; border: 1px solid var(--line-soft); border-radius: 8px; padding: 10px 12px; margin-bottom: 12px; }
.p-item { display: flex; gap: 8px; font-size: 12px; color: var(--muted); padding: 3px 0; }
.p-dot { width: 4px; height: 4px; border-radius: 50%; background: var(--dim); margin-top: 9px; flex: none; }
.p-k { color: var(--text); width: 68px; flex: none; }
.p-v { font-family: var(--mono); font-size: 11.5px; }
.answer { font-size: 14.5px; line-height: 1.95; color: #e2e6ee; }
.cites { margin-top: 12px; border-top: 1px solid var(--line-soft); padding-top: 10px; }
.cites-title { font-size: 11.5px; color: var(--dim); margin-bottom: 6px; }
.cite-item { padding: 8px 0; border-bottom: 1px dashed var(--line-soft); cursor: pointer; }
.cite-item:last-child { border-bottom: 0; }
.cite-id { font-size: 12.5px; color: var(--accent); font-family: var(--mono); }
.cite-txt { font-size: 12.5px; color: var(--muted); margin-top: 2px; }
.typing { display: flex; gap: 4px; padding: 6px 0 12px; }
.typing span { width: 5px; height: 5px; border-radius: 50%; background: var(--dim); animation: blink 1.2s infinite; }
.typing span:nth-child(2) { animation-delay: .2s; }
.typing span:nth-child(3) { animation-delay: .4s; }
@keyframes blink { 0%, 60%, 100% { opacity: .25 } 30% { opacity: 1 } }
.composer { padding: 10px 0 18px; background: linear-gradient(to top, var(--bg) 70%, transparent); }
.comp-box { display: flex; align-items: flex-end; gap: 8px; background: var(--panel); border: 1px solid var(--line); border-radius: 12px; padding: 8px 8px 8px 14px; }
.comp-box textarea { flex: 1; background: transparent; border: 0; outline: none; color: var(--text); font: inherit; font-size: 14px; resize: none; max-height: 140px; line-height: 1.7; padding: 6px 0; }
.send { background: var(--accent); color: #1a0f0a; border: 0; border-radius: 8px; padding: 8px 16px; font: inherit; font-size: 13px; font-weight: 600; cursor: pointer; }
.send:disabled { opacity: .4; cursor: not-allowed; }
@media (max-width: 720px) { .ex-grid { grid-template-columns: 1fr; } .welcome h2 { font-size: 21px; } }
</style>
