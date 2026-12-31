import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { strict as assert } from 'node:assert'
import { runInNewContext } from 'node:vm'

const source = readFileSync(new URL('../scripts/issue_review_ui/review.js', import.meta.url), 'utf8')
const functions = ['complete', 'safeNote', 'parseCSV', 'csvValue', 'restore']
const extracted = functions.map(name => {
  const start = source.indexOf('function ' + name + '(')
  assert.notEqual(start, -1)
  return source.slice(start, source.indexOf('\n}', start) + 2)
})
const columns = ['码', '前文', '问题', '答复', '一', '二', '三', '理由']
const data = [['A001', '', '问题', '原文带\n换行和"引号"']]
const choices = [['充分'], ['支持'], ['无']]
const tools = runInNewContext(extracted.join('\n') + '\n({' + functions.join(',') + '})', { columns, data, choices })

test('restored CSV must not turn blank notes into completed opinions', () => {
  for (const blank of ['', '  ', '\n', '\t', '\r\n', '\t \n　']) {
    const row = [...data[0], '充分', '支持', '无', tools.safeNote(blank)]
    const csv = [columns, row].map(r => r.map(tools.csvValue).join(',')).join('\r\n')
    const [answer] = tools.restore(csv)
    assert.equal(tools.complete(answer), false)
    assert.equal(answer[3], '')
  }
  assert.equal(tools.safeNote('=1+2'), "'=1+2")
  assert.equal(tools.safeNote('理由\n引文'), '理由\n引文')
})
