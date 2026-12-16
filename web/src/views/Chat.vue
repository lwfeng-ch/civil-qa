<script setup>
/**
 * 问答页 —— 面向提问者的主界面。
 *
 * 版式参照当代对话产品（ChatGPT / Claude）的几条做法，而不是"法律工具箱"：
 *   1. **空态是居中的、克制的欢迎区**：一行标题 + 一行说明 + 一个输入框。
 *      示例问题放在输入框下方做成 2 列小卡，不是占半屏的"1-2-1 编号卡阵列"。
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
import { useTicker } from '../useAsync'

const route = useRoute()

const messages = ref([])
const input = ref('')
const sending = ref(false)
const sessionId = ref(localStorage.getItem('civilqa_session') || '')
const listEl = ref(null)
const taEl = ref(null)
const provider = ref('')
const articles = ref(0)

const { now, start: startClock, stop: stopClock } = useTicker(200)

const examples = [
  { t: '定金和订金有什么区别？', d: '合同订立 · 违约责任' },
  { t: '房东不退押金怎么办？', d: '租赁合同 · 返还义务' },
  { t: '楼上装修噪音扰民怎么办？', d: '相邻关系 · 侵权责任' },
  { t: '借钱没写借条还能要回来吗？', d: '借款合同 · 证据' }
]

const isEmpty = computed(() => messages.value.length === 0)
const canSend = computed(() => input.value.trim().length > 0 && !sending.value)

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
  support_gate: '结论缺少法条依据'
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
  const last = (m.events || [])[m.events.length - 1]
  if (!last) return '正在准备…'
  if (last.name === 'start') return '正在理解你的问题…'
  if (last.name === 'intent') return '正在查找相关法条…'
  if (last.name === 'verify') return '正在根据核对结果修改回答…'
  if (last.name === 'decision' && last.data?.tool === 'submit_answer') return '正在逐条核对引用的法条…'
  if (last.name === 'blocked' || last.name === 'gate_triggered') return '正在收尾…'
  return '正在继续查找…'
}

/** 折叠状态下的一行摘要：最后一步动作 + 计时。 */
function progressLine(m) {
  const last = (m.events || [])[m.events.length - 1]
  const label = m.streaming ? waitingLabel(m) : (last ? describe(last).label : '已完成')
  return `${label} · ${elapsedOf(m).toFixed(0)}s`
}

const showSteps = (m) => m.streaming || (m.events && m.events.length > 0)

async function scrollBottom() {
  await nextTick()
  if (!listEl.value) return
  listEl.value.scrollTop = listEl.value.scrollHeight
}

/** 输入框随内容长高（最多 200px），这是对话产品的标准行为 */
function autoGrow() {
  const el = taEl.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 200) + 'px'
}
watch(input, () => nextTick(autoGrow))

function send(text) {
  const q = (text ?? input.value).trim()
  if (!q || sending.value) return
  input.value = ''
  sending.value = true
  startClock()

  messages.value.forEach(m => { if (m.role === 'assistant') m.showProcess = false })
  messages.value.push({ role: 'user', content: q })

  const item = {
    role: 'assistant', content: '', citations: [], events: [],
    status: 'running', streaming: true, showProcess: false,
    message_id: null,
    startedAt: Date.now(), rounds: 0, tokens: 0, elapsed: 0, trace_id: ''
  }
  messages.value.push(item)
  // 身份标：引用面板用它判断「当前显示的是不是这条回答的引用」。
  // 用 push 后的真实下标，避免与 v-for 的 i 漂移。
  item.__index = messages.value.length - 1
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
      // 交付答案里被剥离的悬空引用（后端 `result.stripped`，仅 pass 时有值）。
      item.stripped = data.stripped || []
      // 默认展开：回答一到就把它自己的引用装进右侧面板，读者不用先点一次。
      // 这里**不移动焦点**——用户此刻多半还在输入框里，抢焦点会打断下一步操作。
      // 若用户此前主动折叠了面板，这里也不强行弹回（citeCollapsed 由用户掌控）。
      if (item.citations.length) mountCites(item, item.citations[0].id || item.citations[0].article_id)
      // 零引用时必须把面板清掉：否则右侧还挂着上一条回答的引用，
      // 用户会以为「这条没有依据的回答」其实有 6 条依据（前端评审 2026-12-15）。
      else closeCites(false)
      // 正文此刻才被 v-html 写入（onResult 之前答案是空的）。.ref-btn 的 .on
      // 是 syncAnswerRefs 用 DOM 直接 toggle 的，v-html 重写会把它清掉，
      // 因此挂载面板后补一次同步，保证「默认选中的首条」在正文里也是高亮的。
      nextTick(syncAnswerRefs)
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
   - **默认展开**：回答一生成、只要带引用，右侧面板就自动出现并把首条设为当前项，
     读者不需要先点一次「查看引用」才知道有出处。正文同时收窄让位（≥1200px）。
   - **可折叠**：面板标题栏有折叠按钮；折叠 ≠ 关闭 —— 折叠后正文恢复原宽，
     但面板状态、当前选中项、已取到的条文全文都保留，再展开时原地还原。
     这也是为什么用 v-show 而不是 v-if：v-show 才能保住滚动位置与已加载内容。
   - **会话内保持**：折叠状态存在组件内的 citeCollapsed，切会话不清零
     （同一会话里反复提问时不会每答一次就弹回来）；刷新页面回到默认展开。
     刻意不写 localStorage：默认展开是本页的**语义**，不该被上一次的临时折叠记住。
   - **窄屏**（<1200px）退化为底部弹层；折叠即完全隐藏，正文不受遮挡。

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
/* 「复制条号」的临时反馈状态；无权限依赖，是匿名用户唯一的核对路径。 */
const copiedId = ref('')
let copiedTimer = null
const citePanelEl = ref(null)
const citeCloseEl = ref(null)
let citeReturnEl = null          // 折叠/关闭后要归还焦点的元素

// 有引用上下文（哪怕折叠了）就算「页面是两栏形态」
const citeHasContext = computed(() => Boolean(citePanel.value))
// 真的显示面板 = 有上下文且未折叠
const citeOpen = computed(() => citeHasContext.value && !citeCollapsed.value)
const citeItems = computed(() => citePanel.value?.items || [])

/** 一条引用的完整展示数据：先用消息里已有的 snippet 兜底，再把 /api/article 的正文补进来。 */
function citeOf(c) {
  const id = c.id || c.article_id || ''
  const parts = citeParts(id)
  const body = citeBody[id] || {}
  return {
    id,
    law: c.law || parts.law.replace(/[《》]/g, '') || '—',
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
  const items = (m.citations || []).map(citeOf)
  if (!items.length) return
  // messageIndex 记录「这批引用属于哪一条回答」：跨消息点胶囊时据此判断要不要重挂，
  // 否则面板会一直停在最早上一条回答的引用上（条数与选中项都对不上）。
  citePanel.value = { items, messageIndex: m.__index ?? null }
  citeActive.value = id || items[0].id
  // 剥离量跟着「哪一条回答的引用」走，不能跨消息残留。
  // null = 未知（历史回放），此时不渲染该句，而不是显示「0 处」。
  citeStripped.value = Array.isArray(m.stripped) ? m.stripped.length : null
  // 主动点击时顺带展开（若之前折叠过，点引用的意图就是「我要看」）
  if (focus) citeCollapsed.value = false
  await nextTick()
  await loadCite(citeActive.value)
  if (focus) {
    citeReturnEl = returnEl || document.activeElement
    const trigger = citePanelEl.value?.querySelector('.cp-item.on .cp-trigger')
    if (trigger) {
      trigger.focus()
      trigger.scrollIntoView({ block: 'nearest' })
    }
  }
}

/** 复制「《法名》第 N 条」到剪贴板——匿名用户也能用的核对路径。 */
async function copyCite(c) {
  const text = `${c.law || ''}${c.no || ''}`.trim() || c.id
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
    ta.select()
    try { document.execCommand('copy') } catch { /* 复制失败不阻断阅读 */ }
    document.body.removeChild(ta)
  }
  copiedId.value = c.id
  if (copiedTimer) clearTimeout(copiedTimer)
  copiedTimer = setTimeout(() => { copiedId.value = '' }, 1800)
}

/** 面板内点某条 / 正文里点引用徽记 → 都走这里，保证「选中 + 滚动 + 高亮」一致。 */
async function selectCite(id, { focus = false } = {}) {
  if (!id) return
  if (citeCollapsed.value) citeCollapsed.value = false
  citeActive.value = id
  await loadCite(id)
  await nextTick()
  syncAnswerRefs()
  const el = citePanelEl.value?.querySelector(`[data-cite-id="${cssEscape(id)}"]`)
  if (el) {
    el.scrollIntoView({ block: 'nearest' })
    // 高亮是一次性反馈：选中态本身常驻（.on + aria-current），
    // 这里再闪一下左侧色条，帮眼睛在长列表里找到「刚跳到这一条」。
    el.classList.remove('flash')
    void el.offsetWidth
    el.classList.add('flash')
    if (focus) {
      const trigger = el.querySelector('.cp-trigger')
      if (trigger) trigger.focus({ preventScroll: true })
    }
  }
}

/**
 * 让「依据」段落里命中的那个 ［第N条］ 也带上 .on。
 * 为什么用 DOM 同步而不是重渲染：正文是 v-html 生成的，重渲染会丢掉用户的页面滚动位置
 * 并打断选中文字；这里只增删一个 class，代价最小且不触发布局抖动。
 */
function syncAnswerRefs() {
  const active = citeActive.value
  document.querySelectorAll('.ans-body .ref-btn').forEach((btn) => {
    btn.classList.toggle('on', btn.getAttribute('data-ref') === active)
  })
}

/** 正文里的 `<button class="ref" data-ref>` → 定位到对应条文。 */
function onAnswerRefClick(m, e) {
  const btn = e.target.closest ? e.target.closest('[data-ref]') : null
  if (!btn) return
  const id = btn.getAttribute('data-ref')
  if (!citePanel.value) {
    // 历史消息可能没有 citations：仍然让点击有反馈，而不是静默无响应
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
  if (cur && (cur.loading || cur.data || cur.error)) return
  citeBody[id] = { loading: true }
  try {
    citeBody[id] = { data: await api.article(id) }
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
    else document.querySelector('.cite-expand')?.focus()
  })
}

/** 从标题栏的「展开引用」按钮恢复面板。 */
async function expandCites() {
  citeCollapsed.value = false
  await nextTick()
  await loadCite(citeActive.value)
  const trigger = citePanelEl.value?.querySelector('.cp-item.on .cp-trigger')
  if (trigger) trigger.focus()
}

function closeCites(restoreFocus = true) {
  citePanel.value = null
  citeActive.value = ''
  citeCollapsed.value = false
  if (restoreFocus && citeReturnEl && citeReturnEl.isConnected) citeReturnEl.focus()
  citeReturnEl = null
}

/** 面板内 ↑/↓ 切换条目；Home/End 到首末条。 */
function onPanelKey(e) {
  if (!citeOpen.value) return
  const ids = citeItems.value.map(i => i.id)
  const idx = ids.indexOf(citeActive.value)
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault()
    if (!ids.length) return
    const next = e.key === 'ArrowDown'
      ? Math.min(ids.length - 1, idx + 1)
      : Math.max(0, idx - 1)
    selectCite(ids[next])
  } else if (e.key === 'Home') {
    e.preventDefault()
    selectCite(ids[0])
  } else if (e.key === 'End') {
    e.preventDefault()
    selectCite(ids[ids.length - 1])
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

async function rate(m, rating, reason = '') {
  if (!m.message_id || m.fbSent) return
  const prevFb = m.feedback
  const prevSent = m.fbSent
  m.feedback = rating
  if (rating === 1) m.fbSent = true
  try {
    await api.feedback({ session_id: sessionId.value, message_id: m.message_id, rating, reason })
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
  // 新会话没有引用上下文，面板收起；折叠标志也复位，下一个回答默认展开
  closeCites(false)
  citeCollapsed.value = false
  nextTick(() => taEl.value && taEl.value.focus())
}

/* ── 历史会话抽屉 ── */
const histOpen = ref(false)
const sessions = ref([])
const histLoading = ref(false)
const histArmed = ref('')
const histCloseEl = ref(null)
const histToggleEl = ref(null)
let armTimer = null

function renderMessages(list) {
  messages.value = (list || []).map((m, i) => ({
    // 与 send() 一致：引用面板靠它判断「当前显示的是哪条回答的引用」。
    __index: i,
    role: m.role,
    content: m.content,
    message_id: m.message_id || null,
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
 * 回放/切换会话后，把**最后一条带引用的回答**装进面板。
 * 为什么取最后一条而不是第一条：打开历史会话通常是接着上次继续，
 * 读者要核对的是最近那个回答的出处。没有引用就收起面板，保证默认态干净。
 */
function syncCitesToLatest() {
  const last = [...messages.value].reverse().find(m => m.role === 'assistant' && m.citations?.length)
  if (!last) { closeCites(false); return }
  mountCites(last, last.citations[0].id || last.citations[0].article_id)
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

function closeHistory(restoreFocus = false) {
  histOpen.value = false
  histArmed.value = ''
  if (armTimer) { clearTimeout(armTimer); armTimer = null }
  if (restoreFocus && histToggleEl.value) histToggleEl.value.focus()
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
    localStorage.removeItem('civilqa_session')
    sessionId.value = ''
    closeHistory()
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
    if (s.id === sessionId.value) {
      sessionId.value = ''
      localStorage.removeItem('civilqa_session')
      messages.value = []
    }
    await loadSessions()
  } catch (e) { /* 删不掉就留在列表里，不静默失败 */ }
}

function onEsc(e) {
  if (e.key !== 'Escape') return
  // 关闭顺序按「层级由内到外」：面板盖在页面上，先关面板，再关历史抽屉
  if (citeOpen.value) closeCites(true)
  else if (histOpen.value) closeHistory(true)
}

onMounted(async () => {
  window.addEventListener('keydown', onEsc)
  try {
    const h = await api.health()
    provider.value = h.provider
    // 条数取自 /health（公开接口）。不能用 /stats：它要 admin 权限，
    // 401 会被 api.js 判为「未登录」而把匿名提问者甩到登录页。
    if (h.articles) articles.value = h.articles
  } catch (e) { /* 健康检查失败不影响提问 */ }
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
  const preset = String(route.query.q || '').trim()
  if (preset && !messages.value.length && !sending.value) send(preset)
  nextTick(autoGrow)
})

onUnmounted(() => {
  stopClock()
  window.removeEventListener('keydown', onEsc)
})
</script>

<template>
  <div class="chat-shell" :class="{ welcome: isEmpty, 'has-cites': citeOpen }">
    <header class="chat-head">
      <div class="ch-brand">
        <span class="seal" aria-hidden="true">典</span>
        <div class="ch-brand-text">
          <span class="ch-name">民法典智能问答</span>
          <span class="ch-meta">{{ articles || 1260 }} 条现行法条 · 每条引用都可核对</span>
        </div>
      </div>
      <div class="ch-actions">
        <button ref="histToggleEl" class="btn sm ghost" @click="openHistory">历史</button>
        <button class="btn sm ghost" :disabled="isEmpty" @click="newChat">新对话</button>
        <router-link to="/admin/dashboard" class="btn sm ghost">控制台</router-link>
      </div>
    </header>

    <div v-if="histOpen" class="drawer-mask" @click="closeHistory(true)"></div>
    <aside v-if="histOpen" class="drawer left hist-drawer" role="dialog" aria-modal="true" aria-label="历史会话">
      <div class="dh">
        <div>
          <div class="hist-title">历史会话</div>
          <div class="hist-sub">保存在服务器上，仅你自己可见，可随时删除</div>
        </div>
        <button ref="histCloseEl" class="btn sm ghost" @click="closeHistory(true)">关闭</button>
      </div>

      <div class="hist-list">
        <div v-if="histLoading" class="empty sm">正在载入…</div>
        <div v-else-if="!sessions.length" class="empty sm">
          还没有历史会话。开始一次咨询后，它会留在这里。
        </div>
        <ul v-else class="hist-ul">
          <li v-for="(s, i) in sessions" :key="s.id" class="hist-item" :class="{ current: s.id === sessionId }">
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
        <span class="xsmall dim">若清除浏览器数据，这里的记录可能无法再找回</span>
      </div>
    </aside>

    <div v-if="provider === 'fake'" class="banner chat-banner">
      演示模式：当前未接入在线模型，回答由库内法条抽取生成，用于展示完整流程与引用核对，不作为正式答复。
    </div>

    <!-- 折叠后正文恢复原宽，右侧浮出一个「展开引用」把手：
         它是折叠状态下唯一的恢复入口，所以必须可聚焦、有明确的无障碍名称。 -->
    <button
      v-if="citeHasContext && citeCollapsed"
      class="cite-expand"
      :aria-label="`展开引用面板，共 ${citeItems.length} 条`"
      @click="expandCites"
    >
      <svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true">
        <path d="M15 6l-6 6 6 6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
      </svg>
      <span>引用 {{ citeItems.length }}</span>
    </button>

    <div ref="listEl" class="chat-scroll">
      <!-- 空态：居中、克制。标题一行，说明一行，然后是输入框（在下方 composer 里） -->
      <div v-if="isEmpty" class="hero">
        <h1 class="hero-title">遇到民事纠纷，<br />先把法条找对。</h1>
        <p class="hero-sub">
          用日常语言说出你遇到的麻烦，不必懂法律术语。
          每条回答都会附上依据的法条，可以点开逐条核对；
          查不到可靠依据时，我们会直接告诉你，而不是编一个条号。
        </p>
      </div>

      <div class="msg-list">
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
              class="ans-body"
              @click="onAnswerRefClick(m, $event)"
              @keydown.enter="onAnswerRefClick(m, $event)"
              v-html="renderAnswer(m.content, { interactive: true, citations: m.citations })"
            ></div>
            <div v-else-if="m.streaming" class="typing" aria-hidden="true"><span></span><span></span><span></span></div>

            <!-- 引用入口：面板是默认展开的，这里是「页内索引」而不是唯一入口 ——
                 点任一条号把右侧面板的当前项切过去，面板折叠时就地展开。
                 选中态与面板里的 .on 同源（citeActive），两处高亮始终一致。

                 2026-12-15 改版（用户视角）：
                 旧文案写「依据 N 条 / 等 N 条」——「等 N 条」紧跟在 3 个胶囊后，
                 会被读成「还有 N 条」，与前面的 N 自相矛盾（同一屏出现两个 6）。
                 现在改成「N 处引用 · 还有 M 条 →」，并且把「本句标了几处」
                 （正文里的 [n] 个数）与「本条回答引用了几条法条」分开说：
                 前者是用户肉眼能数到的，后者是面板里的事实。 -->
            <div v-if="m.citations?.length" class="cite-bar">
              <span class="cite-bar-label">本回答依据 {{ m.citations.length }} 条法条</span>
              <div class="cite-bar-list">
                <button
                  v-for="(c, ci) in m.citations.slice(0, 3)"
                  :key="c.id || c.article_id"
                  class="cite-pill"
                  :class="{ on: citeActive === (c.id || c.article_id) }"
                  :aria-pressed="citeActive === (c.id || c.article_id)"
                  :aria-label="`查看引用 ${ci + 1}：${citeParts(c.id || c.article_id).law}${citeParts(c.id || c.article_id).no}`"
                  @click="onPillClick(m, c.id || c.article_id, $event)"
                >[{{ ci + 1 }}] {{ citeParts(c.id || c.article_id).no }}</button>
                <button
                  v-if="m.citations.length > 3"
                  class="cite-more"
                  :aria-label="`展开其余 ${m.citations.length - 3} 条引用`"
                  @click="onPillClick(m, m.citations[3].id || m.citations[3].article_id, $event)"
                >还有 {{ m.citations.length - 3 }} 条 →</button>
              </div>
              <button
                v-if="!citeOpen"
                class="btn sm ghost cite-open"
                @click="onPillClick(m, m.citations[0].id || m.citations[0].article_id, $event)"
              >
                展开引用
              </button>
            </div>
            <!-- 空状态必须有话。旧实现 `v-if="m.citations?.length"` 在零引用时
                 整块消失：拒答（give_up）与门控降级（degraded）的用户看到的是
                 一片空白，既不知道「本来就没有依据」还是「系统忘了显示」。
                 这里按 status 说明**为什么没有**，并给出下一步。 -->
            <p v-else-if="!m.streaming && m.content" class="cite-empty">
              <span class="cite-empty-label">这次回答没有附法条</span>
              <template v-if="m.status === 'give_up'">（在法条库里没找到能支撑结论的条文，按「查不到就不乱说」处理）</template>
              <template v-else-if="m.status === 'degraded'">（回答没有完整走完，以下仅为已找到的相关法条）</template>
              <template v-else-if="m.status === 'blocked'">（这不是民事法律问题，超出本系统受理范围）</template>
              <template v-else>（这次回答没有标注条号。可以追问「请给出法条依据」再问一次）</template>
            </p>

            <div class="ans-foot">
              <span v-if="!m.streaming" class="tag" :class="statusMeta(m.status).cls">{{ statusMeta(m.status).text }}</span>
              <details v-if="m.trace_id || m.rounds" class="tech-details">
                <summary>技术信息</summary>
                <router-link v-if="m.trace_id" :to="`/obs/traces/${m.trace_id}`" class="ans-link">查看完整作答记录</router-link>
                <span v-if="m.rounds" class="ans-stat">{{ m.rounds }} 轮查找 · 消耗 {{ m.tokens }} 个单位 · 用时 {{ m.elapsed }} 秒</span>
              </details>
              <div class="spacer"></div>

              <template v-if="m.message_id && !m.streaming">
                <template v-if="m.feedback === undefined">
                  <button class="fb" aria-label="有帮助" title="有帮助" @click="rate(m, 1)">
                    <svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true"><path d="M7 22V10l5-8 1 1v6h6a2 2 0 0 1 2 2l-2 9a2 2 0 0 1-2 1.6H7zM4 10h2v12H4z" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/></svg>
                  </button>
                  <button class="fb" aria-label="没帮助" title="没帮助" @click="rate(m, -1)">
                    <svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true"><path d="M17 2v12l-5 8-1-1v-6H5a2 2 0 0 1-2-2l2-9A2 2 0 0 1 7 2.4h10zM20 2h-2v12h2z" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/></svg>
                  </button>
                </template>
                <template v-else-if="m.feedback === -1 && !m.fbSent">
                  <span class="fb-label">哪里没帮助？</span>
                  <button v-for="opt in FB_REASONS" :key="opt.v" class="chip" @click="rate(m, -1, opt.v)">{{ opt.t }}</button>
                </template>
                <span v-else class="fb-label">已反馈</span>
              </template>
            </div>
          </template>
        </div>
      </div>

      <!-- 空态示例：放在输入框上方，2 列小卡 -->
      <div v-if="isEmpty" class="ex-wrap">
        <div class="ex-grid">
          <button v-for="ex in examples" :key="ex.t" class="ex-card" @click="send(ex.t)">
            <span class="ex-t">{{ ex.t }}</span>
            <span class="ex-d">{{ ex.d }}</span>
          </button>
        </div>
      </div>
    </div>

    <div class="composer">
      <div class="input-shell">
        <textarea
          ref="taEl"
          v-model="input"
          rows="1"
          :placeholder="sending ? '正在查找与核对法条…' : '说说你遇到的民事法律问题…'"
          aria-label="描述你遇到的民事法律问题"
          @keydown="onKeydown"
        ></textarea>
        <button class="send" :disabled="!canSend" aria-label="发送" @click="send()">
          <svg v-if="!sending" viewBox="0 0 24 24" width="17" height="17" aria-hidden="true"><path d="M12 20V5M12 5l-6 6M12 5l6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>
          <span v-else class="send-dots" aria-hidden="true"><i></i><i></i><i></i></span>
        </button>
      </div>
      <div class="comp-note">回答依据现行有效法条生成，仅供参考，不构成法律意见；具体个案请咨询执业律师。</div>
    </div>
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
    class="cite-panel"
    :class="{ collapsed: citeCollapsed }"
    role="complementary"
    aria-labelledby="cite-panel-title"
    tabindex="-1"
    @keydown="onPanelKey"
  >
    <header class="cp-head">
      <div class="cp-head-text">
        <h2 id="cite-panel-title" class="cp-title">这条回答依据的法条</h2>
        <p class="cp-sub">
          共 {{ citeItems.length }} 条 · 条号与原文已核对
          <template v-if="citeStripped">· 另有 {{ citeStripped }} 处查不到出处的引用，已从回答中删除</template>
        </p>
        <!-- 「可核验范围」是这块面板最容易过度承诺的地方：
             旧副标题写「原文可核对」，读起来像「逐字权威原文 + 经系统确认适用于你」。
             实际系统只做了五件确定性的事，其余都做不到。这里把边界摊开，
             默认一句话摘要，展开看完整清单——既不失可信度，也不藏短板。 -->
        <details class="cp-scope">
          <summary>这些条号核对到了什么程度</summary>
          <p><strong>已经核对</strong>：条号确实存在于我们的法条库；没有把别的法律的条号算到这部法上；不是已废止的旧法；属于本次查找命中的法条；回答中提到的金额、期限等数字，在被引用的法条原文里能找到。</p>
          <p><strong>尚未核对</strong>：这条法律是否适用于你的具体情况；法院是否会采纳这个观点；条文后来是否又被修订或有新的司法解释；与官方公布文本是否逐字一致。具体个案请咨询执业律师。</p>
        </details>
      </div>
      <div class="cp-head-actions">
        <button
          ref="citeCollapseEl"
          class="cp-icon-btn"
          aria-label="折叠引用面板"
          title="折叠（正文恢复原宽）"
          @click="collapseCites"
        >
          <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
            <path d="M9 6l6 6-6 6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
          </svg>
        </button>
        <button ref="citeCloseEl" class="cp-icon-btn" aria-label="关闭引用（不保留引用上下文）" title="关闭" @click="closeCites(true)">
          <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
            <path d="M6 6l12 12M18 6L6 18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>
          </svg>
        </button>
      </div>
    </header>

    <div class="cp-body">
      <p class="cp-hint xsmall dim">按 ↑ / ↓ 在条目间切换</p>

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
              <span class="cp-no">[{{ i + 1 }}]</span>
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
            <!-- 失败态：旧文案把 `ApiError.message` 原样贴出来（实测显示
                 「404 条文不存在（题录信息仍可用于核对条号）」），用户会把
                 「原文没取到」读成「这个条号是编造的」。这里只说事实：
                 原文没取到，条号本身仍然有效，并给出可自行核对的路径。 -->
            <p v-else-if="c.error" class="state-err cp-err">
              暂时没能取到法条原文<span class="dim">（可能是网络或数据服务波动，条号本身没有问题）</span>。
              法律名称与条号已经核对过，可以复制条号自行查验。
            </p>
            <template v-else>
              <p v-if="c.full" class="law-text cp-law">{{ c.full }}</p>
              <p v-else class="cp-snippet">{{ c.snippet }}…</p>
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
              <button class="cp-link cp-copy" @click="copyCite(c)">
                {{ copiedId === c.id ? '已复制' : '复制条号' }}
              </button>
              <a
                class="cp-link"
                :href="`/admin/corpus?q=${encodeURIComponent(c.no)}`"
                :aria-label="`在语料浏览中打开 ${c.law}${c.no}`"
              >在语料浏览中打开 →</a>
            </div>
          </div>
        </li>
      </ol>
    </div>
  </aside>
</template>

<style scoped>
.chat-shell {
  max-width: 860px;
  margin: 0 auto;
  padding: 0 var(--sp-5);
  height: 100vh;
  height: 100dvh;
  display: flex;
  flex-direction: column;
  position: relative;
  z-index: var(--z-content);
}

/* ---------- 顶栏 ---------- */
.chat-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: var(--sp-4) 0 var(--sp-3);
}
.ch-brand { display: flex; align-items: center; gap: 9px; min-width: 0; }
.ch-brand-text { display: flex; flex-direction: column; min-width: 0; }
.ch-name { font-size: var(--fs-sm); font-weight: 600; letter-spacing: -0.006em; }
.ch-meta { font-size: var(--fs-xs); color: var(--dim); margin-top: 1px; }
.ch-actions { display: flex; gap: 4px; flex-wrap: wrap; justify-content: flex-end; }

.chat-banner { margin-bottom: var(--sp-3); }

.chat-scroll {
  flex: 1;
  overflow-y: auto;
  padding-bottom: var(--sp-4);
  display: flex;
  flex-direction: column;
}

/* ---------- 空态 ----------
   空态不是「标题钉在 12vh + 示例钉在底部」——那会在中间留出半屏死白。
   现在整组（标题 + 说明 + 示例）作为一块垂直居中的内容，输入框在它下方固定。 */
.hero {
  padding: 0;
  text-align: center;
}
.hero-title {
  /* 标题断行由 <br> 显式控制，不依赖 max-width 的字符数估算：
     窄屏下 20ch 会把「先把法条找对。」再折成两行，读起来像断了半句。 */
  font-size: clamp(24px, 3.2vw, 33px);
  font-weight: 600;
  letter-spacing: -0.024em;
  line-height: 1.32;
  margin: 0 auto;
  text-wrap: balance;
}
.hero-title br { display: none; }
@media (min-width: 560px) {
  .hero-title br { display: inline; }
}
.hero-sub {
  max-width: 44ch;
  margin: var(--sp-4) auto 0;
  color: var(--muted);
  font-size: var(--fs-base);
  line-height: 1.7;
}

/* 空态整组居中：标题 / 示例 / 输入框一起居中，而不是各钉一头 */
.chat-shell.welcome .chat-scroll {
  justify-content: center;
  padding-bottom: 0;
}
.chat-shell.welcome .composer { padding-bottom: var(--sp-8); }

.ex-wrap { padding-top: var(--sp-7); }
.ex-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--sp-2);
  max-width: 720px;
  margin: 0 auto;
}
.ex-card {
  display: flex;
  flex-direction: column;
  gap: 2px;
  text-align: left;
  background: transparent;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  padding: 11px 14px;
  min-height: 62px;
  cursor: pointer;
  font: inherit;
  transition: background var(--dur-fast) ease-out, border-color var(--dur-fast) ease-out;
}
.ex-card:hover { background: var(--panel); border-color: var(--border-ctl); }
.ex-t { font-size: var(--fs-sm); color: var(--text); line-height: 1.5; }
.ex-d { font-size: var(--fs-xs); color: var(--dim); }

/* ---------- 消息 ---------- */
.msg-list { display: flex; flex-direction: column; gap: var(--sp-5); padding-top: var(--sp-4); }
.msg { display: flex; flex-direction: column; min-width: 0; }
.msg.user { align-items: flex-end; }

.bubble.user {
  background: var(--panel-2);
  color: var(--text);
  padding: 10px 15px;
  border-radius: var(--radius-lg);
  border-bottom-right-radius: var(--radius-xs);
  max-width: 78%;
  font-size: var(--fs-base);
  line-height: 1.6;
  white-space: pre-wrap;
}

/* 助手回答：无边框正文，直接坐在画布上 */
.ans-body {
  font-size: var(--fs-base);
  line-height: var(--lh-loose);
  color: var(--text);
  white-space: normal;
  letter-spacing: 0;
  max-width: var(--prose-max);
}
.ans-body :deep(.ref) {
  color: var(--accent);
  font-weight: 500;
  white-space: nowrap;
}

/* 「依据」里的 ［第N条］ 是可点入口：给一层极淡的底 + 下划线意图，
   让读者一眼看出「这里能点」，同时不破坏法律文本的排版节奏。
   色值全部走令牌：浅/深两套主题下都 ≥4.5（accent 在 panel 上实测 5.44/5.04）。 */
.ans-body :deep(.ref-btn) {
  font: inherit;
  font-family: var(--font-mono);
  font-size: 0.94em;
  color: var(--accent);
  background: var(--accent-soft);
  border: 1px solid transparent;
  border-radius: var(--radius-xs);
  padding: 0 4px;
  margin: 0 1px;
  cursor: pointer;
  white-space: nowrap;
  line-height: 1.5;
  transition: background var(--dur-fast) ease-out, border-color var(--dur-fast) ease-out;
}
.ans-body :deep(.ref-btn:hover) {
  background: var(--accent-line);
  border-color: var(--accent);
}
/* 已在右侧面板被选中的那一条：给实心底，形成「正文 ↔ 面板」的呼应 */
.ans-body :deep(.ref-btn.on) {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--on-accent);
}
.ans-body :deep(.ref-btn:focus-visible) {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}

/* 进度行：一行，低存在感 */
.progress {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  align-self: flex-start;
  background: transparent;
  border: 0;
  border-radius: var(--radius-sm);
  padding: 3px 8px 3px 2px;
  margin-bottom: var(--sp-3);
  color: var(--dim);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: color var(--dur-fast) ease-out, background var(--dur-fast) ease-out;
}
.progress:hover { background: var(--panel-2); color: var(--muted); }
.progress.live { color: var(--muted); }
.progress-text { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.progress-toggle { color: var(--dim); text-decoration: underline; text-underline-offset: 2px; }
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
  font-size: 0.92em;
  color: var(--dim);
  opacity: 0.8;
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

/* ---------- 引用入口：一行胶囊，不再平铺 ---------- */
.cite-bar {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex-wrap: wrap;
  margin-top: var(--sp-4);
  padding-top: var(--sp-3);
  border-top: 1px solid var(--line-soft);
  max-width: var(--prose-max);
}
.cite-bar-label { font-size: var(--fs-xs); color: var(--dim); }
.cite-bar-list { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.cite-pill {
  font-family: var(--font-mono);
  font-size: var(--fs-xs);
  min-height: 26px;
  padding: 2px 10px;
  border: 1px solid var(--accent-line);
  border-radius: var(--radius-full);
  background: var(--accent-soft);
  color: var(--accent);
  cursor: pointer;
  transition: background var(--dur-fast) ease-out, border-color var(--dur-fast) ease-out;
}
.cite-pill:hover { background: var(--accent-line); border-color: var(--accent); }
/* 与面板里的 .cp-item.on 同源（citeActive）：正文下方的胶囊和右侧列表高亮永远一致，
   读者不会出现「点了第 722 条，面板却高亮第 758 条」的割裂。 */
.cite-pill.on {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--on-accent);
}
.cite-more { font-size: var(--fs-xs); color: var(--dim); }
.cite-open { margin-left: auto; color: var(--muted); }

/* 「还有 N 条 →」现在是按钮（旧实现是不可点的 span）：点它应能跳到第 4 条，
   否则用户看得到条号却进不去。样式保持与旁边的静态文字同量级。 */
button.cite-more {
  font: inherit;
  font-size: var(--fs-xs);
  color: var(--muted);
  background: none;
  border: 0;
  padding: 2px 0;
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
  top: 0;
  right: 0;
  bottom: 0;
  width: min(400px, 34vw);
  z-index: var(--z-drawer);
  display: flex;
  flex-direction: column;
  background: var(--panel);
  border-left: 1px solid var(--line);
  box-shadow: var(--shadow-3);
  animation: cpIn var(--dur-base) var(--ease-out) both;
}
@keyframes cpIn { from { transform: translateX(12px); opacity: 0 } to { transform: none; opacity: 1 } }

.cp-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: var(--sp-4) var(--sp-5);
  border-bottom: 1px solid var(--line-soft);
}
.cp-head-text { min-width: 0; }
.cp-title {
  font-size: var(--fs-md);
  font-weight: 600;
  letter-spacing: -0.01em;
  margin: 0;
}
.cp-sub {
  font-size: var(--fs-xs);
  color: var(--dim);
  margin-top: 3px;
  line-height: 1.5;
}

/* 标题栏两个图标按钮：折叠 / 关闭。都做成中性面，
   强调色只留给「当前选中的引用」，否则一排按钮会盖过正文里的高亮。 */
.cp-head-actions { display: flex; gap: 2px; flex: none; }
.cp-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px; height: 30px;
  padding: 0;
  background: transparent;
  border: 0;
  border-radius: var(--radius-sm);
  color: var(--dim);
  cursor: pointer;
  transition: background var(--dur-fast) ease-out, color var(--dur-fast) ease-out;
}
.cp-icon-btn:hover { background: var(--panel-2); color: var(--text); }
.cp-icon-btn:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }

.cp-body { flex: 1; overflow-y: auto; padding: var(--sp-3) 0 var(--sp-5); }
.cp-hint { padding: 0 var(--sp-5) var(--sp-2); }

.cp-list { list-style: none; margin: 0; padding: 0; }
.cp-item { border-bottom: 1px solid var(--line-soft); position: relative; }
/* 选中态三重表达，避免只靠背景色（色弱/低亮度屏幕上单靠底色很难分辨）：
   ① 左侧 3px 强调色竖条 ② 底色提亮 ③ 序号变强调色 */
.cp-item::before {
  content: "";
  position: absolute;
  left: 0; top: 0; bottom: 0;
  width: 3px;
  background: transparent;
  transition: background var(--dur-fast) ease-out;
}
.cp-item.on { background: var(--panel-2); }
.cp-item.on::before { background: var(--accent); }

/* 从正文/胶囊「跳到这一条」时的一次性高亮：竖条闪一下即回落到常驻选中态 */
.cp-item.flash::before { animation: cpFlash 900ms var(--ease-out); }
@keyframes cpFlash {
  0% { background: var(--accent); box-shadow: 0 0 0 0 var(--accent-line); }
  100% { background: var(--accent); box-shadow: 0 0 0 6px transparent; }
}
.cp-item.flash { animation: cpFlashBg 900ms var(--ease-out); }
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
  min-height: 46px;
  padding: 10px var(--sp-5);
  background: transparent;
  border: 0;
  text-align: left;
  font: inherit;
  color: var(--text);
  cursor: pointer;
  transition: background var(--dur-fast) ease-out;
}
.cp-trigger:hover { background: var(--panel-2); }
.cp-item.on .cp-trigger:hover { background: transparent; }
.cp-no {
  font-family: var(--font-mono);
  font-size: var(--fs-2xs);
  color: var(--dim);
  font-variant-numeric: tabular-nums;
}
.cp-item.on .cp-no { color: var(--accent); }
.cp-name {
  min-width: 0;
  font-size: var(--fs-sm);
  color: var(--text);
  display: flex;
  align-items: baseline;
  gap: 6px;
  flex-wrap: wrap;
}
.cp-article {
  font-family: var(--font-mono);
  font-size: var(--fs-xs);
  color: var(--accent);
  font-weight: 500;
}
.cp-chev {
  display: inline-flex;
  color: var(--dim);
  transition: transform var(--dur-fast) ease-out;
}
.cp-item.on .cp-chev { transform: rotate(180deg); }

.cp-item-body { padding: 0 var(--sp-5) var(--sp-4) calc(var(--sp-5) + 34px); }
.cp-law {
  font-size: var(--fs-sm);
  line-height: 1.9;
  margin: 0;
}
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
.cp-err { font-size: var(--fs-xs); }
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
.cp-actions { display: flex; align-items: center; gap: var(--sp-3); flex-wrap: wrap; }
.cp-copy {
  background: none;
  border: 0;
  border-bottom: 1px solid var(--accent-line);
  padding: 0;
  font: inherit;
  font-size: var(--fs-xs);
  color: var(--muted);
  cursor: pointer;
}
.cp-copy:hover { color: var(--accent); }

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
@media (max-width: 1199px) {
  /* 窄屏折叠后同样用这个把手，但要抬高，避免压到输入框 */
  .cite-expand { top: auto; bottom: 96px; transform: none; }
}

/* ≥1200px：面板占右侧固定宽度，正文区收窄让位（不覆盖正文）。
   收窄量 = 面板宽 + 两侧留白，用 400px 与 min() 同一套算法。 */
@media (min-width: 1200px) {
  .chat-shell.has-cites {
    padding-right: calc(min(400px, 34vw) + var(--sp-4));
    max-width: 1180px;
    transition: padding-right var(--dur-base) var(--ease-out);
  }
  .cite-panel { box-shadow: none; border-left: 1px solid var(--line); }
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
    max-height: 72vh;
    border-left: 0;
    border-top: 1px solid var(--line);
    border-radius: var(--radius-lg) var(--radius-lg) 0 0;
    animation: cpUp var(--dur-base) var(--ease-out) both;
  }
  @keyframes cpUp { from { transform: translateY(16px); opacity: 0 } to { transform: none; opacity: 1 } }
  .cp-body { padding-bottom: var(--sp-6); }
}

@media (max-width: 720px) {
  .cp-trigger { padding-left: var(--sp-4); padding-right: var(--sp-4); }
  .cp-item-body { padding-left: calc(var(--sp-4) + 34px); padding-right: var(--sp-4); }
  .cp-head { padding: var(--sp-3) var(--sp-4); }
  .cp-hint { padding-left: var(--sp-4); }
}

@media (prefers-reduced-motion: reduce) {
  .cite-panel, .cite-scrim { animation: none; }
  .chat-shell.has-cites { transition: none; }
  .cp-item.flash, .cp-item.flash::before { animation: none; }
}

/* ---------- 回答脚注 ---------- */
.ans-foot {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: var(--sp-3);
  min-height: 28px;
}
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
  width: 28px; height: 28px;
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

/* ---------- 输入区 ---------- */
.composer { padding: var(--sp-2) 0 var(--sp-4); }
.input-shell {
  display: flex;
  align-items: flex-end;
  gap: 8px;
  background: var(--panel);
  border: 1px solid var(--border-ctl);
  border-radius: var(--radius-xl);
  padding: 8px 8px 8px 16px;
  box-shadow: var(--shadow-2);
  transition: border-color var(--dur-fast) ease-out, box-shadow var(--dur-fast) ease-out;
}
.input-shell:focus-within {
  border-color: var(--accent);
  box-shadow: var(--shadow-2), 0 0 0 3px var(--accent-soft);
}
.input-shell textarea {
  flex: 1;
  min-width: 0;
  background: transparent;
  border: 0;
  outline: none;
  color: var(--text);
  font: inherit;
  font-size: var(--fs-base);
  resize: none;
  max-height: 200px;
  line-height: 1.6;
  padding: 7px 0;
}
.input-shell textarea::placeholder { color: var(--dim); }
.send {
  flex: none;
  width: 34px; height: 34px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--accent-fill);
  color: var(--on-accent);
  border: 0;
  border-radius: var(--radius-full);
  cursor: pointer;
  transition: background var(--dur-fast) ease-out, opacity var(--dur-fast) ease-out;
}
.send:hover:not(:disabled) { background: var(--accent-hi); }
.send:disabled { background: var(--panel-3); color: var(--dim); cursor: not-allowed; }
.send-dots { display: flex; gap: 2px; }
.send-dots i { width: 3px; height: 3px; border-radius: 50%; background: currentColor; animation: blink 1.1s infinite; }
.send-dots i:nth-child(2) { animation-delay: 0.15s; }
.send-dots i:nth-child(3) { animation-delay: 0.3s; }

.comp-note {
  text-align: center;
  margin-top: 10px;
  font-size: var(--fs-xs);
  color: var(--dim);
  line-height: 1.5;
}

.drawer-title { font-size: var(--fs-sm); font-weight: 600; }

/* ---------- 历史抽屉 ---------- */
.hist-drawer { width: min(380px, 92vw); }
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

/* ---------- 窄屏 ---------- */
@media (max-width: 720px) {
  .chat-shell { padding: 0 var(--sp-4); }
  .chat-head { padding: var(--sp-3) 0 var(--sp-2); }
  .ch-actions .btn { padding: 4px 8px; }
  .hero { padding-top: 7vh; }
  .ex-grid { grid-template-columns: 1fr; }
  .bubble.user { max-width: 88%; }
  .step { grid-template-columns: 70px minmax(0, 1fr) 40px; }
  .hist-drawer { width: 92vw; }
}

@media (prefers-reduced-motion: reduce) {
  .pulse, .typing span, .send-dots i { animation: none; }
}
</style>
