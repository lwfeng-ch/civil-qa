export function percentage(value) {
  return Number.isFinite(value) ? `${(value * 100).toFixed(1)}%` : '—'
}

export function mergeRows(previous, next) {
  const rows = previous.slice()
  for (const row of next) {
    if (row.position > rows.length + 1) return null
    if (row.position === rows.length + 1) rows.push(row)
  }
  return rows
}

export const chartSamples = samples => samples.filter(sample => Number.isFinite(sample.value))
export const changeReport = (old, id, result) => result ? { ...result, id } : old?.id === id ? old : null

const codeNames = {
  answered_ok: '合格（含正确拒答）', answered_bad: '实质作答不合格', no_substantive_answer: '未实质作答',
  refusal_needs_review: '应拒答待人工核', unknown: '数据不足', passed: '通过验收', blocked: '前置拦截',
  degraded: '降级作答', give_up: '拒答', error: '执行异常', runner_error: '执行器异常',
  'gate:transport_failure': '模型连接失败', 'gate:protocol_failure': '模型协议异常', 'gate:idle_loop': '循环无进展',
  'gate:action_budget': '操作预算耗尽', 'gate:stuck_on_search': '重复检索', anchor_blocking: '引用锚定拦截',
  number_anchor_failed: '条号锚定失败', retry_exhausted: '重试次数耗尽', repeated_answer: '重复提交答案',
  'gate:wall_time': '执行超时', 'gate:repeated_answer': '答案重复', 'gate:retry_stop': '重试终止',
  'gate:zero_cite_early_exit': '持续无引用', 'gate:': '门控拦截'
}
export const codeLabel = code => codeNames[code] || Object.entries(codeNames).find(([prefix]) => code?.startsWith(prefix))?.[1] || '其他原因'

const searchStates = {
  healthy: '正常', active: '可用', degraded: '曾降级', disabled: '主动关闭', unknown: '状态未知',
  no_search: '未检索', cooldown: '冷却中', too_few_candidates: '候选不足', low_spread: '分差过小',
  missing_api_key: '缺少服务配置', index_missing: '索引缺失', init_failed: '初始化失败',
  search_failed: '检索失败', rerank_failed: '精排失败', failed: '调用失败', unavailable: '暂不可用'
}
export const searchLabel = code => searchStates[code] || searchStates.unknown

const events = {
  start: '开始', blocked: '前置拦截', intent: '意图识别', decision: '模型决策',
  decision_invalid: '协议异常', decision_transport_error: '调用失败', search: '检索',
  search_rejected: '检索被拒', evidence_delta: '证据变化', observation: '证据回填',
  gate_triggered: '门控触发', force_answer: '强制作答', verify: '验收', final: '最终交付'
}
export const eventLabel = key => events[key] || key
const eventStatuses = {
  verify: { pass: '验收通过', retry: '需重试' },
  final: { pass: '交付成功' }
}
export function eventStatus(event, code) {
  const label = eventStatuses[event]?.[code] || codeLabel(code)
  return `${label}（${code}）`
}
export const categoryLabel = (key, multi) => key === 'multi' ? (multi ? '多轮追问' : '跨条综合') : ({
  single: '单条适用', cross: '跨条综合', adversarial: '对抗纠错', refuse: '超范围拒答',
  unanswerable: '无答案', smalltalk: '寒暄', unknown: '未标注'
}[key] || key)
export const runLabel = state => ({ running: '运行中', stopping: '本题结束后中止', stopped: '已中止',
  interrupted: '已中断', completed: '已完成' }[state] || '未开始')
export const modes = [
  ['auto', '真实模型', '按服务配置作答，离线环境会标明为演示。'],
  ['normal', '正常作答', '脚本演示，先检索再交卷。'], ['fabricate', '故意编造条号', '脚本演示，检查不存在的条文。'],
  ['repealed', '故意引用已废止法律', '脚本演示，验证时效守卫。'], ['no_answer', '故意拒答', '脚本演示，验证违规拒答。']
]
