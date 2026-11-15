const BASE = '/api'

/** 未登录 / 会话过期。调用方可用 `e instanceof AuthError` 区分「该跳登录」与「普通报错」。 */
export class AuthError extends Error {}

async function req(path, options = {}) {
  const res = await fetch(BASE + path, {
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    ...options
  })
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = await res.json()
      detail = body.detail || JSON.stringify(body)
    } catch (e) { /* ignore */ }
    // Cookie 是 HttpOnly，前端读不到登录态；401 就是唯一的「未登录」信号。
    // 登录接口自身的 401 是密码错误，不能跳转，否则会丢错误提示。
    if (res.status === 401 && path !== '/auth/login') {
      if (location.pathname !== '/admin/login') location.href = '/admin/login'
      throw new AuthError(detail)
    }
    throw new Error(`${res.status} ${detail}`)
  }
  return res.json()
}

export const api = {
  health: () => req('/health'),
  stats: () => req('/stats'),
  parts: () => req('/parts'),
  scenarios: () => req('/scenarios'),
  articles: (params) => {
    const q = new URLSearchParams(params).toString()
    return req(`/articles?${q}`)
  },
  article: (id) => req(`/article?id=${encodeURIComponent(id)}`),
  retrieval: (query, topK) => req('/retrieval', {
    method: 'POST',
    body: JSON.stringify({ query, top_k: topK || null })
  }),
  ask: (question, mode) => req('/ask', {
    method: 'POST',
    body: JSON.stringify({ question, mode })
  }),
  chatSession: (id) => req(`/chat/session?session_id=${encodeURIComponent(id)}`),
  chatSessions: () => req('/chat/sessions'),
  chatDeleteSession: (id) => req(`/chat/session?session_id=${encodeURIComponent(id)}`, { method: 'DELETE' }),
  evalQuestions: () => req('/eval/questions'),
  traces: () => req('/traces'),
  trace: (session) => req(`/trace?session=${encodeURIComponent(session)}`),
  config: () => req('/config'),
  putConfig: (patch, persist) => req('/config', {
    method: 'PUT',
    body: JSON.stringify({ patch, persist })
  }),
  // ---- 模型与密钥（后端 api/models.py）----
  // 注意：密钥类接口**只写不读**——后端永不回显明文，前端也不缓存 key。
  models: () => req('/models'),
  testModel: (body) => req('/models/test', { method: 'POST', body: JSON.stringify(body) }),
  myKeys: () => req('/my-keys'),
  putMyKey: (body) => req('/my-keys', { method: 'PUT', body: JSON.stringify(body) }),
  deleteMyKey: (provider, model) => req(
    `/my-keys?provider=${encodeURIComponent(provider)}&model=${encodeURIComponent(model)}`,
    { method: 'DELETE' }
  ),
  reload: () => req('/reload', { method: 'POST' }),
  auth: {
    login: (username, password) => req('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username, password })
    }),
    logout: () => req('/auth/logout', { method: 'POST' }),
    me: () => req('/auth/me')
  },
  feedback: (payload) => req('/chat/feedback', { method: 'POST', body: JSON.stringify(payload) }),
  feedbackList: (status = 'open') => req(`/feedback?status=${encodeURIComponent(status)}`),
  reviewFeedback: (id, status) => req(`/feedback/${id}`, { method: 'PATCH', body: JSON.stringify({ status }) }),
  usage: () => req('/usage')
}

export function openStream(path, { onEvent, onResult, onError, onDone }) {
  const es = new EventSource(BASE + path, { withCredentials: true })
  es.onmessage = (e) => {
    let msg
    try { msg = JSON.parse(e.data) } catch (err) { return }
    if (msg.type === 'event') onEvent && onEvent(msg.event, msg.data)
    else if (msg.type === 'result') onResult && onResult(msg.data)
    else if (msg.type === 'row') onEvent && onEvent('row', msg.data)
    else if (msg.type === 'summary') onResult && onResult(msg.data)
    else if (msg.type === 'error') onError && onError(msg.message)
  }
  es.addEventListener('done', () => { es.close(); onDone && onDone() })
  es.onerror = () => { es.close(); onError && onError('连接中断') }
  return es
}

export const STATUS = {
  passed: { cls: 'ok', text: '通过' },
  give_up: { cls: 'warn', text: '已拒答' },
  degraded: { cls: 'warn', text: '门控降级' },
  blocked: { cls: 'bad', text: '超范围' },
  error: { cls: 'bad', text: '异常' },
  running: { cls: 'info', text: '进行中' },
  incomplete: { cls: 'neutral', text: '未收尾' },
  ok: { cls: 'ok', text: '正常' }
}

export function statusMeta(status) {
  return STATUS[status] || { cls: 'neutral', text: status }
}

export function fmtPct(v) {
  return v === null || v === undefined ? '—' : `${(v * 100).toFixed(1)}%`
}

export function fmtNum(v, digits = 3) {
  return v === null || v === undefined ? '—' : Number(v).toFixed(digits)
}

/**
 * 答案富文本渲染：转义 HTML，再把 <ref id="…"/> 协议标记换成可读的引用徽记。
 * 各个页面共用同一份实现，避免「问答页好看、监控页露出原始标记」。
 */
export function renderAnswer(text) {
  return (text || '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/&lt;ref id="([^"]+)"\/&gt;/g, '<span class="ref">［$1］</span>')
    .replace(/\n/g, '<br>')
}

/* ---------- 监控平台 ---------- */
// 与 QA 接口同进程同端口，因此这里只是同一份 req 的不同前缀，不需要跨域配置。

const qs = (params) => {
  const clean = Object.entries(params || {}).filter(([, v]) => v !== '' && v !== null && v !== undefined)
  return new URLSearchParams(clean).toString()
}

export const monitor = {
  status: () => req('/monitor/status'),
  overview: (hours = 24) => req(`/monitor/overview?hours=${hours}`),
  timeseries: (hours = 24, buckets = 24) => req(`/monitor/timeseries?hours=${hours}&buckets=${buckets}`),
  traces: (params) => req(`/monitor/traces?${qs(params)}`),
  trace: (id) => req(`/monitor/trace/${encodeURIComponent(id)}`),
  calls: (params) => req(`/monitor/calls?${qs(params)}`),
  call: (id) => req(`/monitor/call/${encodeURIComponent(id)}`),
  sessions: (params) => req(`/monitor/sessions?${qs(params)}`),
  session: (id) => req(`/monitor/session/${encodeURIComponent(id)}`),
  quality: (hours = 24) => req(`/monitor/quality?hours=${hours}`),
  cost: (hours = 24) => req(`/monitor/cost?hours=${hours}`)
}

export function fmtMs(v) {
  if (v === null || v === undefined) return '—'
  const n = Number(v)
  if (n < 1000) return `${n} ms`
  if (n < 60000) return `${(n / 1000).toFixed(2)} s`
  return `${(n / 60000).toFixed(1)} min`
}

export function fmtTime(ts) {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  const p = (n) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

export function fmtClock(ts) {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  const p = (n) => String(n).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

export function shortId(id) {
  return (id || '').replace(/^tr_|^sp_/, '').slice(0, 10)
}

export function fmtInt(v) {
  if (v === null || v === undefined) return '—'
  return Number(v).toLocaleString('en-US')
}

export const KIND_LABEL = {
  chat: '多轮问答',
  qa: '单次问答',
  eval: '评测',
  external: '外部调用',
  ingest: '建库'
}

export const CALL_LABEL = {
  generation: 'LLM 生成',
  embedding: '向量化',
  rerank: '精排'
}
