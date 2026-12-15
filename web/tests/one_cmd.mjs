/**
 * 一条命令区分「已渲染」与「原样透传」。
 *   node tests/_tmp/md-repro/one_cmd.mjs            # 跑生产渲染器
 *   node tests/_tmp/md-repro/one_cmd.mjs --legacy   # 跑改动前的旧实现做对照
 */
import { render, extractRefs, restoreRefs, esc } from '../src/markdown.js'

const legacy = process.argv.includes('--legacy')
const SAMPLE = '## 结论\n应当返还押金。\n\n## 依据与适用\n1. **押金性质**：属于担保财产权利（《民法典》第388条）<ref id="《民法典》#第388条"/>。\n\n- 要点一\n- 要点二\n\n> 提示：证据易灭失。'

function legacyRender(t) {
  // = 改动前 api.js:209-223 的逐字等价体
  const body = String(t).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  return body.replace(/&lt;ref id="([^"]+)"\/&gt;/g, (_, id) =>
    `<button type="button" class="ref ref-btn" data-ref="${esc(id)}">[1]</button>`).replace(/\n/g, '<br>')
}

const { text, ids } = extractRefs(SAMPLE)
const html = legacy
  ? legacyRender(SAMPLE)
  : restoreRefs(render(text), n => `<button type="button" class="ref ref-btn" data-ref="${esc(ids[n])}">[${n + 1}]</button>`)

const cnt = (re) => (html.match(re) || []).length
const r = {
  模式: legacy ? '旧实现（改动前）' : '生产渲染器（当前）',
  h2: cnt(/<h2[\s>]/g),
  strong: cnt(/<strong>/g),
  ol: cnt(/<ol[\s>]/g),
  ul: cnt(/<ul[\s>]/g),
  blockquote: cnt(/<blockquote/g),
  ref_btn: cnt(/class="[^"]*ref-btn/g),
  字面井号: html.includes('##'),
  字面星号: html.includes('**'),
  字面短横线项: /<br>- /.test(html),
  字面引用符: /<br>&gt; |^&gt; /.test(html)
}
console.log(JSON.stringify(r, null, 2))
const rendered = r.h2 === 2 && r.strong === 1 && r.ol === 1 && r.ul === 1 && r.blockquote === 1 && r.ref_btn === 1
console.log(rendered ? '=> 判定：已渲染（块级标签齐备，无字面标记）' : '=> 判定：原样透传 / 渲染不完整')
process.exit(rendered === !legacy ? 0 : 1)
