const BASE = '/api'

async function req(path, options = {}) {
  const res = await fetch(BASE + path, {
    headers: { 'Content-Type': 'application/json' },
    ...options
  })
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = await res.json()
      detail = body.detail || JSON.stringify(body)
    } catch (e) { /* ignore */ }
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
  evalQuestions: () => req('/eval/questions'),
  traces: () => req('/traces'),
  trace: (session) => req(`/trace?session=${encodeURIComponent(session)}`),
  config: () => req('/config'),
  putConfig: (patch, persist) => req('/config', {
    method: 'PUT',
    body: JSON.stringify({ patch, persist })
  }),
  reload: () => req('/reload', { method: 'POST' })
}

export function openStream(path, { onEvent, onResult, onError, onDone }) {
  const es = new EventSource(BASE + path)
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
  blocked: { cls: 'bad', text: '超范围' }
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
