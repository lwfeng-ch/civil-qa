import { spawn } from 'node:child_process'
import { setTimeout as sleep } from 'node:timers/promises'
import { readFileSync, writeFileSync } from 'node:fs'
import { render, esc, extractRefs, restoreRefs } from '../src/markdown.js'

const SAMPLE = [
  '## 结论',
  '应当返还押金。',
  '',
  '## 依据与适用',
  '1. **押金性质**：属于担保财产权利（《民法典》第388条）<ref id="《民法典》#第388条"/>。',
  '',
  '- 要点一',
  '- 要点二',
  '',
  '> 提示：证据易灭失。'
].join('\n')

const { text, ids } = extractRefs(SAMPLE)
const html = restoreRefs(render(text), n =>
  '<button type="button" class="ref ref-btn" data-ref="' + esc(ids[n]) + '">[' + (n + 1) + ']</button>')
writeFileSync(new URL('./expected.html', import.meta.url), html, 'utf8')

const CHROME = 'C:/Program Files/Google/Chrome/Application/chrome.exe'
const PORT = 9399
const chrome = spawn(CHROME, ['--headless=new', '--disable-gpu', '--no-first-run',
  '--remote-debugging-port=' + PORT, '--user-data-dir=' + process.env.TEMP + '/md-dom-profile',
  'about:blank'], { stdio: 'ignore' })

async function wsUrl() {
  for (let i = 0; i < 80; i++) {
    try {
      const j = await (await fetch('http://127.0.0.1:' + PORT + '/json/version')).json()
      if (j.webSocketDebuggerUrl) return j.webSocketDebuggerUrl
    } catch (e) { /* 未就绪 */ }
    await sleep(200)
  }
  throw new Error('chrome 未就绪')
}

const ws = new WebSocket(await wsUrl())
await new Promise((r, j) => { ws.onopen = r; ws.onerror = j })
let seq = 0
const pend = new Map()
ws.onmessage = (e) => {
  const m = JSON.parse(e.data)
  if (m.id && pend.has(m.id)) {
    const p = pend.get(m.id); pend.delete(m.id)
    m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result)
  }
}
const send = (me, pa = {}, sid) => new Promise((res, rej) => {
  const id = ++seq; pend.set(id, { res, rej })
  ws.send(JSON.stringify({ id, method: me, params: pa, sessionId: sid }))
})
const { targetId } = await send('Target.createTarget', { url: 'about:blank' })
const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true })
const ev = async (x) => {
  const r = await send('Runtime.evaluate', { expression: x, returnByValue: true, awaitPromise: true }, sessionId)
  if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails))
  return r.result.value
}
await send('Page.enable', {}, sessionId)
await send('Page.navigate', { url: 'http://127.0.0.1:8000/' }, sessionId)
for (let i = 0; i < 100; i++) { await sleep(200); if (await ev('document.readyState') === 'complete') break }
await sleep(500)

const counts = await ev(`(() => {
  const host = document.createElement('div')
  host.className = 'ans-body'
  host.innerHTML = ${JSON.stringify(html)}
  document.body.appendChild(host)
  const q = (s) => host.querySelectorAll(s).length
  const h2 = host.querySelector('h2.md-h')
  const li = host.querySelector('ol.md-ol > li')
  const r = {
    'h2.md-h': q('h2.md-h'),
    'strong': q('strong'),
    'ol.md-ol': q('ol.md-ol'),
    'ul.md-ul': q('ul.md-ul'),
    'blockquote.md-quote': q('blockquote.md-quote'),
    'button.ref-btn': q('button.ref-btn'),
    'li 总数': q('li'),
    'ref data-ref': host.querySelector('button.ref-btn')?.getAttribute('data-ref'),
    '文本含 ##': host.textContent.includes('##'),
    '文本含 **': host.textContent.includes('**'),
    'h2 字号': getComputedStyle(h2).fontSize,
    'h2 字重': getComputedStyle(h2).fontWeight,
    'ol 标记': getComputedStyle(li).listStyleType
  }
  host.remove()
  return r
})()`)
console.log(JSON.stringify(counts, null, 2))
ws.close(); chrome.kill(); process.exit(0)
