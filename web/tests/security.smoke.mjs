/**
 * XSS 载荷验证。判据不是「源码里有没有 onerror 字样」（转义后的字面文本里也有），
 * 而是**去掉我们自己产出的白名单标签后，是否还有任何 `<`**——有就意味着能生成元素。
 */
import { render, esc, extractRefs, restoreRefs } from '../src/markdown.js'

// 渲染器自己会产出的标签/属性（其余一律不允许出现）
const ALLOWED = /<\/?(?:p|br|h[1-6]|strong|em|code|pre|ol|ul|li|blockquote|hr|table|thead|tbody|tr|th|td|div|a|span|button)(?:\s+[^<>]*)?>/gi
const ATTR_SAFE = /\s(?:class|style|href|target|rel|data-ref|title|data-lang|start)="[^"<>]*"/i

const PAYLOADS = [
  ['<script>alert(1)</script>', '脚本标签'],
  ['<img src=x onerror=alert(1)>', '事件属性 img'],
  ['<svg onload=alert(1)>', 'SVG onload'],
  ['<iframe src=javascript:alert(1)>', 'iframe'],
  ['<a href="javascript:alert(1)">x</a>', 'a href'],
  ['<div onclick="alert(1)">点</div>', 'onclick'],
  ['[x](javascript:alert(1))', 'md js 链接'],
  ['[x](data:text/html,<script>alert(1)</script>)', 'md data 链接'],
  ['[x](https://e.com" onmouseover="alert(1))', 'md 属性注入'],
  ['<ref id="x" onmouseover="alert(1)"/>', 'ref 额外属性'],
  ['<style>body{display:none}</style>', 'style 标签'],
  ['&lt;script&gt;', '已转义实体'],
  ['<h1>伪造标题</h1>', '伪造 h1'],
  ['<button data-ref="x">伪造按钮</button>', '伪造按钮'],
]

let bad = 0
for (const [p, name] of PAYLOADS) {
  const { text, ids } = extractRefs(p)
  const html = restoreRefs(render(text), n => `<button type="button" class="ref ref-btn" data-ref="${esc(ids[n])}">[1]</button>`)

  // 移除白名单标签，看还剩不剩 `<`
  const leftover = html.replace(ALLOWED, '@@TAG@@')
  const illegalTag = leftover.includes('<')

  // 所有渲染出的标签，属性必须全部在白名单里
  const tags = html.match(/<[a-z][^>]*>/gi) || []
  const illegalAttr = tags.filter(t => {
    const attrs = t.match(/\s+[a-zA-Z-]+(?:=("|')[^"']*\1)?/g) || []
    return attrs.some(a => !ATTR_SAFE.test(a.trim().startsWith('/') ? a : ' ' + a.trim()))
  })

  const hasDangerProto = /(?:href|src)\s*=\s*"(?:javascript|data|vbscript):/i.test(html)
  const okAll = !illegalTag && illegalAttr.length === 0 && !hasDangerProto
  if (!okAll) { bad++; console.log('  ✗', name, '→', html.slice(0, 120)) }
  else console.log('  ✓', name.padEnd(12), '→ 纯文本 ·', html.slice(0, 70))
}
console.log(bad ? `\n❌ ${bad} 个载荷未安全处理` : '\n✅ 全部载荷安全：无元素注入 / 无事件属性 / 无危险协议')
process.exit(bad ? 1 : 0)
