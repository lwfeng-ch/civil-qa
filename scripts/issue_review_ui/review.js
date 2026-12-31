'use strict'
const byId = id => document.getElementById(id)
const {data, columns, choices} = JSON.parse(byId('payload').textContent)
const jump = byId('jump')
const notes = byId('notes')
const meter = byId('meter')
const alertBox = byId('message')
const initial = '离线评阅　·　请独立填写三项判断和说明。'
let answers = data.map(() => ['', '', '', ''])
let index = 0
let dirty = false
let revision = 0

function notify(text, error = false) {
  alertBox.textContent = text
  alertBox.classList.toggle('error', error)
}

function complete(values) {
  return values.every(value => value.trim().length > 0)
}

function update() {
  const count = answers.filter(complete).length
  meter.value = count
  byId('progress').textContent = count + ' / ' + data.length + ' 已完成'
  byId('state').textContent = complete(answers[index]) ? '本问已填写' : '本问待补充'
  byId('continue').textContent = count === data.length ? '导出完整表' : '完成并继续'
  byId('missing').disabled = count === data.length
  jump.options[index].textContent = data[index][0] + (complete(answers[index]) ? ' ✓' : '')
}

function change(col, value) {
  answers[index][col] = value
  dirty = true
  revision++
  ;(col === 3 ? notes : groups[col]).classList.remove('invalid')
  notify('更改仅保存在当前页面。离开前请导出。')
  update()
}

const groups = choices.map((options, i) => {
  const field = document.createElement('fieldset')
  const legend = document.createElement('legend')
  const list = document.createElement('div')
  list.className = 'options'
  legend.textContent = columns[i + 4]
  field.append(legend, list)
  for (const value of options) {
    const label = document.createElement('label')
    const radio = document.createElement('input')
    radio.type = 'radio'
    radio.name = 'choice' + i
    radio.value = value
    radio.autocomplete = 'off'
    radio.addEventListener('change', () => change(i, value))
    label.append(radio, value)
    list.append(label)
  }
  byId('ratings').append(field)
  return field
})

function show(i, focus = true) {
  index = i
  jump.selectedIndex = i
  const [code, history, question, answer] = data[i]
  byId('history').open = false
  byId('history').hidden = !history
  byId('context').textContent = history
  byId('current').textContent = code + '　用户提问'
  byId('question').textContent = question
  byId('answer').textContent = answer
  document.querySelector('article').scrollTop = 0
  groups.forEach((field, j) => {
    field.classList.remove('invalid')
    for (const radio of field.querySelectorAll('input')) radio.checked = radio.value === answers[i][j]
  })
  notes.classList.remove('invalid')
  notes.value = answers[i][3]
  byId('previous').disabled = i === 0
  byId('next').disabled = i === data.length - 1
  notify(dirty ? '离开前请导出草稿。' : initial)
  update()
  if (focus) {
    byId('current').focus({preventScroll: true})
    window.scrollTo(0, 0)
  }
}

function flagGaps() {
  const missing = answers[index].map((v, i) => !v.trim() ? columns[4+i] : '').filter(Boolean)
  groups.forEach((g, i) => g.classList.toggle('invalid', !answers[index][i]))
  notes.classList.toggle('invalid', !notes.value.trim())
  notify(data[index][0] + '　请补充' + missing.join('、') + '。', true)
  const field = document.querySelector('fieldset.invalid input, textarea.invalid')
  field?.focus()
}

function advance() {
  for (let n = 1; n <= data.length; n++) {
    const i = (index + n) % data.length
    if (!complete(answers[i])) {
      show(i)
      return
    }
  }
  save(true)
}

function csvValue(s) {
  return '"' + s.replaceAll('"', '""') + '"'
}

function safeNote(s) {
  if (!s.trim()) return ''
  return /^\s*[=+\-@＝＋－＠]|^[\r\n\t]/u.test(s) ? "'" + s : s
}

function save(final) {
  const missing = answers.findIndex(values => !complete(values))
  if (final && missing !== -1) {
    show(missing)
    flagGaps()
    return
  }
  const records = data.map((r, i) => [...r, ...answers[i].slice(0, 3), safeNote(answers[i][3])])
  const csv = [columns, ...records].map(row => row.map(csvValue).join(',')).join('\r\n') + '\r\n'
  const blob = new Blob(['\ufeff', csv], {type: 'text/csv;charset=utf-8'})
  const link = document.createElement('a')
  link.href = URL.createObjectURL(blob)
  link.download = (final ? '初评' : '草稿') + '-' + data[0][0][0] + '.csv'
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 30000)
  dirty = false
  notify('已请求导出' + (final ? '完整表' : '草稿') + '。请在下载目录确认文件。')
  alertBox.scrollIntoView({block: 'nearest'})
}

// Parse quoted multiline fields without normalizing their contents.
function parseCSV(text) {
  const records = []
  let row = [], value = '', quoted = false, closed = false
  for (let i = 0; i < text.length; i++) {
    const c = text[i]
    if (quoted) {
      if (c !== '"') value += c
      else if (text[i + 1] === '"') { value += '"'; i++ }
      else { quoted = false; closed = true }
    } else if (c === ',' || c === '\n' || c === '\r') {
      if (row.length >= columns.length) throw Error('列数不符')
      row.push(value)
      value = ''
      closed = false
      if (c !== ',') {
        if (c === '\r' && text[i+1] === '\n') i++
        records.push(row)
        row = []
        if (records.length > data.length + 1) throw Error('行数不符')
      }
    } else if (closed || (c === '"' && value !== '')) throw Error('引号错误')
    else if (c === '"') quoted = true
    else value += c
  }
  if (quoted) throw Error('缺少闭引号')
  if (row.length || value || closed) records.push([...row, value])
  return records
}

function restore(text) {
  const records = parseCSV(text)
  if (JSON.stringify(records.shift()) !== JSON.stringify(columns) || records.length !== data.length) {
    throw Error('表头或数量不符')
  }
  const order = new Map(data.map(([id], i) => [id, i]))
  const restored = []
  for (const row of records) {
    const i = order.get(row[0])
    if (i === undefined || row.length !== 8 || data[i].some((v, j) => v !== row[j])) throw Error('原文或盲码错误')
    order.delete(row[0])
    if (choices.some((values, j) => row[4+j] && !values.includes(row[4+j])) || row[7].length > 4001) {
      throw Error('标签或说明错误')
    }
    // Pre-fix drafts may have an apostrophe in front of a tab or newline-only value.
    const values = row.slice(4)
    if (/^'?\s*$/u.test(values[3])) values[3] = ''
    restored[i] = values
  }
  return restored
}

byId('load').onclick = () => byId('file').click()
byId('file').onchange = async event => {
  const file = event.target.files[0]
  event.target.value = ''
  if (!file) return
  const before = revision
  try {
    if (file.size > 2000000) throw Error('草稿过大')
    const restored = restore(new TextDecoder('utf-8', {fatal:true}).decode(await file.arrayBuffer()))
    if (before !== revision) return notify('导入期间内容已变化，请重新选择文件。', true)
    if ((dirty || answers.some(row => row.some(Boolean))) && !confirm('导入将替换本页全部评分。确认已导出需要保留的草稿？')) return
    answers = restored
    revision++
    dirty = false
    jump.querySelectorAll('option').forEach((option, i) => {
      option.textContent = data[i][0] + (complete(answers[i]) ? ' ✓' : '')
    })
    show(Math.max(0, restored.findIndex(row => !complete(row))))
    notify('已恢复同一份评阅表中的评分。')
  } catch {
    notify('导入失败。请使用本页导出的 UTF-8 CSV，保留盲码、原文和评分选项。', true)
  }
}
byId('save').onclick = () => save(false)
byId('finish').onclick = () => save(true)
byId('previous').onclick = () => show(index - 1)
byId('next').onclick = () => show(index + 1)
byId('missing').onclick = advance
byId('continue').onclick = () => complete(answers[index]) ? advance() : flagGaps()
notes.oninput = () => change(3, notes.value)
window.addEventListener('beforeunload', event => {
  if (dirty) { event.preventDefault(); event.returnValue = true }
})
meter.max = data.length
jump.setAttribute('aria-label', '跳至盲码')
data.forEach(r => jump.add(new Option(r[0], r[0])))
jump.onchange = () => show(jump.selectedIndex)
show(0, false)
