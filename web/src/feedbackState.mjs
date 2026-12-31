const reasons = new Map([
  ['wrong_article', '引用不准'], ['wrong_conclusion', '结论有误'], ['missing_info', '信息不全'],
  ['too_long', '太啰嗦'], ['other', '其他']
])

export function feedbackReason(row) {
  if (row.rating === 1) return '有帮助'
  return reasons.get(row.reason) || row.reason || '未选择原因'
}

export function filterFeedback(rows, query) {
  const term = query.trim().toLocaleLowerCase()
  if (!term) return rows
  return rows.filter(r => [r.id, r.question, r.answer, r.comment, r.review_note, feedbackReason(r)]
    .some(value => String(value ?? '').toLocaleLowerCase().includes(term)))
}

export function regressionBody(form, revision) {
  const question = form.question.trim()
  const category = form.category
  const standard_answer = form.standard_answer.trim()
  const key_points = form.key_points.trim()
  const gold_articles = [...new Set(form.references.split(/[\n、,，]/).map(v => v.trim()).filter(Boolean))]
  if (!question) throw new Error('请填写脱敏问题。')
  if (question.length > 6000 || standard_answer.length > 5000 || key_points.length > 3000) {
    throw new Error('问题最多 6000 字，标准回答最多 5000 字，必含要点最多 3000 字。')
  }
  if (gold_articles.length > 24) throw new Error('每题最多填写 24 条标准条号。')
  if (category === 'multi') {
    const turns = question.split('｜')
    if (turns.length < 2 || turns.some((t, i) => !new RegExp('^第' + (i + 1) + '轮[：:]\\s*\\S').test(t.trim()))) {
      throw new Error('多轮追问至少两轮，按“第1轮：问题｜第2轮：追问”连续编号。')
    }
  }
  if (!standard_answer) throw new Error('请独立填写标准回答。')
  if (!key_points) throw new Error('请填写必含要点。')
  if ((!gold_articles.length && category !== 'refuse') ||
      gold_articles.some(s => !/^《[^《》#\r\n]+》#第[1-9]\d*条$/u.test(s))) {
    throw new Error('标准条号请使用“《民法典》#第577条”格式，每行一条。')
  }
  if (form.confirmed !== true) throw new Error('请先确认已脱敏、具有使用权限并已核对标注。')
  return { revision, confirmed: true, question, category, standard_answer, key_points, gold_articles }
}

// Resolve only from lists returned for this account. A deleted dataset may still have a readable run.
export function resolveEvalLink(query, sets, runs) {
  if (query.set === undefined && query.run === undefined && query.feedback === undefined) return null
  const set = sets.find(s => s.id === query.set)
  const run = runs.find(r => r.id === query.run)
  if (query.run !== undefined && (!run || run.set_id !== query.set)) {
    throw new Error('此账号下找不到对应批次，请返回反馈页核对。')
  }
  if (!set && !run) throw new Error('测试集已移除或当前账号无权查看。')
  if (!query.version || [set, run].some(v => v && v.version !== query.version)) {
    throw new Error('测试集版本已变化，请返回反馈页重新打开。')
  }
  return { set: set?.id || '', run: run?.id || null }
}
