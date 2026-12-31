<script setup>
/**
 * 问答页 —— 面向提问者的主界面。
 *
 *   1. 咨询工作区同时支持直接提问与案情草稿，示例只填入可编辑的输入框。
 *   2. **输入框是页面的主角**：圆角、带细阴影、内部有发送按钮，
 *      聚焦时轻微提亮而不是画一圈朱砂。空态时它居中，开聊后落到底部并吸底。
 *   3. **消息不是卡片**：用户消息是右对齐的药丸气泡；助手回答是**无边框正文**
 *      （大模型产品的通行做法是让文字直接坐在画布上），只有引用与操作用轻量的面。
 *   4. **执行过程默认折叠成一行**：等待时显示"正在检索条文…" + 计时，
 *      展开才看到逐步明细。旧版把 8 步摊在回答上方，把答案挤到屏幕外。
 *   5. 中文零字距、正文 15px/1.85，元信息 12px 起。
 */
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { api, openStream, statusMeta, renderAnswer, fmtTime } from '../api'
import { extractRefs, restoreRefs } from '../markdown'
import { useTicker } from '../useAsync'
import { cycleTheme } from '../useTheme'
import CivilMark from '../components/CivilMark.vue'

const route = useRoute()

const messages = ref([])
const input = ref('')
const sending = ref(false)
const sessionId = ref(localStorage.getItem('civilqa_session') || '')
const listEl = ref(null)
const taEl = ref(null)
const provider = ref('')
const articles = ref(null)
let stream = null
let sessionVersion = 0
const followLatest = ref(true)
const sessionDrafts = new Map()
const composeMode = ref('direct')
const correcting = ref(false)
const caseFields = reactive({ facts: '', goal: '', materials: '' })
const factsEl = ref(null)
const goalEl = ref(null)
const casePreview = computed(() => [
  ['事情经过', caseFields.facts], ['想解决的问题', caseFields.goal], ['现有材料', caseFields.materials]
].filter(([, value]) => value.trim()).map(([label, value]) => label + '\n' + value.trim()).join('\n\n'))
const caseSubmission = computed(() => correcting.value && casePreview.value
  ? '案情更正（请以本次信息为准）\n\n' + casePreview.value : casePreview.value)

function savedDraft() {
  return { mode: composeMode.value, direct: input.value, fields: { ...caseFields }, correcting: correcting.value }
}

function putDraft(draft) {
  input.value = draft?.direct || ''
  composeMode.value = draft?.mode || 'direct'
  correcting.value = Boolean(draft?.correcting)
  Object.assign(caseFields, { facts: '', goal: '', materials: '' }, draft?.fields)
}

function focusComposer() {
  nextTick(() => (composeMode.value === 'case' ? factsEl.value : taEl.value)?.focus())
}

function changeMode(mode) {
  composeMode.value = mode
  focusComposer()
}

function chooseExample(example) {
  const structured = composeMode.value === 'case'
  const before = structured ? caseFields.goal : input.value
  const after = !before.trim() ? example : before.includes(example) ? before : before + '\n' + example
  if (structured) caseFields.goal = after
  else input.value = after
  nextTick(() => (structured ? goalEl.value : taEl.value)?.focus())
}

function followUp(index) {
  const previous = messages.value[index - 1]
  if (index < messages.value.length - 1 && previous?.role === 'user' && !input.value.trim()) {
    const question = previous.content.replace(/\s+/g, ' ').trim()
    input.value = '关于“' + question.slice(0, 90) + (question.length > 90 ? '…' : '') + '”，'
  }
  changeMode('direct')
}

function caseFromText(content) {
  const fields = {}
  const labels = { '事情经过': 'facts', '想解决的问题': 'goal', '现有材料': 'materials' }
  const raw = content.replace(/^案情更正（请以本次信息为准）\n\n/, '')
  if (!/^(事情经过|想解决的问题)\n/.test(raw)) return null
  for (const part of raw.split(/\n\n(?=(?:事情经过|想解决的问题|现有材料)\n)/)) {
    const end = part.indexOf('\n')
    const name = labels[part.slice(0, end)]
    if (!name || Object.hasOwn(fields, name)) return null
    fields[name] = part.slice(end + 1)
  }
  return fields
}

function editFacts(index) {
  const original = messages.value[index - 1]
  if (!original || casePreview.value) return
  const fields = original.fields || caseFromText(original.content)
  Object.assign(caseFields, { facts: '', goal: '', materials: '' }, fields || { facts: original.content })
  correcting.value = true
  changeMode('case')
}

function questionsAt(i) {
  const previous = messages.value[i - 1]
  if (previous?.role !== 'user') return []
  const fields = previous.fields || caseFromText(previous.content)
  const focus = fields ? fields.goal || '' : previous.content
  const parts = focus.split(/[？?；;\n]+/).map(p => p.trim()).filter(Boolean)
  return parts.length > 1 && parts.length <= 6 ? parts : []
}

function askAbout(part) {
  const extra = '请结合前面的案情，单独说明“' + part + '”并列出直接依据。'
  if (!input.value.includes(extra)) input.value = [input.value.trim(), extra].filter(Boolean).join('\n')
  changeMode('direct')
}

function sessionText() {
  const content = ['民事咨询记录', '根据本页当前内容导出。答复仅供参考，请核对原文并注意个人信息。']
  for (const m of messages.value) {
    if (m.role === 'user') {
      content.push('【提问】', m.content)
      continue
    }
    const label = m.status === 'give_up' ? '暂未作答' : m.status === 'interrupted' ? '已停止等待' : statusMeta(m.status).text
    content.push('【答复】' + label, m.content ? answerText(m) : m.connectionNote || '本次未收到回答')
    if (m.reviewNote) content.push('审阅说明\n' + m.reviewNote)
  }
  return content.join('\n\n')
}

function exportSession() {
  const url = URL.createObjectURL(new Blob(['\uFEFF', sessionText()], { type: 'text/plain;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = '民事咨询记录.txt'
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 2000)
}

function keepDraft() {
  if (input.value.trim() || casePreview.value || composeMode.value === 'case') sessionDrafts.set(sessionId.value, savedDraft())
  else sessionDrafts.delete(sessionId.value)
}

const { now, start: startClock, stop: stopClock } = useTicker(200)

const examples = [
  { t: '定金和订金有什么区别？', d: '合同订立 · 违约责任', icon: 'M5 3h10l4 4v14H5z M14 3v5h5 M9 12h6 M9 16h4' },
  { t: '房东不退押金怎么办？', d: '租赁合同 · 返还义务', icon: 'M2 11l10-8 10 8 M5 9v12h5v-7h4v7h5V9' },
  { t: '楼上装修噪音扰民怎么办？', d: '相邻关系 · 侵权责任', icon: 'M3 10v4 M7.5 6v12 M12 3v18 M16.5 8v8 M21 10v4' },
  { t: '借钱没写借条还能要回来吗？', d: '借款合同 · 证据', icon: 'M3 6h16v5 M3 6l12-3v3 M3 6v14h16v-4 M21 11h-5a2.5 2.5 0 0 0 0 5h5z' }
]

const isEmpty = computed(() => messages.value.length === 0)
const canSend = computed(() => !sending.value &&
  (composeMode.value === 'case' ? Boolean(caseFields.facts.trim() || caseFields.goal.trim()) : Boolean(input.value.trim())))

/* 验收层 step → 用户能读懂的一句话。
   step 取值来自 app/verify/verdict.py（pass / empty / no_answer / smalltalk /
   anchor_blocking / all_dangling / number_anchor / too_many_refs / no_citation /
   chain_repair / chain_partial / support_gate），新增一种就落到末位兜底，
   不会把英文 token 直接吐给用户。 */
const VERIFY_REASON = {
  empty: '回答正文是空的',
  no_answer: '还没查法条就说「无法回答」',
  anchor_blocking: '引用的法条不存在，或已经失效',
  all_dangling: '引用的条号在本次查到的法条里都找不到',
  number_anchor: '回答里的金额、期限等数字，法条原文中查不到',
  too_many_refs: '引用条数过多，正在精简',
  no_citation: '回答没有标注依据的法条',
  chain_repair: '说的道理和被引用的法条对不上',
  chain_partial: '有些说法缺少法条依据',
  support_gate: '结论缺少法条依据',
  issue_gap: '正在逐项核对分问与引文'
}

/* 从 checks 里取「已删除的悬空引用条数」（`dangling_stripped:N`）。
   注意这只代表**本次验收轮**的剥离量；交付答案的剥离量由后端
   `result.stripped` 单独给出（打回轮的剥离与用户看到的答案无关）。 */
function strippedCount(checks) {
  for (const c of checks || []) {
    const m = /^dangling_stripped:(\d+)$/.exec(String(c))
    if (m) return Number(m[1])
  }
  return 0
}

/* ── 引擎事件 → 一行可读的进度 ──
   只讲「系统做了什么」。不展示模型原始推理：法律场景里未经核验的推理
   会被当成结论，而过程是确定性代码产出的、可核验的事实。 */
function describe(e) {
  const d = e.data || {}
  if (e.name === 'start') return { label: '收到问题', detail: '开始为你查找法条', tone: '' }
  if (e.name === 'intent') {
    const parts = []
    const domains = (d.domains || []).map(x => x.name)
    if (domains.length) parts.push(`案由 ${domains.join('、')}`)
    if ((d.chapters || []).length) parts.push(`章 ${d.chapters.join('、')}`)
    if ((d.explicit_articles || []).length) parts.push(`点名第 ${d.explicit_articles.join('、')} 条`)
    if (d.procedural) parts.push('检测到程序法信号')
    /* 2026-12-15：这里的文案曾与后端真实行为矛盾——后端没有「通用检索」这个分支，
         它只是**不加编先验**；而且章先验在无案由时**仍然生效**（hybrid 只看
         intent.chapters）。旧文案让「系统凭什么检索」无法从界面复核。
         现在读后端给的确定性 route（focused / chapter_only / generic），
         三态各有准确说法，不再自造「通用检索」。 */
    const route = d.route || (domains.length ? 'focused' : ((d.chapters || []).length ? 'chapter_only' : 'generic'))
    const tail = route === 'generic'
      ? '未识别出明确案由，将在全库范围内查找'
      : (route === 'chapter_only' ? '未定位到具体编，按相关章节优先查找' : '')
    const text = [parts.join(' · '), tail].filter(Boolean).join(' → ')
    return { label: '理解问题', detail: text || '未识别出明确案由，将在全库范围内查找', tone: '' }
  }
  if (e.name === 'decision') {
    const args = d.args || {}
    if (d.valid === false) return { label: '重新尝试', detail: '本次输出未通过格式检查，已要求重新作答', tone: 'warn' }
    if (d.tool === 'submit_plan') {
      const qs = args.queries || []
      return { label: '规划查找', detail: `准备查找 ${qs.length} 组关键词：${qs.map(q => `「${q}」`).join(' ')}`, tone: '' }
    }
    if (d.tool === 'search_knowledge') return { label: '补充查找', detail: `再查一次「${args.query || ''}」`, tone: '' }
    if (d.tool === 'submit_answer') return { label: '组织回答', detail: '依据查到的法条撰写回答，随后逐条核对引用', tone: '' }
    return { label: '选择下一步', detail: d.tool || '—', tone: '' }
  }
  if (e.name === 'search') {
    const hits = d.hits || []
    const head = hits.slice(0, 3).map(h => String(h).replace(/^《[^》]*》#/, '')).join('、')
    return {
      label: '查找法条',
      detail: `「${d.query}」找到 ${hits.length} 条${head ? `：${head}${hits.length > 3 ? ' 等' : ''}` : ''}`,
      tone: hits.length ? 'ok' : 'warn'
    }
  }
  if (e.name === 'evidence_delta') {
    const miss = d.no_progress_rounds
    return {
      label: '补充法条',
      detail: `新增 ${d.new} 条${miss ? ` · 已连续 ${miss} 轮没有新发现` : ''}`,
      tone: d.new ? 'ok' : 'warn'
    }
  }
  if (e.name === 'verify') {
    if (d.status === 'pass') {
      const raw = (d.checks || []).join(' · ')
      const n = d.citations?.length || 0
      const stripped = strippedCount(d.checks)
      return {
        label: '核对引用',
        detail: `通过${n ? `，${n} 条法条可核对` : ''}${stripped ? `，已删去 ${stripped} 处查不到出处的引用` : ''}`,
        raw,
        tone: 'ok'
      }
    }
    /* 打回原因必须是**人话**：旧实现把内部字段名直接贴进正文
       （`打回（number_anchor）· refs:8 · dangling_stripped:6`），
       用户既分不清哪个是错误、哪个是数量，真实原因还可能被 slice(0,2) 切掉。
       现在 L1 只给中文原因，原始 checks 留在「技术详情」里（raw 字段）。 */
    return {
      label: '核对引用',
      detail: VERIFY_REASON[d.step] || '未通过，正在据此修改回答',
      raw: (d.checks || []).join(' · '),
      tone: 'bad'
    }
  }
  if (e.name === 'gate_triggered') return { label: '暂停作答', detail: `本次作答提前结束：${d.reason}`, tone: 'bad' }
  if (e.name === 'blocked') return { label: '不在受理范围', detail: d.reason || '这不是民事法律问题', tone: 'bad' }
  if (e.name === 'nudge') return { label: '提醒尽快作答', detail: '已查找多轮，要求尽快给出回答', tone: 'warn' }
  return { label: e.name, detail: '', tone: '' }
}

// 相邻事件的 ts 差值 = 这一步真实花掉的时间（含等待模型的时间）
function stepCost(m, i) {
  const list = m.events || []
  const cur = list[i]?.data?.ts ?? 0
  const prev = i > 0 ? (list[i - 1]?.data?.ts ?? 0) : 0
  const cost = Math.max(0, cur - prev)
  return cost < 0.05 ? '—' : `${cost.toFixed(1)}s`
}

function elapsedOf(m) {
  if (m.streaming && m.startedAt) return (now.value - m.startedAt) / 1000
  return m.elapsed || 0
}

/** 等待期告诉用户「此刻在等什么」——首字延迟里最重要的一行字。 */
function waitingLabel(m) {
  if (m.stopping) return '正在取消作答…'
  const last = (m.events || [])[m.events.length - 1]
  if (!last) return '正在准备…'
  if (last.name === 'start') return '正在理解你的问题…'
  if (last.name === 'intent') return '正在查找相关法条…'
  if (last.name === 'verify') return last.data?.status === 'pass' ? '引用已核对，正在整理答复…' : '正在根据核对结果修改回答…'
  if (last.name === 'decision' && last.data?.tool === 'submit_answer') return '正在逐条核对引用的法条…'
  if (last.name === 'blocked' || last.name === 'gate_triggered') return '正在收尾…'
  return '正在继续查找…'
}

/** 折叠状态下的一行摘要：最后一步动作 + 计时。 */
function progressLine(m) {
  const last = (m.events || [])[m.events.length - 1]
  const label = m.streaming ? waitingLabel(m)
    : m.status === 'interrupted' ? '已停止等待'
      : m.status === 'error' ? '连接已结束' : (last ? describe(last).label : '已完成')
  return `${label} · ${elapsedOf(m).toFixed(0)}s`
}

const showSteps = (m) => m.streaming || (m.events && m.events.length > 0)

function trackReading() {
  const el = listEl.value
  if (el) followLatest.value = el.scrollHeight - el.clientHeight - el.scrollTop <= 56
}

async function scrollBottom(force = false) {
  if (force) followLatest.value = true
  await nextTick()
  if (!listEl.value || !followLatest.value) return
  listEl.value.scrollTop = listEl.value.scrollHeight
}

async function revealAnswer(item) {
  await nextTick()
  const el = listEl.value
  if (messages.value[item.__index] !== item) return
  const body = el?.querySelector?.(`[data-message-index="${item.__index}"]`)
  if (!followLatest.value || !body?.getBoundingClientRect || !el.getBoundingClientRect) return
  el.scrollTop += body.getBoundingClientRect().top - el.getBoundingClientRect().top - 20
  trackReading()
}

function rememberSession(sid) {
  if (typeof sid !== 'string' || !sid.trim()) return
  sessionId.value = sid
  try { localStorage.setItem('civilqa_session', sid) } catch { /* keep it for the current tab */ }
}

function pendingJob(sid, value) {
  if (!sid) return ''
  try {
    const key = 'civilqa_pending_' + sid
    if (value === null) window.sessionStorage?.removeItem(key)
    else if (value) window.sessionStorage?.setItem(key, value)
    return window.sessionStorage?.getItem(key) || ''
  } catch { return '' }
}

async function stopWaiting() {
  const item = messages.value.at(-1)
  if (!sending.value || !item?.streaming || item.stopping) return
  if (stream?.cancel) {
    item.stopping = true
    item.jobNote = '正在请求取消，等待服务确认…'
    try {
      await stream.cancel()
    } catch {
      item.stopping = false
      item.jobNote = '尚未确认取消，仍在接收本次结果。可以稍后再试。'
    }
    return
  }
  sessionVersion++
  stream?.close()
  stream = null
  if (item.status === 'running') {
    item.status = 'interrupted'
    item.connectionNote = '已停止接收本次回答。稍后可从历史会话查看服务器保存的结果。'
  }
  item.elapsed = item.elapsed || Math.max(0, (Date.now() - item.startedAt) / 1000)
  item.streaming = false
  sending.value = false
  stopClock()
  nextTick(() => taEl.value?.focus())
}

function canRecover(index) {
  const question = messages.value[index - 1]
  if (sending.value || question?.role !== 'user') return false
  return question.fields ? !casePreview.value : !input.value.trim()
}

function restoreQuestion(index) {
  if (!canRecover(index)) return
  const original = messages.value[index - 1]
  if (original.fields) {
    Object.assign(caseFields, original.fields)
    correcting.value = Boolean(original.correcting)
    changeMode('case')
  } else {
    input.value = original.content
    changeMode('direct')
  }
}

/** 输入框随内容长高（最多 200px），这是对话产品的标准行为 */
function autoGrow() {
  const el = taEl.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 200) + 'px'
}
watch([input, composeMode], () => nextTick(autoGrow))

function send(text) {
  const structured = text === undefined && composeMode.value === 'case'
  const q = (text ?? (structured ? caseSubmission.value : input.value)).trim()
  if (!q || sending.value || (structured && !canSend.value)) return
  const version = ++sessionVersion
  sessionDrafts.delete(sessionId.value)
  const fields = structured ? { ...caseFields } : null
  const correction = structured && correcting.value
  if (structured) {
    correcting.value = false
    Object.assign(caseFields, { facts: '', goal: '', materials: '' })
    composeMode.value = 'direct'
  } else input.value = ''
  sending.value = true
  startClock()

  messages.value.forEach(m => { if (m.role === 'assistant') m.showProcess = false })
  messages.value.push({ role: 'user', content: q, fields, correcting: correction })

  // 事件回调直接写 item，使用响应式对象让明细随每次事件更新，不依赖计时器刷新。
  const item = reactive({
    role: 'assistant', content: '', citations: [], events: [],
    status: 'running', streaming: true, showProcess: false,
    message_id: null,
    startedAt: Date.now(), rounds: 0, tokens: 0, elapsed: 0, trace_id: ''
  })
  messages.value.push(item)
  // 身份标：引用面板用它判断「当前显示的是不是这条回答的引用」。
  // 用 push 后的真实下标，避免与 v-for 的 i 漂移。
  item.__index = messages.value.length - 1
  scrollBottom(true)

  subscribeAnswer(item, version, { question: q, session_id: sessionId.value })
}

function subscribeAnswer(item, version, payload) {
  stream = openStream(payload, {
    onStart: (sid, id) => {
      if (version !== sessionVersion) return
      rememberSession(sid)
      item.jobId = id
      pendingJob(sid, id)
    },
    onReconnecting: () => {
      if (version === sessionVersion && !item.stopping) item.jobNote = '连接中断，正在恢复原任务…'
    },
    onEvent: (name, data) => {
      if (version !== sessionVersion || name === 'row') return
      if (!item.stopping) item.jobNote = ''
      item.events.push({ name, data })
      scrollBottom()
    },
    onResult: (data) => {
      if (version !== sessionVersion) return
      rememberSession(data.session_id)
      pendingJob(sessionId.value, null)
      item.jobNote = ''
      delete item.connectionNote
      item.content = data.answer
      item.message_id = data.message_id || null
      item.citations = data.citations || []
      item.status = data.status
      item.rounds = data.rounds
      item.tokens = data.tokens
      item.elapsed = data.elapsed_s
      item.trace_id = data.trace_id || ''
      item.evidence = data.evidence_stats
      // 交付答案里被剥离的悬空引用（后端 `result.stripped`，仅 pass 时有值）。
      item.stripped = data.stripped || []
      // 默认展开：回答一到就把它自己的引用装进右侧面板，读者不用先点一次。
      // 这里**不移动焦点**——用户此刻多半还在输入框里，抢焦点会打断下一步操作。
      // 若用户此前主动折叠了面板，这里也不强行弹回（citeCollapsed 由用户掌控）。
      if (item.citations.length && (followLatest.value || !citeHasContext.value)) mountCites(item, item.citations[0].id || item.citations[0].article_id)
      // 零引用时必须把面板清掉：否则右侧还挂着上一条回答的引用，
      // 用户会以为「这条没有依据的回答」其实有 6 条依据（前端评审 2026-12-15）。
      else if (!item.citations.length && followLatest.value) closeCites(false)
      // 正文此刻才被 v-html 写入（onResult 之前答案是空的）。.ref-btn 的 .on
      // 是 syncAnswerRefs 用 DOM 直接 toggle 的，v-html 重写会把它清掉，
      // 因此挂载面板后补一次同步，保证「默认选中的首条」在正文里也是高亮的。
      nextTick(syncAnswerRefs)
      revealAnswer(item)
    },
    onError: (msg, code) => {
      if (version !== sessionVersion) return
      item.jobNote = ''
      item.canReconnect = code === 'disconnected' && Boolean(item.jobId)
      if (item.jobId && !item.canReconnect) pendingJob(sessionId.value, null)
      sessionVersion++
      stream?.close()
      stream = null
      // 末尾的 done 丢失时，已经收到的完整回答仍可阅读。
      if (item.status === 'running') {
        if (followLatest.value || citePanel.value?.messageIndex === item.__index) closeCites(false)
        item.status = code === 'cancelled' ? 'cancelled' : 'error'
        item.connectionNote = msg || '连接中断，请稍后重试。'
      }
      item.streaming = false
      sending.value = false
      stopClock()
    },
    onDone: () => {
      if (version !== sessionVersion) return
      sessionVersion++
      stream = null
      item.streaming = false
      sending.value = false
      stopClock()
      if (item.status === 'running') {
        item.status = 'error'
        item.connectionNote = '连接已结束，尚未收到完整回答。'
      }
    }
  })
}

function resumeAnswer(item) {
  if (sending.value || !item.jobId || messages.value.at(-1) !== item) return
  item.status = 'running'
  item.events = []
  item.connectionNote = ''
  item.jobNote = '正在恢复原任务…'
  item.streaming = true
  item.canReconnect = false
  item.stopping = false
  sending.value = true
  startClock()
  subscribeAnswer(item, ++sessionVersion, { job_id: item.jobId })
}

async function restorePending(sid, version) {
  const id = pendingJob(sid)
  if (!id || sending.value) return
  try {
    const snapshot = await api.job(id)
    if (version !== sessionVersion || sessionId.value !== sid || sending.value) return
    if (snapshot.session_id !== sid || ['failed', 'cancelled'].includes(snapshot.status)) {
      pendingJob(sid, null)
      return
    }
    if (snapshot.status === 'completed' && snapshot.message_id &&
        messages.value.some(m => m.role === 'assistant' && m.message_id === snapshot.message_id)) {
      await nextTick()
      if (sessionVersion !== version || sessionId.value !== sid) return
      if (!snapshot.delivered) await api.ackJob(id)
      if (pendingJob(sid) !== id) return
      pendingJob(sid, null)
      return
    }
    messages.value.push({ role: 'user', content: snapshot.question || '继续接收上次提问的结果' })
    const item = reactive({ role: 'assistant', __index: messages.value.length, jobId: id, content: '',
      citations: [], events: [], startedAt: snapshot.created_at * 1000 || Date.now() })
    messages.value.push(item)
    resumeAnswer(item)
    scrollBottom(true)
  } catch (e) {
    if ([404, 410].includes(e.status) && pendingJob(sid) === id) pendingJob(sid, null)
  }
}

function onKeydown(e) {
  // Enter 发送 / Shift+Enter 换行 / 输入法组合中不发送
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    if (canSend.value) send()
  }
}

/** 引用 id 形如「《民法典》#第577条」或「《劳动合同法》#第10条」，拆成法典与条号两段显示 */
function citeParts(raw) {
  const s = String(raw || '')
  const m = s.match(/^(《[^》]+》)#(.+)$/)
  return m ? { law: m[1], no: m[2] } : { law: '', no: s }
}

/* ── 引用面板（问答与引用整合为同一页面的两栏）──
   设计要点：
   - **桌面默认展开**：回答一生成、只要带引用，右侧面板就自动出现并把首条设为当前项，
     读者不需要先点一次「查看引用」才知道有出处。正文同时收窄让位（≥1200px）。
   - **可折叠**：面板标题栏有折叠按钮；折叠 ≠ 关闭 —— 折叠后正文恢复原宽，
     但面板状态、当前选中项、已取到的条文全文都保留，再展开时原地还原。
     这也是为什么用 v-show 而不是 v-if：v-show 才能保住滚动位置与已加载内容。
   - **会话内保持**：桌面端主动折叠后，后续追问保持折叠，切换会话时复位。
   - **窄屏**（<1200px）默认收起，主动点击后显示底部弹层，避免遮挡新回答。

   焦点与键盘：展开时焦点移入当前条的折叠头；Esc 关闭并把焦点还给触发它的元素；
   面板内 ↑/↓ 切换、Home/End 到首末。 */
const citePanel = ref(null)      // { items } —— null 表示「没有任何引用上下文」
const citeActive = ref('')       // 当前展开/高亮的引用 id
const citeCollapsed = ref(false) // 用户主动折叠（会话内保持，刷新复位）
const citeBody = reactive({})    // id -> { loading, error, data }
/* 交付答案里被剥离的悬空引用条数（后端 `result.stripped`）。
   为什么不用 checks 里的 `dangling_stripped:N`：那个在打回轮也会写，
   拿它当「已交付答案删了几条」会算错（架构/前端评审 2026-12-15 一致结论）。 */
const citeStripped = ref(0)
const copiedId = ref('')
const copyError = ref(false)
let copiedTimer = null
const citePanelEl = ref(null)
const citeExpandEl = ref(null)
const compactMedia = window.matchMedia?.('(max-width: 1199px)')
const compact = ref(Boolean(compactMedia?.matches))
let citeReturnEl = null          // 折叠/关闭后要归还焦点的元素

// 有引用上下文（哪怕折叠了）就算「页面是两栏形态」
const citeHasContext = computed(() => Boolean(citePanel.value))
// 真的显示面板 = 有上下文且未折叠
const citeOpen = computed(() => citeHasContext.value && !citeCollapsed.value)
const citeModal = computed(() => compact.value && citeOpen.value)

function onCompactChange(e) {
  compact.value = e.matches
  if (!citeModal.value) return
  if (histOpen.value) {
    citeCollapsed.value = true
    return
  }
  // 从常驻侧栏变为底部弹层时，焦点不能留在将要 inert 的背景中。
  if (!citePanelEl.value?.contains?.(document.activeElement)) {
    nextTick(() => citePanelEl.value?.querySelector('.cp-item.on .cp-trigger')?.focus())
  }
}
// 在计算属性内读取 citeBody，面板才能在异步请求结束后显示全文或错误状态。
const citeItems = computed(() => (citePanel.value?.items || []).map(citeOf))
const relatedOnly = computed(() => citePanel.value?.status !== 'passed')
const citeQuery = ref('')
const keyword = computed(() => citeQuery.value.trim())
// 只在实际取到的全文中逐字查找，不把摘要当作完整语料。输入不进入正则或 HTML。
const matches = computed(() => {
  const text = citeBody[citeActive.value]?.data?.text || ''
  return keyword.value ? text.split(keyword.value) : [text]
})
const matchNumber = ref(0)
watch([keyword, citeActive], () => { matchNumber.value = 0 }, { flush: 'sync' })

// 只在用户主动定位时滚动，不移动搜索框焦点，也不把字面匹配当成结论的依据。
function locateMatch(step) {
  const count = matches.value.length - 1
  if (!count) return
  const start = matchNumber.value || (step < 0 ? 1 : 0)
  matchNumber.value = ((start - 1 + step + count) % count) + 1
  const marks = citePanelEl.value?.querySelectorAll('.cp-item.on .cp-law mark')
  marks?.[matchNumber.value - 1]?.scrollIntoView({ block: 'center' })
}

/** 一条引用的完整展示数据：先用消息里已有的 snippet 兜底，再把 /api/article 的正文补进来。 */
function citeOf(c) {
  const id = c.id || c.article_id || ''
  const parts = citeParts(id)
  const body = citeBody[id] || {}
  return {
    id,
    law: (c.law || parts.law || '—').replace(/[《》]/g, ''),
    no: c.article_no_cn || parts.no || id,
    snippet: c.snippet || '',
    context: c.context || '',
    loading: Boolean(body.loading),
    error: body.error || '',
    full: body.data?.text || ''
  }
}

/**
 * 把某条消息的引用装进面板。
 * `focus` 为真时才移动焦点——自动展开（回答刚生成）不该抢走用户正在输入的焦点，
 * 只有用户**主动点击**引用徽记时才需要把焦点跟进面板。
 */
async function mountCites(m, id, { focus = false, returnEl = null } = {}) {
  const items = m.citations || []
  if (!items.length) return
  // messageIndex 记录「这批引用属于哪一条回答」：跨消息点胶囊时据此判断要不要重挂，
  // 否则面板会一直停在最早上一条回答的引用上（条数与选中项都对不上）。
  citePanel.value = { items, status: m.status, messageIndex: m.__index ?? null }
  citeQuery.value = ''
  citeReturnEl = null
  citeActive.value = id || items[0].id || items[0].article_id
  // 剥离量跟着「哪一条回答的引用」走，不能跨消息残留。
  // null = 未知（历史回放），此时不渲染该句，而不是显示「0 处」。
  citeStripped.value = Array.isArray(m.stripped) ? m.stripped.length : null
  // 主动点击时顺带展开（若之前折叠过，点引用的意图就是「我要看」）
  if (focus) citeCollapsed.value = false
  else if (compact.value) citeCollapsed.value = true
  await nextTick()
  syncAnswerRefs()
  // 加载全文与移动焦点互不依赖。慢请求返回时用户可能已经切到另一条。
  loadCite(citeActive.value)
  if (focus) {
    citeReturnEl = returnEl || document.activeElement
    const trigger = citePanelEl.value?.querySelector('.cp-item.on .cp-trigger')
    if (trigger) {
      trigger.focus()
      trigger.scrollIntoView({ block: 'nearest' })
    }
  }
}

/** 匿名用户也能复制题录和库内原文。剪贴板被禁止时仍可手动选取正文。 */
async function copyCite(c, full = false) {
  const text = `《${c.law}》${c.no}` + (full ? `\n${c.full}` : '')
  return copyText(text, full ? c.id + ':text' : c.id)
}

// 与 renderAnswer 共用协议解析与题录顺序。正文可重复标注同一条，未随回答交付的条号不编序。
function copyAnswer(m) {
  if (m.role !== 'assistant' || !m.content || m.streaming) return
  return copyText(answerText(m), m)
}

function answerText(m) {
  const sources = (m.citations || []).map(c => c.id || c.article_id || '')
  const { text, ids } = extractRefs(m.content)
  const body = restoreRefs(text, i => {
    const id = ids[i] || ''
    const n = id ? sources.indexOf(id) : -1
    return n < 0 ? '[' + id.replace('#', '') + '（未附原文）]' : '[' + (n + 1) + ']'
  })
  const lines = sources.map((id, i) => '[' + (i + 1) + '] ' + id.replace('#', ''))
  const heading = m.status === 'passed' ? '引用法条' : '相关条文（仅供查阅，未确认能支持结论）'
  return lines.length ? [body, '', heading, ...lines].join('\n') : body
}

async function copyText(text, target) {
  let ok = true
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    // 非安全上下文（http 局域网访问）没有 clipboard API：退回临时 textarea。
    const ta = document.createElement('textarea')
    ta.value = text
    ta.setAttribute('readonly', '')
    ta.style.position = 'fixed'
    ta.style.opacity = '0'
    document.body.appendChild(ta)
    const focused = document.activeElement
    ta.select()
    try { ok = document.execCommand('copy') } catch { ok = false }
    document.body.removeChild(ta)
    focused?.focus({ preventScroll: true })
  }
  copiedId.value = target
  copyError.value = !ok
  if (copiedTimer) clearTimeout(copiedTimer)
  copiedTimer = setTimeout(() => { copiedId.value = '' }, 1800)
}

/** 面板内点某条 / 正文里点引用徽记 → 都走这里，保证「选中 + 滚动 + 高亮」一致。 */
async function selectCite(id, { focus = false } = {}) {
  if (!id) return
  if (citeCollapsed.value) citeCollapsed.value = false
  citeActive.value = id
  loadCite(id)
  await nextTick()
  syncAnswerRefs()
  const el = citePanelEl.value?.querySelector(`[data-cite-id="${cssEscape(id)}"]`)
  if (el) {
    const trigger = el.querySelector('.cp-trigger')
    trigger?.scrollIntoView({ block: 'nearest' })
    // 保持选中态，并短暂提亮刚定位到的条目。
    el.classList.remove('flash')
    void el.offsetWidth
    el.classList.add('flash')
    if (focus) trigger?.focus({ preventScroll: true })
  }
}

// v-html 正文保持原位，更新按钮状态和回跳目标，避免重绘打断用户选中文字。
const answerLinks = ref([])
// Live models often write the full article name directly. Bind only exact, delivered IDs
// inside text nodes, never code examples, links or a different turn's citations.
function linkArticleNames(el, citations) {
  if (!el.ownerDocument || !citations?.length) return
  const ids = new Map()
  for (const cite of citations) {
    const id = cite.id || cite.article_id
    if (!/^《[\u4e00-\u9fff]{2,32}》#第[1-9]\d{0,4}条$/.test(id)) continue
    ids.set(id.replace('#', ''), id)
    if (cite.article_no_cn) ids.set(id.split('#')[0] + cite.article_no_cn, id)
  }
  if (!ids.size) return
  const doc = el.ownerDocument
  const walker = doc.createTreeWalker(el, doc.defaultView.NodeFilter.SHOW_TEXT)
  const nodes = []
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    if (n.data.includes('《') && !n.parentElement.closest('a,pre,code,button')) nodes.push(n)
  }
  for (const node of nodes) {
    const fragment = doc.createDocumentFragment()
    let start = 0
    for (const match of node.data.matchAll(/《[\u4e00-\u9fff]{2,32}》第[一二三四五六七八九十百千万零〇\d]{1,12}条/g)) {
      const id = ids.get(match[0])
      if (!id) continue
      // Markdown emphasis can split “第…条” and its numbered suffix into separate text nodes.
      const end = match.index + match[0].length
      let suffix = node.data.slice(end)
      if (/^\s*(?:之\s*)?$/.test(suffix)) {
        const paragraph = node.parentElement.closest('p, li, td, th, blockquote, .ans-body') || el
        const remaining = doc.createRange()
        remaining.setStart(node, end)
        remaining.setEnd(paragraph, paragraph.childNodes.length)
        suffix = remaining.toString()
      }
      if (/^\s*之\s*[一二三四五六七八九十百千万零〇\d０-９]/.test(suffix)) continue
      const button = doc.createElement('button')
      button.type = 'button'
      button.className = 'ref ref-btn named-ref'
      button.dataset.ref = id
      button.textContent = match[0]
      fragment.append(node.data.slice(start, match.index), button)
      start = end
    }
    if (start) {
      fragment.append(node.data.slice(start))
      node.replaceWith(fragment)
    }
  }
}
// 会话回放可能以无引文的回答结束。此时关闭面板发生在 DOM 更新前。
watch(messages, syncAnswerRefs, { flush: 'post' })
function syncAnswerRefs() {
  const active = citeActive.value
  const links = []
  document.querySelectorAll('.ans-body').forEach(el => {
    const message = messages.value[el.dataset?.messageIndex]
    if (message?.status === 'passed') linkArticleNames(el, message.citations)
  })
  document.querySelectorAll('.ans-body .ref-btn').forEach((btn) => {
    // 连续追问可能反复引用同一法条，选中态只属于当前面板对应的回答。
    const index = btn.closest('.ans-body')?.dataset.messageIndex
    const id = btn.getAttribute('data-ref') || ''
    const source = messages.value[index]?.citations?.find(c => (c.id || c.article_id) === id)
    const selected = Boolean(source && index === String(citePanel.value?.messageIndex) && id === active)
    btn.disabled = !source || (btn.classList.contains?.('named-ref') && messages.value[index]?.status !== 'passed')
    const name = id.replace('#', '')
    btn.title = source ? name + (source.snippet ? '\n摘要 · ' + source.snippet : '') : name + '（未附原文）'
    btn.setAttribute('aria-label', source ? '查看原文 ' + name : btn.title)
    btn.classList.toggle('on', selected)
    if (selected) {
      btn.setAttribute('aria-current', 'true')
      links.push(btn)
    } else btn.removeAttribute('aria-current')
  })
  if (links.length || answerLinks.value.length) answerLinks.value = links
}

async function locateAnswer() {
  const links = answerLinks.value
  const target = links.includes(citeReturnEl) ? citeReturnEl : links[0]
  if (!target?.isConnected) return
  citeReturnEl = target
  if (citeModal.value) citeCollapsed.value = true
  await nextTick()
  target.focus({ preventScroll: true })
  target.scrollIntoView({ block: 'center' })
}

/** 正文里的 `<button class="ref" data-ref>` → 定位到对应条文。 */
function onAnswerRefClick(m, e) {
  const btn = e.target.closest ? e.target.closest('[data-ref]') : null
  if (!btn) return
  const id = btn.getAttribute('data-ref')
  if (!m.citations?.some(c => (c.id || c.article_id) === id)) return
  if (!citePanel.value || citePanel.value.messageIndex !== m.__index) {
    mountCites(m, id, { focus: true, returnEl: btn })
  } else {
    citeReturnEl = btn
    selectCite(id, { focus: true })
  }
}

/** 消息下「引用 N 条」里点某个条号：切到那条；面板折叠时就地展开。 */
function onPillClick(m, id, ev) {
  citeReturnEl = ev?.currentTarget || document.activeElement
  // 已经在看**同一条回答**的引用时只切换当前项；否则必须重挂 items。
  // 旧实现只判断「面板有没有内容」，于是点上一条回答的胶囊时面板仍显示
  // 当前这条回答的引用列表——条数对不上、目标 id 不在列表里、也不高亮。
  if (citePanel.value && citePanel.value.messageIndex === m.__index) {
    selectCite(id, { focus: true })
  } else {
    mountCites(m, id, { focus: true, returnEl: citeReturnEl })
  }
}

function cssEscape(s) {
  // id 里有《》#，直接进属性选择器会破坏语法；这里只需转义反斜杠与引号，
  // 配合模板里的双引号属性即可安全。
  return String(s).replace(/\\/g, '\\\\').replace(/"/g, '\\"')
}

/** 按需取条文全文；已取到或正在取的不重复请求。 */
async function loadCite(id) {
  if (!id) return
  const cur = citeBody[id]
  if (cur && (cur.loading || cur.data)) return
  citeBody[id] = { loading: true }
  try {
    const data = await api.article(id)
    if (!data?.text?.trim() || (data.id && data.id !== id)) throw new Error('条文内容缺失或条号不符')
    citeBody[id] = { data }
  } catch (e) {
    // 条文取不到时面板仍然可用：题录（法名 + 条号 + 摘要）已经能支撑核对，
    // 只是没拿到全文，因此把原因写在面板里，而不是静默留白。
    citeBody[id] = { error: e?.message || '条文加载失败' }
  }
}

/** 折叠：不销毁面板，只把它藏起来，正文恢复原宽。 */
function collapseCites() {
  citeCollapsed.value = true
  nextTick(() => {
    // 焦点不能留在被隐藏的面板里（否则会掉到 body，键盘用户失去位置）
    if (citeReturnEl && citeReturnEl.isConnected) citeReturnEl.focus()
    else citeExpandEl.value?.focus()
  })
}

/** 从标题栏的「展开引用」按钮恢复面板。 */
async function expandCites() {
  citeReturnEl = citeExpandEl.value
  citeCollapsed.value = false
  await nextTick()
  loadCite(citeActive.value)
  const trigger = citePanelEl.value?.querySelector('.cp-item.on .cp-trigger')
  if (trigger) trigger.focus()
}

function closeCites(restoreFocus = true) {
  let target = citeReturnEl
  if (restoreFocus) {
    // 展开把手及「展开引用」按钮会被卸载。清除选中态前保存该回答的定位入口。
    const bar = listEl.value?.querySelector?.(`[data-cite-message="${citePanel.value?.messageIndex}"]`)
    if (!target?.isConnected) {
      target = bar?.querySelector('.cite-pill.on') || bar?.querySelector('.cite-more') || bar?.querySelector('.cite-pill')
    }
  }
  citePanel.value = null
  citeQuery.value = ''
  citeActive.value = ''
  citeCollapsed.value = false
  syncAnswerRefs()
  citeReturnEl = null
  if (restoreFocus) {
    nextTick(() => {
      if (histOpen.value || citeOpen.value) return
      const el = target?.isConnected ? target : taEl.value
      el?.focus()
    })
  }
}

/** 面板内 ↑/↓ 切换条目；Home/End 到首末条。 */
function onPanelKey(e) {
  if (!citeOpen.value || e.target.tagName === 'INPUT') return
  const ids = citeItems.value.map(i => i.id)
  const idx = ids.indexOf(citeActive.value)
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault()
    if (!ids.length) return
    const next = e.key === 'ArrowDown'
      ? Math.min(ids.length - 1, idx + 1)
      : Math.max(0, idx - 1)
    selectCite(ids[next], { focus: true })
  } else if (e.key === 'Home') {
    e.preventDefault()
    selectCite(ids[0], { focus: true })
  } else if (e.key === 'End') {
    e.preventDefault()
    selectCite(ids[ids.length - 1], { focus: true })
  }
}

/* ── 回答反馈 ── */
const FB_REASONS = [
  { v: 'wrong_article', t: '引用不准' },
  { v: 'wrong_conclusion', t: '结论有误' },
  { v: 'missing_info', t: '信息不全' },
  { v: 'too_long', t: '太啰嗦' },
  { v: 'other', t: '其他' }
]

async function rate(m, rating, option) {
  const sid = sessionId.value
  // 切换会话后，同一位置可能已经是另一条回答。
  if (!sid || !m.message_id || messages.value[m.__index] !== m || m.fbPending) return
  m.fbPending = true
  m.fbError = false
  try {
    await api.feedback({ session_id: sid, message_id: m.message_id, rating, reason: option?.v || '' })
    m.feedback = rating
    m.fbReason = option
    m.reviewStatus = 'open'
    m.reviewNote = ''
    m.fbChoosing = false
  } catch {
    m.fbError = true
  } finally {
    m.fbPending = false
  }
}

function leaveSession() {
  sessionVersion++
  stream?.close()
  stream = null
  stopClock()
  sending.value = false
  closeCites(false)
}

function newChat() {
  keepDraft()
  leaveSession()
  sessionId.value = ''
  localStorage.removeItem('civilqa_session')
  messages.value = []
  putDraft(sessionDrafts.get(''))
  followLatest.value = true
  focusComposer()
}

/* ── 历史会话抽屉 ── */
const histOpen = ref(false)
const sessions = ref([])
const histLoading = ref(false)
const histError = ref('')
const histQuery = ref('')
const filteredSessions = computed(() => {
  const query = histQuery.value.trim().toLocaleLowerCase()
  return query ? sessions.value.filter(s => (s.title || '未命名会话').toLocaleLowerCase().includes(query)) : sessions.value
})
let listRequest = 0
let historyRequest = 0
const histArmed = ref('')
const histCloseEl = ref(null)
const histToggleEl = ref(null)
let historyInvoker = null
let armTimer = null

function renderMessages(list) {
  messages.value = (list || []).map((m, i) => ({
    // 与 send() 一致：引用面板靠它判断「当前显示的是哪条回答的引用」。
    __index: i,
    role: m.role,
    content: m.content,
    message_id: m.message_id || null,
    feedback: m.feedback?.rating,
    fbReason: FB_REASONS.find(r => r.v === m.feedback?.reason),
    reviewStatus: m.feedback?.review_status,
    reviewNote: m.feedback?.review_note,
    evidence: m.meta?.evidence_stats,
    fields: m.role === 'user' ? caseFromText(m.content || '') : null,
    correcting: m.role === 'user' && m.content?.startsWith('案情更正（'),
    citations: m.citations || [],
    status: m.role === 'assistant' ? (m.meta?.status || 'passed') : '',
    events: [], showProcess: false, streaming: false,
    trace_id: m.meta?.trace_id || '',
    rounds: m.meta?.rounds || 0, tokens: m.meta?.tokens || 0, elapsed: 0,
    // 历史回放没有 `stripped`（会话库只存 citations 与 meta）：
    // 空数组表示「未知」，面板据此不显示剥离量，而不是显示 0。
    stripped: Array.isArray(m.meta?.stripped) ? m.meta.stripped : null
  }))
  syncCitesToLatest()
}

/**
 * 回放只跟随末条消息。末条拒答或中断时不能把之前的引用挂在旁边。
 */
function syncCitesToLatest() {
  const last = messages.value.at(-1)
  if (last?.role !== 'assistant' || !last.citations?.length) { closeCites(false); return }
  mountCites(last, last.citations[0].id || last.citations[0].article_id)
}

async function loadSessions() {
  const request = ++listRequest
  histError.value = ''
  histLoading.value = true
  try {
    const result = await api.chatSessions()
    if (request === listRequest) sessions.value = result.sessions || []
  } catch (e) {
    if (request !== listRequest) return
    sessions.value = []
    histError.value = '无法读取历史会话，请稍后重试。'
  } finally {
    if (request === listRequest) histLoading.value = false
  }
}

async function openHistory(event) {
  historyInvoker = event?.currentTarget || null
  histQuery.value = ''
  histOpen.value = true
  histLoading.value = true
  histError.value = ''
  await nextTick()
  if (!histOpen.value) return
  histCloseEl.value?.focus()
  await loadSessions()
}

function closeHistory(restoreFocus = false) {
  historyRequest++
  listRequest++
  histOpen.value = false
  histArmed.value = ''
  if (armTimer) { clearTimeout(armTimer); armTimer = null }
  const trigger = historyInvoker
  historyInvoker = null
  if (restoreFocus) nextTick(() => {
    if (trigger?.isConnected && trigger.getClientRects().length) trigger.focus()
    else if (histToggleEl.value && histToggleEl.value.getClientRects?.().length !== 0) histToggleEl.value.focus()
  })
}

async function openSession(sid) {
  const tail = messages.value.at(-1)
  if (sid === sessionId.value && tail?.streaming) {
    closeHistory(true)
    return
  }
  const request = ++historyRequest
  const version = sessionVersion
  try {
    const s = await api.chatSession(sid)
    if (version !== sessionVersion || request !== historyRequest) return
    keepDraft()
    leaveSession()
    renderMessages(s.messages)
    putDraft(sessionDrafts.get(sid))
    sessionId.value = sid
    localStorage.setItem('civilqa_session', sid)
    closeHistory(true)
    scrollBottom(true)
    await restorePending(sid, sessionVersion)
  } catch (e) {
    if (version === sessionVersion && request === historyRequest) histError.value = '无法打开该会话，请重试。'
  }
}

/** 删除两段确认：第一次点亮，再点才真删，3 秒复位。 */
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
    pendingJob(s.id, null)
    sessionDrafts.delete(s.id)
    if (s.id === sessionId.value) {
      leaveSession()
      sessionId.value = ''
      localStorage.removeItem('civilqa_session')
      messages.value = []
      putDraft(sessionDrafts.get(''))
    }
    await loadSessions()
  } catch (e) { histError.value = '未能删除该会话，请重试。' }
}

function onEsc(e) {
  if (e.key !== 'Escape') return
  if (histOpen.value) closeHistory(true)
  else if (e.target.tagName === 'INPUT' && citeQuery.value) citeQuery.value = ''
  else if (citeOpen.value) closeCites(true)
}

onMounted(async () => {
  const initial = sessionVersion
  compactMedia?.addEventListener?.('change', onCompactChange)
  window.addEventListener('keydown', onEsc)
  try {
    const h = await api.health()
    provider.value = h.provider
    // 条数取自 /health（公开接口）。不能用 /stats：它要 admin 权限，
    // 401 会被 api.js 判为「未登录」而把匿名提问者甩到登录页。
    if (Number.isSafeInteger(h.articles) && h.articles >= 0) articles.value = h.articles
  } catch (e) { /* 健康检查失败不影响提问 */ }
  if (initial !== sessionVersion) return
  if (sessionId.value) {
    try {
      const s = await api.chatSession(sessionId.value)
      if (initial !== sessionVersion) return
      renderMessages(s.messages)
      scrollBottom(true)
      await restorePending(sessionId.value, initial)
    } catch (e) {
      if (initial !== sessionVersion) return
      localStorage.removeItem('civilqa_session')
      sessionId.value = ''
    }
  }
  const preset = String(route.query.q || '').trim()
  if (preset && !messages.value.length && !sending.value && !input.value && !casePreview.value) chooseExample(preset)
  nextTick(autoGrow)
})

onUnmounted(() => {
  sessionVersion++
  stream?.close()
  clearTimeout(armTimer)
  clearTimeout(copiedTimer)
  stopClock()
  compactMedia?.removeEventListener?.('change', onCompactChange)
  window.removeEventListener('keydown', onEsc)
})
</script>

<template>
  <div class="chat-shell" :class="{ welcome: isEmpty, 'has-cites': citeOpen }">
    <header class="chat-head" :inert="histOpen || citeModal">
      <div class="ch-brand">
        <CivilMark class="brand-book" />
        <span class="ch-name">民法典智能问答</span>
        <span v-if="provider === 'fake'" class="chat-banner" role="status" title="演示模式使用本地法条生成示例答复">离线演示</span>
      </div>
      <div class="ch-actions">
        <button class="btn sm ghost theme-toggle" aria-label="切换明暗外观" title="切换明暗外观" @click="cycleTheme">
          <svg class="line-icon" aria-hidden="true" viewBox="0 0 24 24"><circle cx="12" cy="12" r="8.5"/><path d="M12 3.5a8.5 8.5 0 0 1 0 17z" fill="currentColor" stroke="none"/></svg>
        </button>
        <button ref="histToggleEl" class="btn sm ghost" aria-label="历史" title="历史" aria-haspopup="dialog" @click="openHistory">
          <svg class="line-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="M3 4v5h5 M3.5 9a9 9 0 1 1 1.4 9 M12 7v5l3 2"/></svg>
          <span>历史</span>
        </button>
        <button v-if="!isEmpty" class="btn sm ghost new-conversation" aria-label="新对话" title="新对话" @click="newChat">
          <svg class="line-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="M6 3h8 M3 6a3 3 0 0 1 3-3 M3 6v12a3 3 0 0 0 3 3h12a3 3 0 0 0 3-3v-6 M9 12l10-10 3 3-10 10-4 1z"/></svg>
          <span>新对话</span>
        </button>
        <router-link to="/admin/login" class="btn sm ghost" aria-label="控制台" title="控制台与我的账号">
          <svg class="line-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M14 14h6v6h-6z"/></svg>
          <span>控制台</span>
        </router-link>
      </div>
    </header>

    <div v-if="histOpen" class="drawer-mask hist-mask" @click="closeHistory(true)"></div>
    <aside v-if="histOpen" class="drawer left hist-drawer" role="dialog" aria-modal="true" aria-label="历史会话">
      <div class="dh">
        <div>
          <div class="hist-title">历史会话</div>
          <div class="hist-sub">可搜索最近 30 个会话的标题</div>
        </div>
        <button ref="histCloseEl" class="btn sm ghost" @click="closeHistory(true)">关闭</button>
      </div>

      <div class="hist-list">
        <div v-if="sessions.length" class="hist-search">
          <input v-model="histQuery" type="search" placeholder="搜索会话标题" aria-label="搜索会话标题" />
        </div>
        <div v-if="histError" role="alert" class="state-err">
          {{ histError }}
          <button v-if="!sessions.length" class="btn sm" @click="loadSessions">重试</button>
        </div>
        <div v-if="histLoading" class="empty sm">正在载入…</div>
        <div v-else-if="!histError && !sessions.length" class="empty sm">
          还没有历史会话。开始一次咨询后，它会留在这里。
        </div>
        <div v-else-if="histQuery && !filteredSessions.length" class="empty sm" role="status">
          没有匹配的会话。<button class="btn sm ghost" @click="histQuery = ''">清除搜索</button>
        </div>
        <ul v-else class="hist-ul">
          <li v-for="s in filteredSessions" :key="s.id" class="hist-item" :class="{ current: s.id === sessionId }">
            <button class="hist-main" @click="openSession(s.id)">
              <span class="hist-name">{{ s.title || '未命名会话' }}</span>
              <span class="hist-meta">{{ s.n }} 条 · {{ fmtTime(s.updated_at) }}</span>
            </button>
            <button
              class="hist-del"
              :class="{ armed: histArmed === s.id }"
              :disabled="sending"
              :aria-label="histArmed === s.id ? `确认删除：${s.title || '未命名会话'}` : `删除会话：${s.title || '未命名会话'}`"
              @click="removeSession(s)"
            >{{ histArmed === s.id ? '确认' : '删除' }}</button>
          </li>
        </ul>
      </div>

      <div class="dh hist-foot">
        <button class="btn sm" @click="newChat(); closeHistory()">开新对话</button>
        <span class="xsmall dim">删除会话会清除消息与原反馈。已确认的脱敏回归题及运行日志分开管理。</span>
      </div>
    </aside>

    <!-- 折叠后正文恢复原宽，右侧浮出一个「展开引用」把手：
         它是折叠状态下唯一的恢复入口，所以必须可聚焦、有明确的无障碍名称。 -->
    <button
      v-if="citeHasContext && citeCollapsed"
      ref="citeExpandEl"
      class="cite-expand"
      :inert="histOpen"
      :aria-label="`展开引用面板，共 ${citeItems.length} 条`"
      @click="expandCites"
    >
      <svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true">
        <path d="M15 6l-6 6 6 6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
      </svg>
      <span>引用 {{ citeItems.length }}</span>
    </button>

    <main class="chat-main consult-workspace" :inert="histOpen || citeModal">
      <div v-if="!isEmpty" ref="listEl" class="chat-scroll msg-list" role="log" aria-relevant="additions" aria-label="问答记录" @scroll.passive="trackReading">
        <div v-for="(m, i) in messages" :key="i" class="msg" :class="m.role">
          <div v-if="m.role === 'user'" class="bubble user">{{ m.content }}</div>

          <template v-else>
            <!-- 进度行：默认只占一行，点击展开明细 -->
            <button
              v-if="showSteps(m)"
              class="progress"
              :class="{ live: m.streaming }"
              :aria-expanded="m.showProcess"
              @click="m.showProcess = !m.showProcess"
            >
              <span v-if="m.streaming" class="pulse" aria-hidden="true"></span>
              <span class="progress-text">{{ progressLine(m) }}</span>
              <span class="progress-toggle">{{ m.showProcess ? '收起明细' : '明细' }}</span>
            </button>

            <div v-if="m.showProcess" class="steps">
              <div
                v-for="(e, j) in m.events"
                :key="j"
                class="step"
                :class="[describe(e).tone, { live: m.streaming && j === m.events.length - 1 }]"
              >
                <span class="step-label">{{ describe(e).label }}</span>
                <span class="step-detail">{{ describe(e).detail }}</span>
                <!-- 内部字段（`refs:8 · dangling_stripped:6 · number_anchor_failed`）
                     只在这里露出，作为可复算的原始凭据；主行只讲人话。
                     视觉上压到最小，不参与第一阅读顺序。 -->
                <span v-if="describe(e).raw" class="step-raw">{{ describe(e).raw }}</span>
                <span class="step-ms">{{ stepCost(m, j) }}</span>
              </div>
            </div>

            <!-- 交互模式下「依据」里的引用徽记渲染成 [n] 可点按钮（.ref-btn），
                 点击后走 onAnswerRefClick 在右侧面板定位到该条。
                 其余页面仍用非交互的 renderAnswer，不凭空多出可聚焦元素。 -->
            <div
              v-if="m.content"
              :key="sessionId + ':' + i + ':' + m.status + ':' + (m.citations || []).map(c => c.id || c.article_id).join('|')"
              class="ans-body"
              :data-message-index="i"
              @click="onAnswerRefClick(m, $event)"
              v-html="renderAnswer(m.content, { interactive: true, citations: m.citations })"
            ></div>
            <div v-else-if="m.streaming" class="typing" aria-hidden="true"><span></span><span></span><span></span></div>
            <p v-if="m.jobNote" role="status" class="small muted">{{ m.jobNote }}</p>
            <div v-if="m.connectionNote" class="answer-recovery">
              <p role="status">{{ m.connectionNote }}</p>
              <button v-if="m.canReconnect && i === messages.length - 1" type="button" class="btn sm"
                      :disabled="sending" @click="resumeAnswer(m)">重新连接原任务</button>
              <button
                v-if="messages[i - 1]?.role === 'user'"
                class="btn sm retry-question"
                :disabled="!canRecover(i)"
                :title="canRecover(i) ? '恢复后可编辑并重新发送' : '请先处理已有草稿或等待当前回答'"
                @click="restoreQuestion(i)"
              >恢复原问题</button>
            </div>

            <!-- 题录编号与正文共用同一顺序。不同法典可能有相同条号，入口保留法名。 -->
            <div v-if="m.citations?.length" class="cite-bar" :data-cite-message="i">
              <div class="cite-bar-head">
                <span class="cite-bar-label">
                  <svg class="line-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 18V5a2 2 0 0 1 2-2h13v14H6a2 2 0 0 0 0 4h13M9 7h6M9 11h4M17 17v4"/></svg>
                  {{ m.status === 'passed' ? '本回答引用' : '相关条文' }} {{ m.citations.length }} 条
                </span>
                <button
                  type="button" class="btn sm ghost cite-open verify-action"
                  @click="onPillClick(m, citePanel?.messageIndex === i ? citeActive : (m.citations[0].id || m.citations[0].article_id), $event)"
                >
                  {{ m.status === 'passed' ? '核对依据' : '查看相关条文' }}
                  <svg class="line-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14m-6-6 6 6-6 6"/></svg>
                </button>
              </div>
              <div class="cite-bar-list">
                <button
                  v-for="(c, ci) in m.citations.slice(0, 3)"
                  :key="c.id || c.article_id"
                  class="cite-pill"
                  :class="{ on: citePanel?.messageIndex === i && citeActive === (c.id || c.article_id) }"
                  :aria-pressed="citePanel?.messageIndex === i && citeActive === (c.id || c.article_id)"
                  :aria-label="`查看引用 ${ci + 1}：${citeParts(c.id || c.article_id).law}${citeParts(c.id || c.article_id).no}`"
                  @click="onPillClick(m, c.id || c.article_id, $event)"
                >
                  <span class="cite-index">{{ ci + 1 }}</span>
                  <span class="cite-name">{{ (c.id || c.article_id || '').replace('#', '') }}</span>
                </button>
                <button
                  v-if="m.citations.length > 3"
                  class="cite-more"
                  :aria-label="`展开其余 ${m.citations.length - 3} 条引用`"
                  @click="onPillClick(m, m.citations[3].id || m.citations[3].article_id, $event)"
                >还有 {{ m.citations.length - 3 }} 条 →</button>
              </div>
            </div>
            <!-- 空状态必须有话。旧实现 `v-if="m.citations?.length"` 在零引用时
                 整块消失：拒答（give_up）与门控降级（degraded）的用户看到的是
                 一片空白，既不知道「本来就没有依据」还是「系统忘了显示」。
                 这里按 status 说明**为什么没有**，并给出下一步。 -->
            <p v-else-if="!m.streaming && m.content" class="cite-empty">
              <span class="cite-empty-label">这次回答没有附法条</span>
              <template v-if="m.status === 'give_up'">（本次未能提供通过核验的答复，可补充事实后重试）</template>
              <template v-else-if="m.status === 'degraded'">（本次作答未完成，可稍后重试）</template>
              <template v-else-if="m.status === 'blocked'">（未能受理本次提问）</template>
              <template v-else-if="m.status === 'error'">（请求失败，可稍后重试）</template>
              <template v-else>（这次回答没有标注条号。可以追问「请给出法条依据」再问一次）</template>
            </p>

            <details v-if="!m.streaming && m.content && questionsAt(i).length > 1 && m.status !== 'blocked'" class="issue-list">
              <summary>按原问题逐项追问 · {{ questionsAt(i).length }} 项</summary>
              <p>选择一项加入草稿，确认后再发送。</p>
              <button type="button" v-for="(part, pos) in questionsAt(i)" :key="pos" @click="askAbout(part)">
                <span>{{ pos + 1 }}. {{ part }}</span><span aria-hidden="true">↗</span>
              </button>
            </details>
            <div class="ans-foot">
              <span v-if="!m.streaming" class="tag" :class="statusMeta(m.status).cls">{{ m.status === 'give_up' ? '暂未作答' : m.status === 'interrupted' ? '已停止等待' : statusMeta(m.status).text }}</span>
              <button v-if="m.content && !m.streaming" type="button" class="btn sm ghost answer-copy"
                      :title="m.citations?.length ? '连同法条编号和题录一起复制' : '复制这条回答'"
                      @click="copyAnswer(m)" aria-live="polite">
                <svg class="line-icon" viewBox="0 0 24 24" aria-hidden="true">
                  <path v-if="copiedId === m && !copyError" d="m5 12 4 4L19 6"/>
                  <g v-else><rect x="8" y="8" width="12" height="13" rx="2"/><path d="M15 5V4a1 1 0 0 0-1-1H5a2 2 0 0 0-2 2v10a1 1 0 0 0 1 1h1"/></g>
                </svg>
                {{ copiedId === m ? (copyError ? '请手动选取回答' : '已复制') : '复制回答' }}
              </button>
              <button v-if="m.content && !m.streaming" type="button" class="btn sm ghost followup-action" @click="followUp(i)">继续追问</button>
              <button v-if="m.content && !m.streaming && messages[i-1]?.role === 'user'" type="button"
                      class="btn sm ghost" :disabled="Boolean(casePreview)" @click="editFacts(i)"
                      :title="casePreview ? '请先处理已在编辑的案情' : '在新一轮中更正事实'">更正案情</button>
              <button v-if="m.content && !m.streaming && i === messages.length - 1"
                      type="button" class="btn sm ghost" @click="exportSession">导出记录</button>
              <details v-if="m.trace_id || m.rounds" class="tech-details">
                <summary>技术信息</summary>
                <span v-if="m.evidence" class="ans-stat">检索 {{ m.evidence.retrieved ?? '—' }} 条 · 回填 {{ m.evidence.kept ?? '—' }} 条 · 正式引用 {{ m.evidence.cited ?? '—' }} 条 · 打回 {{ m.evidence.verify_retries ?? '—' }} 次</span>
                <router-link v-if="m.trace_id" :to="`/obs/traces/${m.trace_id}`" class="ans-link">查看完整作答记录</router-link>
                <span v-if="m.rounds" class="ans-stat">{{ m.rounds }} 轮查找 · 消耗 {{ m.tokens }} 个单位 · 用时 {{ m.elapsed }} 秒</span>
              </details>
              <div class="spacer"></div>

              <template v-if="m.message_id && !m.streaming">
                <span v-if="m.fbError" class="fb-label" role="alert">反馈失败，请重新选择</span>
                <span v-if="m.fbPending" class="fb-label" role="status">提交中…</span>
                <div v-else-if="m.fbChoosing" class="fb-options" role="group" aria-label="选择反馈原因">
                  <span class="fb-label">哪里没帮助？</span>
                  <button v-for="opt in FB_REASONS" :key="opt.v" class="chip" :disabled="m.fbReason?.v === opt.v" @click="rate(m, -1, opt)">{{ opt.t }}</button>
                  <button v-if="m.feedback === undefined" class="chip" @click="rate(m, -1)">跳过</button>
                  <button class="chip" @click="m.fbChoosing = false; m.fbError = false">取消</button>
                </div>
                <template v-else-if="m.feedback === undefined">
                  <button class="fb" aria-label="有帮助" title="有帮助" @click="rate(m, 1)">
                    <svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true"><path d="M7 22V10l5-8 1 1v6h6a2 2 0 0 1 2 2l-2 9a2 2 0 0 1-2 1.6H7zM4 10h2v12H4z" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/></svg>
                    有帮助
                  </button>
                  <button class="fb" aria-label="没帮助" title="没帮助" @click="m.fbChoosing = true; m.fbError = false">
                    <svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true"><path d="M17 2v12l-5 8-1-1v-6H5a2 2 0 0 1-2-2l2-9A2 2 0 0 1 7 2.4h10zM20 2h-2v12h2z" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/></svg>
                    没帮助
                  </button>
                </template>
                <template v-else>
                  <span class="fb-label" role="status">已反馈<span v-if="m.fbReason"> · {{ m.fbReason.t }}</span>
                    <span v-if="m.reviewStatus"> · {{ { open: '待审阅', accepted: '已采纳', rejected: '未采纳' }[m.reviewStatus] }}</span>
                  </span>
                  <button v-if="m.feedback === -1" class="chip" @click="m.fbChoosing = true">{{ m.fbReason ? '修改原因' : '补充原因' }}</button>
                  <button class="chip" @click="m.feedback === 1 ? m.fbChoosing = true : rate(m, 1)">{{ m.feedback === 1 ? '改为没帮助' : '改为有帮助' }}</button>
                </template>
              </template>
            </div>
            <div v-if="m.reviewNote && m.feedback !== undefined" class="review-note">
              <strong>审阅回复</strong>
              <p>{{ m.reviewNote }}</p>
            </div>
          </template>
        </div>
      </div>

      <button v-if="!isEmpty && !followLatest" class="btn sm jump-latest" @click="scrollBottom(true)">↓ 返回最新消息</button>
      <div class="consult-layout" :class="{ 'building-case': composeMode === 'case' }">
      <section class="consult-editor" :aria-label="isEmpty ? '咨询编辑器' : '追问编辑器'">
        <div v-if="isEmpty" class="workspace-intro">
          <svg class="consult-symbol" viewBox="0 0 248 106" focusable="false" aria-hidden="true" fill="none">
            <ellipse cx="124" cy="95" rx="92" ry="5" fill="currentColor" opacity=".09"/>
            <circle cx="162" cy="39" r="33" fill="#FFD763"/>
            <path d="M57 81C31 81 34 53 54 52C61 25 96 22 108 44C119 45 129 56 124 70L96 81Z" fill="#DBE9FF"/>
            <path d="M182 76C181 58 194 42 220 41c0 17-9 34-38 35Z" fill="#60D4AE"/>
            <path d="M62 83C50 59 24 66 16 76Q36 91 62 83Z" fill="#4CC2A7"/>
            <path d="M65 45C47 29 34 42 19 49M203 81c9 0 16-3 26-10" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-dasharray="1 6"/>
            <path d="M36 21v12m-6-6h12M221 13v10m-5-5h10" stroke="#5A91F9" stroke-width="3" stroke-linecap="round"/>
            <circle cx="192" cy="6" r="3.2" fill="#FF7653"/>
            <path d="M65 83q26-16 59-1 30-16 59 1v9q-32-3-59 8-28-10-59-8Z" fill="#1250BD"/>
            <path d="M74 73q24-10 50 8v14q-24-12-53-9Z" fill="#83B7FF"/>
            <path d="M174 73q-24-10-50 8v14q24-12 53-9Z" fill="#4685F5"/>
            <path d="M77 80q22-4 44 9m50-9q-22-4-44 9" stroke="#E5F1FF" stroke-width="2.5" stroke-linecap="round"/>
            <path d="M124 13v64M79 31l90-8" stroke="#1C4DA9" stroke-width="5" stroke-linecap="round"/>
            <path d="M108 79c7-2 11-7 12-14h8c1 7 5 12 12 14Z" fill="#1C4DA9"/>
            <circle cx="124" cy="27" r="8" fill="#276DED"/>
            <circle cx="124" cy="27" r="3" fill="#fff"/>
            <path d="M59 61l20-30 20 30m50-8 20-30 20 30" stroke="#23468E" stroke-width="2.4" stroke-linejoin="round"/>
            <path d="M55 59h48c-2 10-12 16-24 16S57 69 55 59Z" fill="#377DFC"/>
            <path d="M145 51h48c-2 10-12 16-24 16s-22-6-24-16Z" fill="#155AD3"/>
            <path d="M55 59h48m42-8h48" stroke="#23468E" stroke-width="2.4" stroke-linecap="round"/>
          </svg>
          <h1>{{ composeMode === 'case' ? (correcting ? '更正案情' : '一起理清事情经过') : '有什么法律问题想问？' }}</h1>
          <p v-if="composeMode === 'direct'" class="catalog-note">{{ articles === null ? '法条数量暂未确认' : '已加载 ' + articles + ' 条法条' }} · 点击回答中的引用查看原文</p>
        </div>
      <div class="composer input-shell" :class="{ 'is-case': composeMode === 'case' }">
        <textarea
          v-if="composeMode === 'direct'"
          ref="taEl"
          v-model="input"
          rows="1"
          :placeholder="sending ? '可先写下追问，收到答复后发送…' : isEmpty ? '描述一下发生了什么，以及你想解决的问题' : '继续追问，或补充事情经过'"
          aria-label="描述你遇到的民事法律问题"
          aria-describedby="input-hint"
          @keydown="onKeydown"
        ></textarea>
        <div v-else class="case-builder">
          <p id="case-help" class="case-help">
            <template v-if="correcting">本次更正会作为新的追问发送，原记录保留。
              <button type="button" class="chip" @click="correcting = false">改为普通提问</button>
            </template>
            <template v-else>事情经过和想解决的问题，可任选一项开始填写。</template>
          </p>
          <label for="case-facts">事情经过</label>
          <textarea id="case-facts" ref="factsEl" v-model="caseFields.facts" rows="2" placeholder="按时间顺序写下发生了什么" aria-describedby="case-help"></textarea>
          <label for="case-goal">想解决的问题</label>
          <textarea id="case-goal" ref="goalEl" v-model="caseFields.goal" rows="2" placeholder="例如，押金能否退还，需要哪些依据？" aria-describedby="case-help"></textarea>
          <label for="case-materials">现有材料 <small>选填</small></label>
          <textarea id="case-materials" v-model="caseFields.materials" rows="2" placeholder="简述合同、收据或沟通记录的要点"></textarea>
          <details class="case-preview">
            <summary>预览将发送的内容</summary>
            <pre v-if="caseSubmission">{{ caseSubmission }}</pre>
            <p v-else>填写后可在这里查看。</p>
          </details>
        </div>
        <div class="compose-footer">
          <div class="compose-mode" role="group" aria-label="提问方式">
            <button type="button" :aria-pressed="composeMode === 'direct'" @click="changeMode('direct')">
              <svg class="line-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="M7 17H4V6a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-6l-5 4v-4ZM8 9h8m-8 4h5"/></svg>
              直接提问
            </button>
            <button type="button" :aria-pressed="composeMode === 'case'" @click="changeMode('case')">
              <svg class="line-icon" aria-hidden="true" viewBox="0 0 24 24"><rect x="4" y="3" width="16" height="18" rx="3"/><path d="M8 8h8m-8 4h8m-8 4h4"/></svg>
              整理案情
            </button>
          </div>
          <span id="input-hint" class="input-hint">
            <span v-if="composeMode === 'direct'" class="key-hint">Shift + Enter 换行</span>
          </span>
        <button v-if="sending" class="send send-stop" :disabled="messages.at(-1)?.stopping"
                aria-label="停止等待" title="请求取消本次作答" @click="stopWaiting">
          <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor"/></svg>
        </button>
        <button v-else class="send" :disabled="!canSend" aria-label="发送" title="发送" @click="send()">
          <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path d="M12 20V5M12 5l-6 6M12 5l6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>
        </button>
        </div>
      </div>
      </section>
      <div v-if="isEmpty && composeMode === 'direct'" class="example-prompts" role="group" aria-label="选择一个问题填入草稿">
        <button v-for="ex in examples.slice(0, 3)" type="button" class="example-prompt" :key="ex.t" @click="chooseExample(ex.t)">
          <svg class="line-icon" aria-hidden="true" viewBox="0 0 24 24"><path :d="ex.icon"/></svg>
          <span class="example-title">{{ ex.t }}</span>
        </button>
      </div>
      </div>
      <div class="comp-note">
        <span v-if="!isEmpty || composeMode === 'case'" class="catalog-status">{{ articles === null ? '法条数量暂未确认' : '已加载 ' + articles + ' 条法条' }} · </span>
        {{ provider === 'fake' ? '离线回答摘自本地法条，请隐去个人信息。' : '请隐去个人信息，回答仅供参考。' }}
      </div>
    </main>
  </div>

  <!-- ══ 引用面板 ══
       默认展开：回答生成即出现在右侧，正文收窄让位（≥1200px）；
       窄屏：底部弹层，正文仍在上方可见。
       用 v-show 而非 v-if：折叠时要保住滚动位置与已加载的条文全文。 -->
  <div
    v-if="citeOpen"
    class="cite-scrim"
    @click="collapseCites"
  ></div>

  <aside
    v-show="citeHasContext"
    ref="citePanelEl"
    :inert="histOpen"
    class="cite-panel"
    :class="{ collapsed: citeCollapsed }"
    :role="citeModal ? 'dialog' : 'complementary'"
    :aria-modal="citeModal ? 'true' : undefined"
    aria-labelledby="cite-panel-title"
    tabindex="-1"
    @keydown="onPanelKey"
  >
    <header class="cp-head">
      <div class="cp-head-text">
        <h2 id="cite-panel-title" class="cp-title">
          <svg class="line-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 18V5a2 2 0 0 1 2-2h13v14H6a2 2 0 0 0 0 4h13M9 7h6M9 11h4M17 17v4"/></svg>
          {{ relatedOnly ? '相关条文' : '本次引用的法条' }}
        </h2>
        <p class="cp-sub">
          共 {{ citeItems.length }} 条 · {{ relatedOnly ? '仅供查阅，未确认能支持结论' : '来自本地法条库' }}
          <template v-if="citeStripped">· 另有 {{ citeStripped }} 处查不到出处的引用，已从回答中删除</template>
        </p>
        <!-- 回放、正常作答和降级检索共用面板，不对个案适用性作统一保证。 -->
        <details class="cp-scope">
          <summary>如何核对引用</summary>
          <p>点击回答中的编号，对照法条的适用条件、金额和期限。输入关键词可在当前条文中逐字查找。</p>
          <p>库内文本可能未同步最新修订。文字相同也不能证明结论适用于个案，请核对官方文本并咨询执业律师。</p>
        </details>
      </div>
      <div class="cp-head-actions">
        <button
          class="cp-icon-btn"
          aria-label="折叠引用面板"
          title="折叠（正文恢复原宽）"
          @click="collapseCites"
        >
          <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
            <path d="M9 6l6 6-6 6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
          </svg>
        </button>
        <button class="cp-icon-btn" aria-label="关闭引用（不保留引用上下文）" title="关闭" @click="closeCites(true)">
          <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
            <path d="M6 6l12 12M18 6L6 18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>
          </svg>
        </button>
      </div>
    </header>

    <div v-if="answerLinks.length || (!compact && citeItems.length > 1)" class="cp-tools">
      <button v-if="answerLinks.length" class="cp-back" type="button" @click="locateAnswer">
        <svg class="line-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M10 6 4 12l6 6M4 12h11a5 5 0 0 1 5 5v1"/></svg>
        回到引用处
      </button>
      <span v-if="citeItems.length > 1" class="cp-hint xsmall dim">↑ / ↓ 切换法条</span>
    </div>

    <div class="cp-body">
      <ol class="cp-list">
        <li
          v-for="(c, i) in citeItems"
          :key="c.id"
          class="cp-item"
          :class="{ on: c.id === citeActive }"
          :data-cite-id="c.id"
          :aria-current="c.id === citeActive ? 'true' : undefined"
        >
          <h3 class="cp-item-head">
            <button
              class="cp-trigger"
              :aria-expanded="c.id === citeActive"
              :aria-controls="`cite-body-${i}`"
              @click="selectCite(c.id)"
            >
              <span class="cp-no">{{ i + 1 }}</span>
              <span class="cp-name">
                <span class="cp-law-name">{{ c.law }}</span>
                <span class="cp-article">{{ c.no }}</span>
              </span>
              <span class="cp-chev" aria-hidden="true">
                <svg viewBox="0 0 24 24" width="14" height="14"><path d="M6 9l6 6 6-6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>
              </span>
            </button>
          </h3>

          <div v-show="c.id === citeActive" :id="`cite-body-${i}`" class="cp-item-body">
            <div v-if="c.loading" class="cp-loading">
              <span class="skeleton cp-sk"></span>
              <span class="skeleton cp-sk"></span>
              <span class="skeleton cp-sk short"></span>
            </div>
            <div v-else-if="c.error" class="cp-err" role="status">
              <p>暂时无法核对原文，请重试或复制条号自行查阅。</p>
              <p v-if="c.snippet" class="cp-snippet">摘要 · {{ c.snippet }}</p>
              <button class="btn sm" @click="loadCite(c.id)">重新加载原文</button>
            </div>
            <template v-else>
              <template v-if="c.full && c.id === citeActive">
                <div class="cp-find" role="search" aria-label="查找法条原文">
                  <svg class="line-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/></svg>
                  <input v-model="citeQuery" type="search" aria-label="在当前法条原文中查找" placeholder="在本条中查找" maxlength="100"
                         @keydown.enter="!$event.isComposing && locateMatch($event.shiftKey ? -1 : 1)" />
                  <span v-if="keyword" role="status">
                    {{ matches.length > 1 ? (matchNumber ? matchNumber + ' / ' : '') + (matches.length - 1) + ' 处' : '无匹配' }}
                  </span>
                  <template v-if="matches.length > 1">
                    <button type="button" class="cp-icon-btn" aria-label="上一处匹配" title="上一处匹配 (Shift + Enter)" @click="locateMatch(-1)">
                      <svg class="line-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 15 6-6 6 6"/></svg>
                    </button>
                    <button type="button" class="cp-icon-btn" aria-label="下一处匹配" title="下一处匹配 (Enter)" @click="locateMatch(1)">
                      <svg class="line-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
                    </button>
                  </template>
                </div>
                <p class="law-text cp-law"><template v-for="(part, j) in matches" :key="j"><mark v-if="j" :class="{ current: j === matchNumber }">{{ keyword }}</mark>{{ part }}</template></p>
              </template>
              <p v-else-if="!c.full && c.snippet" class="cp-snippet">摘要 · {{ c.snippet }}</p>
              <!-- 字段重命名（用户视角）：
                   「适用」的真实值是位置（合同编 / 第十四章 租赁合同）→ 叫「位置」
                   「效力」的真实值只是入库时写死的字符串 + 施行日期 → 拆成「施行」
                   且只在**非现行有效**时才显示状态行（全量语料 3154 行 status 同值，
                   正常态占一行等于把常量当核验结论展示 = 过度承诺）
                   「字数」与法律判断无关 → 降级到「技术字段」折叠区 -->
              <dl class="cp-meta">
                <div v-if="c.context"><dt>位置</dt><dd :title="c.context">{{ c.context }}</dd></div>
                <div v-if="citeBody[c.id]?.data?.effective_date">
                  <dt>施行</dt><dd>{{ citeBody[c.id].data.effective_date }}</dd>
                </div>
                <div v-if="citeBody[c.id]?.data?.status && citeBody[c.id].data.status !== '现行有效'">
                  <dt>状态</dt><dd class="warn-text">{{ citeBody[c.id].data.status }}</dd>
                </div>
              </dl>
              <details v-if="citeBody[c.id]?.data" class="cp-tech">
                <summary>技术字段</summary>
                <dl class="cp-meta">
                  <div v-if="citeBody[c.id]?.data?.status">
                    <dt>语料状态</dt><dd>{{ citeBody[c.id].data.status }}</dd>
                  </div>
                  <div v-if="citeBody[c.id]?.data?.char_len">
                    <dt>正文字数</dt><dd class="mono">{{ citeBody[c.id].data.char_len }}</dd>
                  </div>
                  <div><dt>条号 ID</dt><dd class="mono">{{ c.id }}</dd></div>
                </dl>
              </details>
            </template>
            <!-- 核对路径不能只有一个需要管理员权限的深链接：
                 匿名提问者点「在语料浏览中打开」会被弹到 /admin/login，
                 直接离开答案页（实测 /admin/corpus 需 admin.corpus 权限）。
                 所以这里给「复制条号」这个不依赖任何权限的兜底。 -->
            <div class="cp-actions">
              <button class="cp-link cp-copy" @click="copyCite(c)" aria-live="polite">
                {{ copiedId === c.id ? (copyError ? '复制失败，请手动选择' : '已复制') : '复制条号' }}
              </button>
              <button v-if="c.full" class="cp-link cp-copy" @click="copyCite(c, true)" aria-live="polite">
                {{ copiedId === c.id + ':text' ? (copyError ? '复制失败，请手动选择' : '已复制') : '复制原文' }}
              </button>
              <a
                class="cp-link" target="_blank" rel="noopener noreferrer"
                :href="`/admin/corpus?article=${encodeURIComponent(c.id)}`"
                :aria-label="`在语料浏览中打开 ${c.law}${c.no}`"
              >语料库（管理端）↗</a>
            </div>
          </div>
        </li>
      </ol>
    </div>
  </aside>
</template>

<style scoped>
.chat-shell {
  height: 100vh;
  height: 100dvh;
  display: flex;
  flex-direction: column;
  background: var(--bg);
}
.chat-shell.welcome { background: var(--panel); }
.line-icon {
  width: 18px;
  height: 18px;
  flex: none;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.7;
  stroke-linecap: round;
  stroke-linejoin: round;
}

/* ---------- 顶栏 ---------- */
.chat-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px clamp(20px, 2.4vw, 40px);
  margin: 0 auto;
  width: 100%;
  flex: none;
  gap: 12px;
}
.ch-brand, .ch-actions, .ch-actions .btn { display: flex; align-items: center; }
.ch-brand { min-width: 0; gap: 10px; }
.brand-book { width: 34px; height: 34px; flex: none; }
.ch-name { font-size: 19px; font-weight: 590; color: var(--text); white-space: nowrap; }
.chat-banner {
  display: inline-flex;
  font-size: 12px;
  line-height: 1.55;
  color: var(--muted);
  padding: 3px 9px;
  border-radius: 8px;
  background: var(--panel-2);
  white-space: nowrap;
}
.ch-actions { gap: 6px; }
.ch-actions .btn {
  min-height: 42px;
  min-width: 42px;
  font-size: 14px;
  border-radius: 24px;
  gap: 7px;
  color: var(--muted);
  justify-content: center;
  padding: 8px 14px;
  font-weight: 520;
}
.ch-actions .theme-toggle { padding: 8px; }
.ch-actions .line-icon { width: 20px; height: 20px; }
.ch-actions .btn:hover:not(:disabled) { background: var(--panel-2); color: var(--text); }
.ch-actions .btn[aria-label="控制台"] { background: var(--accent-soft); color: var(--accent); }
.ch-actions .btn[aria-label="控制台"]:hover { background: var(--accent-line); }
.chat-main {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding-inline: clamp(14px, 3vw, 28px);
}
.chat-main > * { flex: none; width: min(100%, var(--prose-max)); margin-inline: auto; }
.chat-main > .chat-scroll {
  flex: 1;
  width: min(100%, calc(var(--prose-max) + var(--sp-6)));
  overflow-y: auto;
  padding: var(--sp-5) var(--sp-4);
}
.welcome .consult-workspace { overflow-y: auto; }
.welcome .consult-layout { margin-block: auto; padding: 16px 0 clamp(46px, 11vh, 132px); }
.welcome .consult-layout.building-case { padding-block: 20px; }
.consult-editor { min-width: 0; }
.workspace-intro { text-align: center; margin: 0 auto 30px; }
.consult-symbol { display: block; width: clamp(168px, 25vh, 224px); color: var(--accent); margin: 0 auto 15px; }
.workspace-intro h1 { font-size: clamp(32px, 3vw, 43px); line-height: 1.32; letter-spacing: -.03em; font-weight: 560; }
.catalog-note { margin-top: 10px; color: var(--muted); font-size: 15px; line-height: 1.6; }
.building-case .consult-symbol { display: none; }
.building-case .workspace-intro { margin-bottom: 20px; }
.building-case .workspace-intro h1 { font-size: clamp(24px, 2.3vw, 32px); }
.example-prompts { display: flex; flex-wrap: wrap; justify-content: center; gap: 10px; margin-top: 26px; }
.example-prompt {
  display: flex;
  gap: 8px;
  align-items: center;
  border: 0;
  background: var(--panel-2);
  cursor: pointer;
  color: var(--text);
  border-radius: 28px;
  padding: 11px 16px;
  font: 460 14px/1.5 var(--font-sans);
  text-align: left;
  transition: background-color .16s ease;
}
.example-prompt .line-icon { color: var(--accent); }
.example-prompt:nth-child(2) .line-icon { color: var(--ok); }
.example-prompt:nth-child(3) .line-icon { color: var(--warn); }
.example-prompt:hover { background: var(--accent-soft); color: var(--accent); }
.chat-shell:not(.welcome) .consult-layout { min-height: 0; padding: 7px; }
.chat-shell:not(.welcome) .case-builder { max-height: 39dvh; overflow-y: auto; overscroll-behavior: contain; }
.chat-main > .jump-latest { width: auto; align-self: center; min-height: 34px; font-size: 13px; padding: 5px 14px; border-radius: 22px; }
.welcome .comp-note { width: 100%; padding: 14px 8px; margin-block: 0 max(6px, env(safe-area-inset-bottom)); }

/* ---------- 消息 ---------- */
.msg-list { display: flex; flex-direction: column; gap: var(--sp-5); }
.msg { display: flex; flex-direction: column; min-width: 0; flex: none; overflow-wrap: anywhere; }
.msg.user { align-items: flex-end; }

.bubble.user {
  background: var(--bg-deep);
  color: var(--text);
  padding: 12px 18px;
  border-radius: var(--radius-xl);
  border-bottom-right-radius: var(--radius-xs);
  max-width: 78%;
  font-size: var(--fs-base);
  line-height: 1.6;
  white-space: pre-wrap;
}

/* 助手回答：无边框正文，直接坐在画布上 */
.ans-body {
  font-size: var(--fs-md);
  line-height: var(--lh-loose);
  color: var(--text);
  white-space: normal;
  letter-spacing: 0;
  max-width: var(--prose-max);
}
.ans-body :deep(.md-h) { letter-spacing: 0; font-weight: 620; }
.ans-body :deep(h1.md-h) { font-size: var(--fs-lg); }
.ans-body :deep(h2.md-h) { font-size: 18px; }
.ans-body :deep(.md-quote) {
  border: 0;
  border-radius: var(--radius);
  padding: 12px 16px;
  background: var(--panel-2);
  color: var(--muted);
  font-size: var(--fs-base);
  line-height: 1.75;
}
.ans-body :deep(.ref) {
  color: var(--accent);
  font-weight: 500;
  white-space: nowrap;
}

/* 正文、题录和原文面板共用编号。按行高容纳点击区，不让并排引文挤开正文。 */
.ans-body :deep(.ref-btn) {
  font: 600 13px/1.4 var(--font-sans);
  font-variant-numeric: tabular-nums;
  vertical-align: 1px;
  min-width: 26px;
  min-height: 24px;
  max-width: 100%;
  color: var(--accent-on-soft);
  background: var(--accent-soft);
  border: 1px solid transparent;
  border-radius: var(--radius-full);
  padding: 1px 6px;
  margin: 0 2px;
  cursor: pointer;
  white-space: normal;
  overflow-wrap: anywhere;
  transition: background var(--dur-fast) ease-out, border-color var(--dur-fast) ease-out;
}
.ans-body :deep(.ref-btn:disabled) {
  background: var(--panel-2);
  cursor: text;
  color: var(--dim);
}
.ans-body :deep(button.ref-btn.named-ref) {
  font-family: inherit;
  font-size: inherit;
  line-height: inherit;
  white-space: normal;
  vertical-align: baseline;
  border: 0;
  padding: 0 2px;
  border-radius: 5px;
  text-decoration: underline;
  text-underline-offset: 4px;
  text-decoration-color: var(--accent-line);
  background: transparent;
  color: var(--accent);
}
.ans-body :deep(button.ref-btn.named-ref:is(:hover,.on)) { background: var(--accent-soft); color: var(--accent); }
.ans-body :deep(.ref-btn:hover:not(:disabled)) {
  border-color: var(--accent);
}
/* 已在右侧面板被选中的那一条：给实心底，形成「正文 ↔ 面板」的呼应 */
.ans-body :deep(.ref-btn.on) {
  background: var(--accent-fill);
  border-color: var(--accent-fill);
  color: var(--on-accent);
}
.ans-body :deep(.ref-btn:focus-visible) {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

/* 进度行：一行，低存在感 */
.progress {
  max-width: 100%;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  align-self: flex-start;
  background: transparent;
  border: 0;
  border-radius: var(--radius-sm);
  padding: 4px 10px;
  /* 自动滚动给回答首行预留 20px，保留足够间距以免截出上一行文字。 */
  margin-bottom: 20px;
  color: var(--dim);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: color var(--dur-fast) ease-out, background var(--dur-fast) ease-out;
}
.progress:hover { background: var(--panel-3); color: var(--muted); }
.progress.live { color: var(--accent); }
.progress-text { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.progress-toggle { color: var(--dim); }
.progress-toggle::after { content: ''; display: inline-block; width: 6px; height: 6px; margin: 0 2px 3px 7px; border: solid currentColor; border-width: 0 1.5px 1.5px 0; transform: rotate(45deg); }
.progress[aria-expanded=true] .progress-toggle::after { transform: rotate(225deg); margin-bottom: 0; }
.progress:hover .progress-toggle { color: var(--accent); }

.pulse {
  width: 6px; height: 6px;
  border-radius: 50%;
  background: var(--accent);
  flex: none;
  animation: pulse 1.3s ease-in-out infinite;
}
@keyframes pulse {
  0%, 100% { opacity: 0.3; transform: scale(0.75); }
  50% { opacity: 1; transform: scale(1); }
}

.steps {
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-deep);
  padding: var(--sp-2) 0;
  margin-bottom: var(--sp-3);
  max-height: 280px;
  overflow-y: auto;
  max-width: var(--prose-max);
}
.step {
  display: grid;
  grid-template-columns: 78px minmax(0, 1fr) 44px;
  gap: 10px;
  align-items: baseline;
  padding: 4px 12px;
  font-size: var(--fs-xs);
}
.step-label { color: var(--text); white-space: nowrap; }
.step-detail { color: var(--muted); word-break: break-word; }
.step-ms { text-align: right; font-family: var(--font-mono); color: var(--dim); font-variant-numeric: tabular-nums; }
/* 原始凭据行：占满中间列，字号与颜色都再低一级——
   它是给「想复算的人」看的，不该和主行争第一阅读顺序。 */
.step-raw {
  grid-column: 2 / 3;
  margin-top: 1px;
  font-family: var(--font-mono);
  font-size: var(--fs-xs);
  color: var(--dim);
  word-break: break-word;
}
.step.ok .step-label { color: var(--ok); }
.step.warn .step-label { color: var(--warn); }
.step.bad .step-label { color: var(--bad); }
.step.live { background: var(--accent-soft); }
.step.live .step-label { color: var(--accent); }

.typing { display: flex; gap: 4px; padding: 6px 0 10px; }
.typing span { width: 5px; height: 5px; border-radius: 50%; background: var(--accent); animation: blink 1.2s infinite; }
.typing span:nth-child(2) { animation-delay: 0.18s; }
.typing span:nth-child(3) { animation-delay: 0.36s; }
@keyframes blink { 0%, 60%, 100% { opacity: 0.2 } 30% { opacity: 1 } }

/* ---------- 回答题录 ---------- */
.cite-bar {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--sp-2);
  margin-top: var(--sp-4);
  padding-top: var(--sp-3);
  border-top: 1px solid var(--line-soft);
  max-width: var(--prose-max);
}
.cite-bar-head, .cite-bar-label { display: flex; align-items: center; gap: 6px; }
.cite-bar-head { flex-wrap: wrap; }
.cite-bar-label { font-size: var(--fs-sm); font-weight: 540; color: var(--muted); }
.cite-bar-label .line-icon { color: var(--accent); }
.cite-bar-list { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.cite-pill {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  max-width: 100%;
  text-align: left;
  font: 500 var(--fs-sm)/1.5 var(--font-sans);
  min-height: 34px;
  padding: 4px 12px 4px 6px;
  border: 1px solid var(--line);
  border-radius: var(--radius-full);
  background: var(--panel);
  color: var(--muted);
  cursor: pointer;
  transition: background var(--dur-fast) ease-out, border-color var(--dur-fast) ease-out;
}
.cite-name { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.cite-index, .cp-no {
  flex: none;
  display: inline-grid;
  place-items: center;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  font: 600 var(--fs-xs)/1 var(--font-sans);
  color: var(--muted);
  background: var(--panel-3);
  font-variant-numeric: tabular-nums;
}
.cite-pill:hover { background: var(--panel-2); border-color: var(--accent-line); }
/* 与面板里的 .cp-item.on 同源（citeActive）：正文下方的胶囊和右侧列表高亮永远一致，
   读者不会出现「点了第 722 条，面板却高亮第 758 条」的割裂。 */
.cite-pill.on {
  background: var(--accent-soft);
  border-color: transparent;
  color: var(--accent-on-soft);
}
.cite-pill.on:hover { border-color: var(--accent); }
.cite-pill.on .cite-index, .cp-item.on .cp-no {
  background: var(--accent-fill);
  color: var(--on-accent);
}
.cite-open.btn { margin-left: auto; color: var(--accent); }
.cite-open .line-icon, .answer-copy .line-icon { width: 16px; height: 16px; }

/* 「还有 N 条 →」现在是按钮（旧实现是不可点的 span）：点它应能跳到第 4 条，
   否则用户看得到条号却进不去。样式保持与旁边的静态文字同量级。 */
button.cite-more {
  font: 500 var(--fs-sm)/1.5 var(--font-sans);
  color: var(--accent);
  background: none;
  border: 0;
  padding: 4px 8px;
  min-height: 34px;
  cursor: pointer;
}
button.cite-more:hover { color: var(--accent); text-decoration: underline; }

/* 零引用的空状态：说明「为什么没有」而不是留白。
   与 .cite-bar 同一位置上边线，视觉上仍是「答案的落款区」。 */
.cite-empty {
  margin-top: var(--sp-4);
  padding-top: var(--sp-3);
  border-top: 1px solid var(--line-soft);
  max-width: var(--prose-max);
  font-size: var(--fs-xs);
  color: var(--dim);
  line-height: 1.7;
}
.cite-empty-label { color: var(--muted); }

/* ---------- 引用面板 ----------
   桌面：正文右侧常驻侧栏，靠「给正文让位」而不是盖住正文。
   实现方式是对 .chat-shell 加右内边距，使它整体左移，面板浮动在右侧空白里。 */
.cite-scrim { display: none; }

.cite-panel {
  position: fixed;
  top: var(--sp-3);
  right: var(--sp-3);
  bottom: var(--sp-3);
  width: min(420px, 34vw);
  z-index: var(--z-drawer);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--panel);
  border: 1px solid var(--line-soft);
  border-radius: var(--radius-xl);
  box-shadow: var(--shadow-1);
  animation: cpIn var(--dur-base) var(--ease-out) both;
}
@keyframes cpIn { from { transform: translateX(12px); opacity: 0 } to { transform: none; opacity: 1 } }

.cp-head {
  display: flex;
  flex: none;
  max-height: 45%;
  overflow-y: auto;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: 20px var(--sp-5) var(--sp-4);
  border-bottom: 1px solid var(--line-soft);
}
.cp-head-text { min-width: 0; }
.cp-title {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  font-size: 18px;
  font-weight: 560;
  letter-spacing: 0;
  margin: 0;
}
.cp-title .line-icon { width: 22px; height: 22px; color: var(--accent); }
.cp-sub {
  font-size: var(--fs-sm);
  color: var(--dim);
  margin-top: 6px;
  line-height: 1.5;
}

/* 标题栏两个图标按钮：折叠 / 关闭。都做成中性面，
   强调色只留给「当前选中的引用」，否则一排按钮会盖过正文里的高亮。 */
.cp-head-actions { display: flex; gap: 2px; flex: none; }
.cp-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 36px; height: 36px;
  padding: 0;
  background: transparent;
  border: 0;
  border-radius: var(--radius-full);
  color: var(--dim);
  cursor: pointer;
  transition: background var(--dur-fast) ease-out, color var(--dur-fast) ease-out;
}
.cp-icon-btn:hover { background: var(--panel-2); color: var(--text); }
.cp-icon-btn:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }

.cp-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: var(--sp-3) var(--sp-3) var(--sp-5);
  scroll-padding-block: 52px var(--sp-3);
}
.cp-tools { display: flex; align-items: center; gap: 8px; flex: none; padding: 8px 20px 0; }
.cp-hint { margin-left: auto; }
.cp-back {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  min-height: 34px;
  font: 520 var(--fs-sm)/1.4 var(--font-sans);
  cursor: pointer;
  color: var(--accent);
  border: 0;
  border-radius: var(--radius-full);
  padding: 4px 10px;
  background: transparent;
}
.cp-back:hover { background: var(--panel-2); }

.cp-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 4px; grid-template-columns: minmax(0, 1fr); }
.cp-item { border-radius: var(--radius-lg); }
.cp-item.on { background: var(--panel-2); }
.cp-item.on.flash { animation: cpFlashBg 750ms var(--ease-out); }
@keyframes cpFlashBg {
  0% { background: var(--accent-soft); }
  100% { background: var(--panel-2); }
}
.cp-item-head { margin: 0; }

/* 每条引用是一个折叠头：编号 + 法名 + 条号 + 折角。整行可点、可聚焦。 */
.cp-trigger {
  display: grid;
  grid-template-columns: 26px minmax(0, 1fr) 18px;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-height: 52px;
  padding: 12px var(--sp-4);
  background: transparent;
  border: 0;
  border-radius: var(--radius-lg);
  text-align: left;
  font: inherit;
  color: var(--text);
  cursor: pointer;
  transition: background var(--dur-fast) ease-out;
}
.cp-trigger:hover { background: var(--panel-2); }
.cp-item.on .cp-trigger:hover { background: var(--panel-3); }
.cp-no { width: 26px; height: 26px; font-size: var(--fs-sm); }
.cp-name {
  min-width: 0;
  font-size: var(--fs-base);
  font-weight: 560;
  line-height: 1.5;
  overflow-wrap: anywhere;
  color: var(--text);
  display: flex;
  align-items: baseline;
  gap: 6px;
  flex-wrap: wrap;
}
.cp-article {
  font-size: var(--fs-sm);
  color: var(--accent);
  font-weight: 500;
}
.cp-chev {
  display: inline-flex;
  color: var(--dim);
  transition: transform var(--dur-fast) ease-out;
}
.cp-item.on .cp-chev { transform: rotate(180deg); }

.cp-item-body { padding: 0 var(--sp-4) var(--sp-4); }
.cp-law {
  font-size: var(--fs-md);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  letter-spacing: 0;
  line-height: 1.9;
  margin: 0;
}
.cp-law mark { color: var(--accent-on-soft); background: var(--accent-soft); border-bottom: 2px solid var(--accent); }
.cp-law mark.current { color: var(--on-accent); background: var(--accent-fill); }
.cp-find {
  position: sticky;
  top: 0;
  z-index: 1;
  display: flex;
  align-items: center;
  gap: 4px;
  min-height: 40px;
  margin: 0 0 12px;
  padding: 0 6px 0 12px;
  color: var(--dim);
  font-size: var(--fs-xs);
  font-variant-numeric: tabular-nums;
  background: var(--panel);
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-full);
}
.cp-find .cp-icon-btn { width: 32px; height: 32px; }
.cp-find .cp-icon-btn:hover { color: var(--accent); background: var(--accent-soft); }
.cp-find span { white-space: nowrap; }
.cp-find:focus-within { border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft); }
.cp-find input {
  flex: 1;
  min-width: 0;
  padding: 7px 0;
  font: inherit;
  font-size: var(--fs-base);
  background: transparent;
  color: var(--text);
  border: 0;
  outline: 0;
}
.cp-find input::placeholder { color: var(--dim); }
.cp-snippet { font-size: var(--fs-sm); color: var(--muted); line-height: 1.8; margin: 0; }
.cp-meta { margin: var(--sp-3) 0 0; display: grid; gap: 5px; font-size: var(--fs-xs); }
/* 标签列 34px 是「效力」「字数」两个词的宽度；「适用」的内容是长路径
   （合同编 / 第二分编 / 典型合同 / 第十四章），必须允许整行换行而不是把词拆开 */
.cp-meta > div { display: grid; grid-template-columns: 34px minmax(0, 1fr); gap: 8px; align-items: start; }
.cp-meta dt { color: var(--dim); }
.cp-meta dd { margin: 0; color: var(--muted); word-break: normal; overflow-wrap: anywhere; line-height: 1.6; }
.cp-loading { display: grid; gap: 7px; padding: 2px 0; }
.cp-sk { height: 11px; display: block; }
.cp-sk.short { width: 55%; }
.cp-err { display: grid; gap: var(--sp-2); font-size: var(--fs-sm); color: var(--warn); }
.cp-link {
  display: inline-block;
  margin-top: var(--sp-3);
  font-size: var(--fs-xs);
  color: var(--muted);
  border-bottom: 1px solid transparent;
}
.cp-link:hover { color: var(--accent); border-bottom-color: var(--accent-line); }

/* 「复制条号」是不依赖任何权限的核对路径（匿名用户也能用），
   所以它排在「在语料浏览中打开」前面，且做成按钮样式。 */
.cp-actions { display: flex; align-items: center; gap: 0 var(--sp-3); flex-wrap: wrap; }
.cp-actions .cp-link { display: inline-flex; align-items: center; min-height: 34px; color: var(--accent); font-size: var(--fs-sm); }
.cp-actions a.cp-link { margin-left: auto; font-size: var(--fs-xs); color: var(--dim); }
.cp-copy {
  background: none;
  border: 0;
  padding: 0;
  font: inherit;
  font-size: var(--fs-xs);
  color: var(--muted);
  cursor: pointer;
}
.cp-copy:hover { text-decoration: underline; text-underline-offset: 3px; }

/* 「能核验到什么程度」：默认收起成一行，展开才是完整边界。
   放在副标题下方而不是面板底部——它是对整块面板的限定，位置应在最前。 */
.cp-scope {
  margin-top: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--dim);
  line-height: 1.65;
}
.cp-scope > summary {
  cursor: pointer;
  color: var(--muted);
  text-decoration: underline;
  text-underline-offset: 2px;
  text-decoration-color: var(--line);
}
.cp-scope > summary:hover { color: var(--accent); }
.cp-scope p { margin: var(--sp-2) 0 0; }
.cp-scope strong { color: var(--muted); font-weight: 600; }

/* 非「现行有效」才显示的状态行：用警示色，因为它是例外。 */
.cp-meta .warn-text { color: var(--warn); }

/* 技术字段折叠区：与法律信息分层，不占第二层阅读。 */
.cp-tech {
  margin-top: var(--sp-3);
  font-size: var(--fs-xs);
  color: var(--dim);
}
.cp-tech > summary { cursor: pointer; color: var(--dim); }
.cp-tech > summary:hover { color: var(--muted); }

/* 折叠态：面板整体隐藏（v-show 已处理 display），这里只兜住「没了引用上下文」时的保险 */
.cite-panel.collapsed { display: none; }

/* 折叠后右侧的「展开引用」把手：贴着视口中线，正文恢复满宽 */
.cite-expand {
  position: fixed;
  top: 50%;
  right: 0;
  transform: translateY(-50%);
  z-index: var(--z-sticky);
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 10px 10px 10px 8px;
  border: 1px solid var(--line);
  border-right: 0;
  border-radius: var(--radius-full) 0 0 var(--radius-full);
  background: var(--panel);
  color: var(--muted);
  font-size: var(--fs-xs);
  font-family: inherit;
  cursor: pointer;
  box-shadow: var(--shadow-2);
  transition: background var(--dur-fast) ease-out, color var(--dur-fast) ease-out;
}
.cite-expand:hover { background: var(--panel-2); color: var(--accent); }
.cite-expand:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }

/* ≥1200px：面板宽度加两侧留白，避免遮挡正文。 */
@media (min-width: 1200px) {
  .chat-shell.has-cites {
    padding-right: calc(min(420px, 34vw) + 2 * var(--sp-3));
    transition: padding-right var(--dur-base) var(--ease-out);
  }
}

/* <1200px：底部弹层。正文仍在上方可见，遮罩很淡且只覆盖下半屏。 */
@media (max-width: 1199px) {
  .cite-scrim {
    display: block;
    position: fixed;
    inset: 0;
    z-index: var(--z-mask);
    background: var(--mask);
    animation: fadeIn var(--dur-base) ease-out both;
  }
  .cite-panel {
    top: auto;
    left: 0;
    right: 0;
    bottom: 0;
    width: auto;
    max-height: 76vh;
    max-height: 76dvh;
    border: 0;
    border-top: 1px solid var(--line);
    border-radius: var(--radius-xl) var(--radius-xl) 0 0;
    box-shadow: var(--shadow-3);
    animation: cpUp var(--dur-base) var(--ease-out) both;
  }
  @keyframes cpUp { from { transform: translateY(16px); opacity: 0 } to { transform: none; opacity: 1 } }
  .cp-head { max-height: 32dvh; }
  .cp-body { padding-bottom: max(var(--sp-6), env(safe-area-inset-bottom)); }
  .cp-hint { display: none; }
  .cp-find input { font-size: var(--fs-md); }
  .cite-expand {
    position: static;
    flex: none;
    align-self: flex-end;
    transform: none;
    padding: 8px 14px;
    margin: 6px var(--sp-4) 0 0;
    border: none;
    border-radius: var(--radius-full);
    box-shadow: none;
    background: var(--accent-soft);
    color: var(--accent-on-soft);
  }
  .cite-expand svg { transform: rotate(90deg); }
}

@media (max-width: 720px) {
  .cp-body { padding-inline: var(--sp-2); }
  .cp-trigger, .cp-item-body { padding-inline: var(--sp-3); }
  .cp-title { font-size: var(--fs-md); }
  .cp-tools { padding: 4px var(--sp-2) 0; }
  .cp-back { min-height: 38px; }
  .cp-head { padding: var(--sp-3) var(--sp-4); }
  .cp-actions { gap: 0 var(--sp-2); }
  .cp-find .cp-icon-btn { width: 36px; height: 36px; }
  .ans-body :deep(.ref-btn) { min-height: 27px; min-width: 28px; }
  .cite-open.btn { min-height: 38px; }
}

@media (prefers-reduced-motion: reduce) {
  .cite-panel, .cite-scrim { animation: none; }
  .chat-shell.has-cites { transition: none; }
  .cp-item.on.flash { animation: none; }
}

/* ---------- 回答脚注 ---------- */
.ans-foot {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
  margin-top: var(--sp-3);
  min-height: 28px;
}
.ans-foot .btn { border-radius: var(--radius-full); font-size: var(--fs-sm); }
.ans-foot .tag { margin-right: 6px; }
.ans-foot .tag.ok { color: var(--accent); background: var(--panel-3); }
.ans-foot .tech-details { margin-inline: 6px; }
.ans-foot .answer-copy { gap: 5px; }
.ans-link, .ans-stat { font-size: var(--fs-xs); color: var(--dim); }
.ans-link:hover { color: var(--accent); }
.tech-details { display: inline-flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.tech-details > summary {
  list-style: none;
  cursor: pointer;
  font-size: var(--fs-xs);
  color: var(--dim);
}
.tech-details > summary::-webkit-details-marker { display: none; }
.tech-details > summary:hover { color: var(--accent); }
.tech-details > summary:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; border-radius: 4px; }
.fb {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-height: 34px;
  font: inherit;
  font-size: var(--fs-sm);
  white-space: nowrap;
  background: transparent;
  border: 0;
  border-radius: var(--radius-sm);
  /* color 必须继承到 SVG 的 stroke=currentColor；显式给 svg 上色
     才能在浅底上真的看得见（此前继承到 --dim 后描边过淡，看着像两个空球） */
  color: var(--muted);
  cursor: pointer;
  transition: background var(--dur-fast) ease-out, color var(--dur-fast) ease-out;
}
.fb svg { display: block; }
.fb:hover { background: var(--panel-2); color: var(--text); }
.fb-label { font-size: var(--fs-xs); color: var(--dim); }
.fb-options { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.fb-options .chip:disabled { color: var(--accent); background: var(--accent-soft); }

/* ---------- 输入区 ---------- */
.input-shell {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 16px;
  border-radius: 30px;
  background: var(--panel);
  border: 1px solid var(--line-strong);
  box-shadow: 0 2px 6px #2239600d, 0 5px 18px #2239600b;
  transition: border-color .2s ease, box-shadow .2s ease;
}
.input-shell:focus-within { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent-soft), 0 5px 24px #2453a315; }
.input-shell textarea {
  min-width: 0;
  width: 100%;
  border: 0;
  margin: 0;
  display: block;
  color: var(--text);
  background: transparent;
  font: 400 16px/1.6 var(--font-sans);
  resize: none;
  padding: 4px 8px;
  border-radius: 8px;
  max-height: 30dvh;
  outline: 0;
}
.welcome .input-shell > textarea { font-size: 18px; padding-top: 6px; min-height: 76px; }
.input-shell textarea::placeholder { color: var(--dim); opacity: 1; }
.compose-footer { display: flex; gap: 8px; align-items: center; }
.compose-mode { display: flex; align-items: center; gap: 4px; }
.compose-mode button {
  cursor: pointer;
  font: 520 14px/1.5 var(--font-sans);
  border: 0;
  padding: 9px 14px;
  min-height: 40px;
  border-radius: 22px;
  background: transparent;
  color: var(--muted);
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
}
.compose-mode button:hover { background: var(--panel-2); }
.compose-mode button[aria-pressed=true] { color: var(--accent); background: var(--accent-soft); }
.input-hint { font-size: 12px; color: var(--dim); text-align: right; margin-left: auto; margin-right: 4px; }
.send {
  flex: none;
  width: 44px;
  height: 44px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--accent-fill);
  color: var(--on-accent);
  border: 0;
  border-radius: 50%;
  cursor: pointer;
}
.send:hover:not(:disabled) { background: var(--accent-hi); }
.send:disabled { color: var(--muted); background: var(--panel-3); cursor: default; }
.send svg { width: 23px; height: 23px; }
.case-builder { display: grid; grid-template-columns: minmax(0, 1fr); padding: 5px 6px 4px; }
.case-builder label { font-size: 14px; font-weight: 600; margin: 12px 0 6px; }
.case-builder label small { font-size: 12px; color: var(--dim); font-weight: 400; padding-left: 5px; }
.case-builder textarea { background: var(--panel-2); padding: 10px 14px; border: 1px solid var(--line); border-radius: 14px; resize: vertical; }
.case-builder textarea:focus { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent-soft); }
.case-help { color: var(--muted); font-size: 14px; line-height: 1.65; }
.case-preview { margin-top: 10px; font-size: 14px; }
.case-preview summary { cursor: pointer; color: var(--accent); font-weight: 520; padding: 6px 0; }
.case-preview :is(pre,p) { background: var(--panel-2); padding: 12px 14px; font: inherit; color: var(--muted); border-radius: 12px; white-space: pre-wrap; overflow-wrap: anywhere; }
.followup-action { color: var(--accent); }
.issue-list, .review-note {
  margin: 12px 0; padding: 12px 16px; border-radius: 12px;
  background: var(--panel-2); font-size: 14px; overflow-wrap: anywhere;
}
.review-note { border-left: 3px solid var(--accent); }
.review-note p, .issue-list p { margin: 5px 0; color: var(--muted); white-space: pre-wrap; }
.issue-list summary { cursor: pointer; font-weight: 600; color: var(--accent); }
.issue-list button {
  display: flex; align-items: center; justify-content: space-between; text-align: left; gap: 14px;
  min-height: 42px; width: 100%; padding: 6px 0; color: var(--text); font: inherit; cursor: pointer;
  background: transparent; border: 0; border-top: 1px solid var(--line);
}
.issue-list button:hover { color: var(--accent); }
.comp-note {
  text-align: center;
  text-wrap: balance;
  margin-block: 10px max(14px, env(safe-area-inset-bottom));
  font-size: var(--fs-xs);
  color: var(--dim);
  line-height: 1.5;
}

.drawer-title { font-size: var(--fs-sm); font-weight: 600; }

/* ---------- 历史抽屉 ---------- */
.hist-mask { z-index: calc(var(--z-drawer) + 1); }
.hist-drawer { width: min(380px, 92vw); z-index: calc(var(--z-drawer) + 2); }
.hist-title { font-size: var(--fs-sm); font-weight: 600; }
.hist-sub { margin-top: 2px; font-size: var(--fs-xs); color: var(--dim); }
.hist-list { flex: 1; overflow-y: auto; padding: var(--sp-2) 0; }
.hist-ul { list-style: none; }
.hist-item {
  position: relative;
  display: flex;
  align-items: stretch;
  margin: 0 var(--sp-2) var(--sp-1);
  border-radius: var(--radius-sm);
}
.hist-item:hover { background: var(--panel-2); }
.hist-item.current { background: var(--accent-soft); }
.hist-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-height: 52px;
  padding: 9px 4px 9px 12px;
  background: transparent;
  border: 0;
  border-radius: var(--radius-sm);
  text-align: left;
  color: var(--text);
  font: inherit;
  cursor: pointer;
}
.hist-name {
  max-width: 100%;
  font-size: var(--fs-sm);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.hist-meta { font-size: var(--fs-xs); color: var(--dim); }
.hist-del {
  flex: none;
  align-self: center;
  min-width: 44px;
  min-height: 36px;
  margin-right: 4px;
  padding: 0 8px;
  background: transparent;
  border: 0;
  border-radius: var(--radius-sm);
  color: var(--dim);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: color var(--dur-fast) ease-out, background var(--dur-fast) ease-out;
}
.hist-del:hover:not(:disabled) { color: var(--bad); background: var(--bad-soft); }
.hist-del.armed { color: var(--on-accent); background: var(--bad); }
.hist-del:disabled { opacity: 0.4; cursor: not-allowed; }
.hist-foot {
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  border-top: 1px solid var(--line-soft);
  border-bottom: 0;
}

@media (max-width: 760px) {
  .chat-head { padding: 8px 12px; gap: 4px; }
  .ch-brand { gap: 6px; }
  .ch-name { font-size: 16px; }
  .brand-book { width: 29px; height: 29px; }
  .chat-banner { font-size: 11px; padding: 3px 6px; }
  .ch-actions { gap: 0; }
  .ch-actions .btn { padding: 7px; min-width: 38px; min-height: 40px; }
  .ch-actions .btn span { display: none; }
  .ch-actions .btn[aria-label="控制台"] { margin-left: 3px; background: transparent; color: var(--muted); }
  .chat-main > .chat-scroll { padding-inline: 2px; }
  .cp-actions .cp-link { min-height: 40px; }
  .cite-pill, button.cite-more { min-height: 36px; }
  .bubble.user { max-width: 88%; }
  .step { grid-template-columns: 70px minmax(0,1fr) 40px; }
  .hist-drawer { width: 92vw; }
  .welcome .consult-layout { padding-block: 22px 40px; }
  .workspace-intro { margin-bottom: 22px; }
  .workspace-intro h1 { font-size: clamp(24px, 6.7vw, 32px); }
  .catalog-note { font-size: 13px; margin-top: 6px; }
  .consult-symbol { width: 156px; margin-bottom: 12px; }
  .input-shell { padding: 11px; border-radius: 24px; }
  .chat-shell:not(.welcome) .consult-layout { padding: 4px; }
  .chat-shell:not(.welcome) .case-builder { max-height: 47dvh; }
  .chat-shell:not(.welcome) .input-shell > textarea { max-height: 19dvh; }
  .chat-main > .jump-latest { width: auto; min-height: 32px; margin: 0 auto 3px; }
  .catalog-status { display: none; }
  .welcome .input-shell > textarea { min-height: 78px; font-size: 16px; }
  .compose-mode button { padding: 8px 11px; gap: 5px; font-size: 13px; }
  .send { width: 40px; height: 40px; }
  .key-hint { display: none; }
  .example-prompts { flex-direction: column; align-items: center; gap: 8px; margin-top: 20px; }
  .example-prompt { font-size: 14px; padding: 10px 15px; }
  .case-builder { padding-inline: 2px; }
  .comp-note { font-size: 12px; }
}
@media (max-width: 410px) {
  .chat-shell:not(.welcome) .ch-brand { flex-wrap: wrap; gap: 2px 6px; }
  .chat-shell:not(.welcome) .chat-banner { margin-left: 34px; padding-block: 0; }
}
@media (max-width: 370px) {
  .ch-name { font-size: 14px; }
  .brand-book { width: 24px; height: 24px; }
  .ch-actions .btn { min-width: 34px; }
  .chat-banner { font-size: 10px; padding: 2px 4px; }
  .compose-mode button { padding: 8px; gap: 4px; }
  .compose-footer { gap: 3px; }
  .input-hint { margin-right: 0; }
}
@media (max-height: 560px) {
  .chat-shell:not(.welcome) .case-builder { max-height: 29dvh; }
  .consult-symbol, .catalog-note { display: none; }
  .welcome .consult-layout { padding-block: 10px; }
  .workspace-intro { margin-bottom: 16px; }
  .comp-note { margin-block: 4px; }
}
@media (prefers-reduced-motion: reduce) {
  .pulse, .typing span, .send-dots i { animation: none; }
}
</style>
