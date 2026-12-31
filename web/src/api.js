import { esc as mdEsc, extractRefs, render as mdRender, restoreRefs } from './markdown'
import { connectChatJob } from './chatJob.mjs'

const BASE = '/api'

/**
 * 未登录 / 会话过期。调用方可用 `e instanceof AuthError` 区分「该跳登录」与「普通报错」。
 *
 * 不自动跳转的公开路径：这些页面上出现 401 是**正常状态**（还没登录），
 * 而不是「会话过期」。与 main.js 的 `meta.layout === 'blank'` 路由保持一致。
 */
export const PUBLIC_PATHS = ['/', '/admin/login', '/admin/register', '/403']

export function internalReturnPath(value, fallback = '/') {
  if (typeof value !== 'string' || !/^\/(?!\/)/.test(value) || /[\\\u0000-\u001f\u007f]/.test(value)) return fallback
  try {
    const url = new URL(value, 'https://local.invalid')
    if (url.origin !== 'https://local.invalid' || url.pathname.startsWith('//') ||
        /^\/admin\/login\/?$/i.test(url.pathname)) return fallback
    return value
  } catch {
    return fallback
  }
}

export function workspaceEntry(auth) {
  if (auth.has('admin.dashboard')) return '/admin/dashboard'
  const item = (auth.menus.value || []).flatMap(group => group.items || []).find(i => i.path)
  return internalReturnPath(item?.path, '/account')
}

export class AuthError extends Error {}

/**
 * 后端统一错误码（见 app/api/errors.py）。挂到 Error 实例上而不是新造一层包装：
 * 既有调用点全部按 `e.message` 显示，新增字段只做扩展，不改既有读法。
 */
export class ApiError extends Error {
  constructor(message, { status, code, requestId } = {}) {
    super(message)
    this.status = status
    this.code = code || ''
    this.requestId = requestId || ''
  }
}

async function req(path, options = {}) {
  const res = await fetch(BASE + path, {
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    ...options
  })
  if (!res.ok) {
    let detail = res.statusText
    let code = ''
    let requestId = res.headers.get('X-Request-ID') || ''
    try {
      const body = await res.json()
      // detail 可能是字符串（业务错误）或数组（FastAPI 422 校验错误）
      detail = typeof body.detail === 'string'
        ? body.detail
        : (body.detail ? JSON.stringify(body.detail) : JSON.stringify(body))
      code = body.code || code
      requestId = body.request_id || requestId
    } catch (e) { /* 非 JSON 响应（如代理 502 页面）*/ }
    // Cookie 是 HttpOnly，前端读不到登录态；401 就是唯一的「未登录」信号。
    // 登录/注册接口自身的 401 是密码错误，不能跳转，否则会丢错误提示。
    if (res.status === 401 && path !== '/auth/login') {
      // 公开页（登录/注册/403）上的 401 只代表「还没有身份」，不该把用户弹走。
      // 曾经的实现无条件 `location.href = '/admin/login'`，导致注册页一打开就被
      // 跳回登录页（页面挂载时会探测 /auth/me，未登录必然 401）——注册入口事实上
      // 不可用，而服务端路由与构建产物都是好的，光看 200 完全发现不了。
      // 身份探测由路由守卫决定下一页；已挂载的受限页面失效时带回完整路径。
      if (path !== '/auth/me' && !PUBLIC_PATHS.includes(location.pathname)) {
        const next = internalReturnPath(location.pathname + location.search + location.hash)
        location.replace('/admin/login?next=' + encodeURIComponent(next))
      }
      throw new AuthError(detail)
    }
    const error = new ApiError(`${res.status} ${detail}`, { status: res.status, code, requestId })
    if (path.startsWith('/eval/')) {
      try {
        const info = JSON.parse(detail)
        if (info.message) {
          error.message = info.message
          error.detail = info
          error.code = info.code
        }
      } catch { /* Authentication errors can be plain text. */ }
    }
    throw error
  }
  return res.json()
}

export const evaluation = {
  get: path => req(`/eval/${path}`),
  post: (path, body) => req(`/eval/${path}`, { method: 'POST', body: JSON.stringify(body) }),
  upload: (file, token) => req(`/eval/sets${token ? '' : '/preview'}?filename=${encodeURIComponent(file.name)}`, {
    method: 'POST', body: file,
    headers: { 'Content-Type': 'application/octet-stream', ...(token ? { 'X-Eval-Preview': token } : {}) }
  }),
  remove: id => req(`/eval/sets/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  stream: (id, after) => new EventSource(`${BASE}/eval/runs/${encodeURIComponent(id)}/events?after=${after}`, { withCredentials: true }),
  download: (id, format = 'md', variant = 'full') => `${BASE}/eval/runs/${encodeURIComponent(id)}/download?format=${format}&variant=${variant}`,
  template: `${BASE}/eval/sets/template`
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
    register: (username, password, displayName) => req('/auth/register', {
      method: 'POST',
      body: JSON.stringify({ username, password, display_name: displayName || '' })
    }),
    logout: () => req('/auth/logout', { method: 'POST' }),
    me: () => req('/auth/me'),
    changePassword: (oldPassword, newPassword) => req('/auth/password', {
      method: 'POST',
      body: JSON.stringify({ old_password: oldPassword, new_password: newPassword })
    }),
    sessions: () => req('/auth/sessions'),
    revokeSession: (key) => req(`/auth/sessions/${encodeURIComponent(key)}`, { method: 'DELETE' })
  },
  // ---- 身份与权限管理（后端 api/users.py / roles.py / audit.py / configmeta.py）----
  users: (params) => req(`/users?${qs(params)}`),
  createUser: (body) => req('/users', { method: 'POST', body: JSON.stringify(body) }),
  patchUser: (id, body) => req(`/users/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  resetUserPassword: (id, password) => req(`/users/${id}/password`, {
    method: 'POST',
    body: JSON.stringify({ password })
  }),
  roles: () => req('/roles'),
  createRole: (body) => req('/roles', { method: 'POST', body: JSON.stringify(body) }),
  patchRole: (name, body) => req(`/roles/${encodeURIComponent(name)}`, {
    method: 'PATCH',
    body: JSON.stringify(body)
  }),
  deleteRole: (name) => req(`/roles/${encodeURIComponent(name)}`, { method: 'DELETE' }),
  permissions: () => req('/permissions'),
  audit: (params) => req(`/audit?${qs(params)}`),
  auditActions: () => req('/audit/actions'),
  configSchema: () => req('/config/schema'),
  feedback: (payload) => req('/chat/feedback', { method: 'POST', body: JSON.stringify(payload) }),
  feedbackList: (status = 'open', params = {}) => req(`/feedback?${qs({ ...params, status })}`),
  reviewFeedback: (id, data) => req(`/feedback/${encodeURIComponent(id)}`, {
    method: 'PATCH', body: JSON.stringify(typeof data === 'string' ? { status: data } : data)
  }),
  feedbackRegression: (id, data) => req(`/feedback/${encodeURIComponent(id)}/regression`, {
    method: 'POST', body: JSON.stringify(data)
  }),
  job: id => req('/chat/jobs/' + encodeURIComponent(id)),
  ackJob: id => req('/chat/jobs/' + encodeURIComponent(id) + '/ack', { method: 'POST' }),
  usage: () => req('/usage')
}

export function openStream(path, handlers) {
  if (typeof path === 'object') return connectChatJob(path, handlers, req)
  const { onStart, onEvent, onResult, onError, onDone } = handlers
  const es = new EventSource(BASE + path, { withCredentials: true })
  es.onmessage = (e) => {
    let msg
    try { msg = JSON.parse(e.data) } catch (err) { return }
    if (msg.type === 'start') onStart?.(msg.session_id)
    else if (msg.type === 'event') onEvent && onEvent(msg.event, msg.data)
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
  passed: { cls: 'ok', text: '已完成' },
  give_up: { cls: 'warn', text: '查无依据' },
  degraded: { cls: 'warn', text: '未完整作答' },
  blocked: { cls: 'bad', text: '超出范围' },
  error: { cls: 'bad', text: '出错了' },
  cancelled: { cls: 'neutral', text: '已取消' },
  running: { cls: 'info', text: '进行中' },
  incomplete: { cls: 'neutral', text: '未正常结束' },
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

/** 引用 id 形如「《民法典》#第577条」；拆成法典与条号，供紧凑展示。 */
function refParts(id) {
  const s = String(id || '')
  const m = s.match(/^《([^》]+)》#(.+)$/)
  return m ? { law: m[1], article: m[2] } : { law: '', article: s }
}

function escAttr(s) {
  // 顺序必须是 & 最先：否则后面产生的 `&lt;` 会被再次转义成 `&amp;lt;`。
  // 复用 markdown.js 的 esc()（五字符齐全），避免两套转义逻辑漂移。
  return mdEsc(s)
}

/**
 * 答案富文本渲染：把 `\`\`#\`\``/`**`/`1.` 等 Markdown 语法渲染成块级标签，
 * 同时把 `<ref id="…"/>` 协议标记换成紧凑引用编号。
 *
 * 渲染顺序（三步，不可互换，见 web/src/markdown.js 顶部注释）：
 *   ① 抽出 `<ref/>` 成占位符 —— 必须在 Markdown 解析之前，
 *      否则 `<`/`>` 会被转义、`《民法典》#第577条` 里的 `#` 会被当成标题；
 *   ② 在**逐字符转义 + 解析**的解析器里产出块级 HTML（文本全走 esc()）；
 *   ③ 占位符换回 `<button data-ref>` / `<span class="ref">`。
 * 2026-12-15 之前这里只有「转义 + ref + `\n`→`<br>`」，导致模型输出的
 * `## 结论`、`**加粗**`、`1.` 序号以字面量直接可见（v-html 原样注入）。
 *
 * 传入 `opts.citations` 时按引用列表顺序生成 [1]、[2]，与右侧引用面板、
 * 页内引用入口共用同一编号；未传时退回「法典·条号」短标签。
 * `opts.interactive` 为真时渲染成 `<button data-ref="id">`，仍由问答页事件委托
 * 接成「点开右侧引用面板」的入口；其余页面用 `<span>` 只读展示。
 *
 * `opts.plain` 为真时跳过 Markdown，退回旧的「转义 + ref + `<br>`」行为
 * （法条原文等需要保留原始缩进的场景用）。
 */
export function renderAnswer(text, opts = {}) {
  const cites = Array.isArray(opts.citations) ? opts.citations : []
  const index = new Map()
  cites.forEach((c, i) => {
    const id = typeof c === 'string' ? c : (c && (c.id || c.article_id))
    if (id && !index.has(id)) index.set(id, i + 1)
  })

  const refHtml = (rawId) => {
    const meta = refParts(rawId)
    const n = index.get(rawId)
    const label = n ? String(n) : (meta.law ? `${meta.law}·${meta.article}` : meta.article)
    const full = meta.law ? `${meta.law}${meta.article}` : meta.article
    const safeLabel = escAttr(label)
    if (!opts.interactive) {
      return `<span class="ref" title="${escAttr(full)}">[${safeLabel}]</span>`
    }
    return `<button type="button" class="ref ref-btn" data-ref="${escAttr(rawId)}" ` +
      `title="查看引用：${escAttr(full)}">[${safeLabel}]</button>`
  }

  // \r\n / \r 先归一：旧实现只 replace(/\n/g)，正文里残留的裸 \r 会在 pre-wrap
  // 容器里多撑出一行（ObsSessions 的 .bubble-body 就是 pre-wrap）。
  const raw = String(text == null ? '' : text).replace(/\r\n?/g, '\n')
  const { text: body, ids } = extractRefs(raw)
  if (opts.plain) {
    return restoreRefs(mdEsc(body).replace(/\n/g, '<br>'), n => refHtml(ids[n]))
  }
  return restoreRefs(mdRender(body), n => refHtml(ids[n]))
}

/* ---------- 监控平台 ---------- */
// 与 QA 接口同进程同端口，因此这里只是同一份 req 的不同前缀，不需要跨域配置。

const qs = (params) => {
  const clean = Object.entries(params || {}).filter(([, v]) => v !== '' && v !== null && v !== undefined)
  return new URLSearchParams(clean).toString()
}

export const monitor = {
  deliveries: (limit = 50) => req(`/monitor/deliveries?limit=${limit}`),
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


/**
 * 全站统一术语层（2026-12-16）。
 *
 * 为什么集中在这里：同一份后端字段在不同页面被各写一套中文，实测已出现
 * 「验收 / 校验 / 核验」「轨迹 / 链路」「通过 / 合格」三种叫法混用，
 * 演示时同一件事在两页有两个名字。这里单点定义，页面只引用不重写。
 *
 * 取舍原则：面向使用者，不面向实现。
 *   - 说「回答质量检查」而不是「验收判定」（后者的主语是系统，不是用户关心的事）
 *   - 说「作答过程」而不是「决策轨迹」（轨迹是日志术语）
 *   - 说「引用的法条」而不是「引用核验结果」（好坏由状态标签承担，不必写进名词）
 *   - 保留「法条 / 条号 / 案由」等法律域词，它们对目标读者是常用语，不是缩写
 */
export const TERMS = {
  process: '作答过程',
  qualityCheck: '回答质量检查',
  qualityCheckShort: '质量检查',
  citations: '引用的法条',
  citationCheck: '引用核对',
  runRecord: '作答记录',
  runRecordDetail: '作答详情',
  retrieval: '法条检索',
  evidence: '已找到的法条'
}

/**
 * 作答步骤 → 使用者能读懂的一步。
 *
 * 旧版各页各写一份（Chat 的 describe / Bench 的 labelOf / TraceDetail 的
 * EVENT_LABEL），同一事件在三页叫三个名字。现在统一在此处定义。
 */
export const STEP_LABEL = {
  start: '收到问题',
  intent: '理解问题',
  decision: '选择下一步',
  search: '查找法条',
  evidence_delta: '补充法条',
  verify: '核对引用',
  gate_triggered: '暂停作答',
  blocked: '不在受理范围',
  nudge: '提醒尽快作答',
  final: '完成'
}

/**
 * 回答状态 → 一句人话。`cls` 与既有样式绑定不动，只补 `desc` 说明。
 * 原状态词如「门控降级」「超范围」「未收尾」偏内部，用户读不出发生了什么。
 */
/**
 * 角色 → 中文名。
 *
 * 只用于显示，**不参与任何权限判断**（判断一律用 role 原值比对权限点）。
 * 旧界面直接把 admin / auditor / user 印在侧栏，对非技术读者是未解释的英文代号。
 */
export const ROLE_LABEL = {
  admin: '管理员',
  auditor: '审计员',
  user: '普通用户'
}

export function roleLabel(role) {
  return ROLE_LABEL[role] || role || ''
}

export const STATUS_DESC = {
  passed: '回答已完成，引用的法条已核对',
  give_up: '库内没有能支撑结论的条文，按「宁可不答」处理',
  degraded: '作答未完整走完，仅返回已找到的法条',
  blocked: '问题超出民事法律咨询范围',
  error: '本次作答出现异常',
  incomplete: '本次作答未正常结束'
}

export const CALL_LABEL = {
  generation: 'LLM 生成',
  embedding: '向量化',
  rerank: '精排'
}
