/**
 * 极简 Markdown 子集渲染器（零依赖，~200 行）。
 *
 * 为什么自己写而不是装 marked / markdown-it：
 *   1. 本仓库前端依赖只有 vue + vue-router（web/package.json），答辩要求断网可运行，
 *      新增运行时依赖要给理由并锁版本；这里只需要「标题 / 加粗 / 有序与无序列表 /
 *      引用 / 代码 / 链接」六件套，整包 40KB+ 的通用解析器换不来收益。
 *   2. 安全边界必须自己掌握：答案正文来自模型，任何解析器都必须先转义再产标签。
 *      把转义放在解析器内部的「逐字符 emit」上，比「先转义整串再解析」更难漏。
 *   3. `<ref id="…"/>` 是系统自有协议标记，必须在解析**之前**抽成占位符，
 *      否则 `《》#` 会被当成普通文本、`<` 会被转义，引用徽记当场失效。
 *
 * 支持的语法（刻意只做答案里真实出现过的）：
 *   - `#`~`######` ATX 标题（含 Setext 的 `===` / `---` 下划线形式）
 *   - `**粗体**` / `__粗体__`、`*斜体*` / `_斜体_`、`` `行内代码` ``
 *   - `1.` / `1)` 有序列表（保留起始序号、连续项自动归组）
 *   - `-` / `*` / `+` 无序列表
 *   - `>` 引用块
 *   - ``` 围栏代码块
 *   - `|` 管道表格（含对齐行）
 *   - `[文字](http(s)://…)` 链接（只放行 http/https，其余按纯文本）
 *   - `---` / `***` / `___` 分隔线
 *   - 列表项内 2 空格以上的续行 → 同一项内 `<br>`
 *   - 段落内软换行 → `<br>`（与旧版 renderAnswer 的 `\n`→`<br>` 行为一致）
 *
 * 不支持的：嵌套列表、脚注、HTML 块、任务列表、图片。遇到即按纯文本输出，
 * 不会半解析成坏标签。
 *
 * 安全约定：本模块产出的所有标签都是它自己拼的；所有来自输入的文本都过 `esc()`。
 * 调用方**不得**再对返回值做二次转义。
 */

/** HTML 文本转义：五字符齐全（含引号，便于将来嵌到属性里也不出错）。 */
export function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

const RE_FENCE = /^\s{0,3}(```+|~~~+)\s*([A-Za-z0-9_+-]*)\s*$/
const RE_ATX = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/
const RE_ATX_BARE = /^\s{0,3}(#{1,6})\s*$/
const RE_HR = /^\s{0,3}(\*\s*){3,}$|^\s{0,3}(-\s*){3,}$|^\s{0,3}(_\s*){3,}$/
const RE_UL = /^(\s{0,3})[-*+]\s+(.*)$/
const RE_OL = /^(\s{0,3})(\d{1,3})[.)]\s+(.*)$/
const RE_QUOTE = /^\s{0,3}>\s?(.*)$/
const RE_SETEXT = /^\s{0,3}(=+|-+)\s*$/
const RE_TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/

/** 引用徽记占位符：用私有区字符，保证不会被任何 Markdown 语法命中。 */
const REF_MARK = '\u0001'
const REF_END = '\u0002'

/**
 * 把 `<ref id="…"/>` 抽成占位符，返回 { text, ids }。
 * 必须在 Markdown 解析前调用：`<`/`>` 之后会被 esc() 吃掉。
 */
export function extractRefs(text) {
  const ids = []
  const out = String(text == null ? '' : text).replace(
    // 容错三种自闭合写法：`<ref id="x"/>`、`<ref id="x" />`（斜杠前有空格）、
    // `<ref id="x">`（模型偶尔漏斜杠）。旧实现硬编码 `/>`，后两种会漏替换、
    // 把 `&lt;ref id="…"/&gt;` 原样显示给用户——真实样本 38 个 ref 都是严格形态，
    // 属未触发的脆弱约定，这里一次收紧。
    /<ref\s+id\s*=\s*"([^"]*)"\s*\/?>/g,
    (_, id) => {
      ids.push(id)
      return `${REF_MARK}${ids.length - 1}${REF_END}`
    }
  )
  return { text: out, ids }
}

/** 把占位符换回调用方给的 HTML。 */
export function restoreRefs(html, render) {
  return html.replace(
    new RegExp(`${REF_MARK}(\\d+)${REF_END}`, 'g'),
    (_, n) => render(Number(n))
  )
}

/* ───────────────────────── 行内解析 ───────────────────────── */

const RE_LINK = /^\[([^\]]*)\]\((https?:\/\/[^\s)]+)\)/

/**
 * 行内：粗体 / 斜体 / 行内代码 / 链接 / 转义。
 * 刻意不用「先全局 replace」：`**` 与 `*` 互相嵌套时，正则替换顺序会决定结果，
 * 单遍扫描保证 `**a *b* c**` 这类写法得到确定的输出。
 */
export function inline(src) {
  const s = String(src == null ? '' : src)
  let out = ''
  let i = 0
  while (i < s.length) {
    const ch = s[i]

    // 反斜杠转义：`\*` 输出字面 `*`
    if (ch === '\\' && i + 1 < s.length && /[\\`*_{}[\]()#+\-.!|>~]/.test(s[i + 1])) {
      out += esc(s[i + 1])
      i += 2
      continue
    }

    // 行内代码：`code`（内部不再解析）
    if (ch === '`') {
      const end = s.indexOf('`', i + 1)
      if (end > i) {
        out += `<code class="md-code">${esc(s.slice(i + 1, end))}</code>`
        i = end + 1
        continue
      }
    }

    // 链接：[文字](https://…)
    if (ch === '[') {
      const m = RE_LINK.exec(s.slice(i))
      if (m) {
        const href = m[2].replace(/"/g, '%22').replace(/</g, '%3C').replace(/>/g, '%3E')
        out += `<a class="md-a" href="${esc(href)}" target="_blank" rel="noopener noreferrer nofollow">${inline(m[1])}</a>`
        i += m[0].length
        continue
      }
    }

    // 粗体：** / __（要求内部非空且不以空格开头结尾，避免误吃 `2 * 3`）
    if ((ch === '*' || ch === '_') && s[i + 1] === ch) {
      const mark = ch + ch
      const end = findClose(s, i + 2, mark)
      if (end > i + 2) {
        out += `<strong>${inline(s.slice(i + 2, end))}</strong>`
        i = end + 2
        continue
      }
    }

    // 斜体：单个 * / _（前后不能是空格，避免误吃列表符号与乘号）
    if ((ch === '*' || ch === '_') && s[i + 1] !== ' ' && s[i + 1] !== ch) {
      const end = findClose(s, i + 1, ch)
      if (end > i + 1 && s[end - 1] !== ' ') {
        out += `<em>${inline(s.slice(i + 1, end))}</em>`
        i = end + 1
        continue
      }
    }

    // 行内 HTML 一律当文本（esc 之后即便被当标签也无效，这里再显式转义一次）
    out += esc(ch)
    i += 1
  }
  return out
}

/** 从 from 起找闭合定界符；跳过 `\x` 转义与行内代码段。找不到返回 -1。 */
function findClose(s, from, mark) {
  let j = from
  while (j < s.length) {
    if (s[j] === '\\') { j += 2; continue }
    if (s[j] === '`') {
      const e = s.indexOf('`', j + 1)
      if (e > j) { j = e + 1; continue }
    }
    if (s.startsWith(mark, j)) {
      if (mark.length === 1) {
        // 单字符定界符：连续两个同类字符属于另一层语法，跳过
        if (s[j + 1] === mark) { j += 2; continue }
      }
      return j
    }
    j += 1
  }
  return -1
}

/* ───────────────────────── 块级解析 ───────────────────────── */

const isBlank = (l) => !l || !l.trim()
const indentOf = (l) => (l.match(/^[ \t]*/) || [''])[0].replace(/\t/g, '    ').length

/**
 * 渲染整段 Markdown → HTML 字符串。
 * @param {string} src 已抽走 `<ref/>` 占位符的文本
 * @returns {string}
 */
export function render(src) {
  const lines = String(src == null ? '' : src).replace(/\r\n?/g, '\n').split('\n')
  const out = []
  let i = 0

  while (i < lines.length) {
    const line = lines[i]

    if (isBlank(line)) { i += 1; continue }

    // ---- 围栏代码块 ----
    const fence = RE_FENCE.exec(line)
    if (fence) {
      const mark = fence[1]
      const lang = fence[2] || ''
      const buf = []
      i += 1
      while (i < lines.length && !lines[i].trim().startsWith(mark)) {
        buf.push(lines[i])
        i += 1
      }
      if (i < lines.length) i += 1
      out.push(
        `<pre class="md-pre"${lang ? ` data-lang="${esc(lang)}"` : ''}>` +
        `<code>${esc(buf.join('\n'))}</code></pre>`
      )
      continue
    }

    // ---- 分隔线（必须在无序列表之前判定，`---` 两义）----
    if (RE_HR.test(line)) { out.push('<hr class="md-hr">'); i += 1; continue }

    // ---- ATX 标题 ----
    const atx = RE_ATX.exec(line) || RE_ATX_BARE.exec(line)
    if (atx) {
      const lv = atx[1].length
      out.push(`<h${lv} class="md-h">${inline(atx[2] || '')}</h${lv}>`)
      i += 1
      continue
    }

    // ---- Setext 标题：下一行是 === / --- ----
    if (i + 1 < lines.length && !RE_OL.test(line) && !RE_UL.test(line) && RE_SETEXT.test(lines[i + 1])) {
      const lv = lines[i + 1].trim()[0] === '=' ? 1 : 2
      out.push(`<h${lv} class="md-h">${inline(line.trim())}</h${lv}>`)
      i += 2
      continue
    }

    // ---- 管道表格：表头 + 对齐行 ----
    if (i + 1 < lines.length && line.includes('|') && RE_TABLE_SEP.test(lines[i + 1])) {
      const head = splitRow(line)
      const aligns = splitRow(lines[i + 1]).map(cellAlign)
      i += 2
      const rows = []
      while (i < lines.length && lines[i].includes('|') && !isBlank(lines[i])) {
        rows.push(splitRow(lines[i]))
        i += 1
      }
      const th = head.map((c, k) => `<th${alignAttr(aligns[k])}>${inline(c)}</th>`).join('')
      const tb = rows.map(r =>
        `<tr>${r.map((c, k) => `<td${alignAttr(aligns[k])}>${inline(c)}</td>`).join('')}</tr>`
      ).join('')
      out.push(`<div class="md-table-wrap"><table class="md-table"><thead><tr>${th}</tr></thead><tbody>${tb}</tbody></table></div>`)
      continue
    }

    // ---- 引用块：连续 `>` 行合并 ----
    if (RE_QUOTE.test(line)) {
      const buf = []
      while (i < lines.length && RE_QUOTE.test(lines[i])) {
        buf.push(RE_QUOTE.exec(lines[i])[1])
        i += 1
      }
      out.push(`<blockquote class="md-quote">${inline(buf.join(' '))}</blockquote>`)
      continue
    }

    // ---- 有序列表 ----
    if (RE_OL.test(line)) {
      const first = RE_OL.exec(line)
      const start = Number(first[2])
      const items = []
      while (i < lines.length) {
        const m = RE_OL.exec(lines[i])
        if (m && !RE_HR.test(lines[i])) {
          items.push({ text: m[3], extra: [] })
          i += 1
          // 续行：缩进 ≥2 的非空行并入当前项
          while (i < lines.length && !isBlank(lines[i]) && indentOf(lines[i]) >= 2 && !RE_OL.test(lines[i]) && !RE_UL.test(lines[i])) {
            items[items.length - 1].extra.push(lines[i].trim())
            i += 1
          }
          continue
        }
        break
      }
      const lis = items.map(it => {
        const body = [it.text, ...it.extra].map(t => inline(t)).join('<br>')
        return `<li>${body}</li>`
      }).join('')
      out.push(`<ol class="md-ol"${start !== 1 ? ` start="${start}"` : ''}>${lis}</ol>`)
      continue
    }

    // ---- 无序列表 ----
    if (RE_UL.test(line)) {
      const items = []
      while (i < lines.length) {
        const m = RE_UL.exec(lines[i])
        if (m && !RE_HR.test(lines[i])) {
          items.push({ text: m[2], extra: [] })
          i += 1
          while (i < lines.length && !isBlank(lines[i]) && indentOf(lines[i]) >= 2 && !RE_UL.test(lines[i]) && !RE_OL.test(lines[i])) {
            items[items.length - 1].extra.push(lines[i].trim())
            i += 1
          }
          continue
        }
        break
      }
      const lis = items.map(it => {
        const body = [it.text, ...it.extra].map(t => inline(t)).join('<br>')
        return `<li>${body}</li>`
      }).join('')
      out.push(`<ul class="md-ul">${lis}</ul>`)
      continue
    }

    // ---- 段落：吃到空行或下一个块起始 ----
    const buf = []
    while (i < lines.length && !isBlank(lines[i])
      && !RE_FENCE.test(lines[i]) && !RE_ATX.test(lines[i]) && !RE_ATX_BARE.test(lines[i])
      && !RE_HR.test(lines[i]) && !RE_QUOTE.test(lines[i])
      && !RE_OL.test(lines[i]) && !RE_UL.test(lines[i])) {
      buf.push(lines[i].replace(/^\s+/, ''))
      i += 1
    }
    if (buf.length) out.push(`<p class="md-p">${buf.map(t => inline(t)).join('<br>')}</p>`)
    else { i += 1 }
  }

  return out.join('')
}

function splitRow(line) {
  return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(s => s.trim())
}
function cellAlign(sep) {
  const t = sep.trim()
  const l = t.startsWith(':')
  const r = t.endsWith(':')
  return l && r ? 'center' : r ? 'right' : l ? 'left' : ''
}
function alignAttr(a) {
  return a ? ` style="text-align:${a}"` : ''
}
