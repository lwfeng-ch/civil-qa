/**
 * Markdown 渲染回归（零依赖，node 直接跑）。断言全部针对固定样本里的具体标记。
 *   node web/tests/markdown.smoke.mjs
 * 退出码 0 = 全过；1 = 有断言失败（可直接挂提交前检查）。
 */
import { render, inline, esc, extractRefs, restoreRefs } from '../src/markdown.js'

let pass = 0
const fails = []
function ok(name, cond, extra) {
  if (cond) pass += 1
  else fails.push(name + (extra ? ` — ${extra}` : ''))
}
const has = (h, s) => h.includes(s)
const hasNot = (h, s) => !h.includes(s)

/* 固定样本：与 traces.jsonl 第 246 行（真实 chat 会话输出）同构 */
const SAMPLE = `## 结论
房东不退押金，你可以要求房东返还押金。

## 依据与适用
1. **押金性质与返还义务**
   押金在法律上属于**担保财产权利**（《民法典》第388条）。
2. **房东扣除押金的举证责任**
   房东若主张扣除，应当就损失发生事实承担举证责任（第1165条）。

## 适用条件与例外
- 租赁合同有效存续并已终止（期满、协商解除、法定解除均可）。
- 若合同约定"逾期退房按日扣押金"，以约定为准。`

const h = render(SAMPLE)

// 1) 二级标题：3 个 ## 应变成 3 个 <h2>，且不再有字面 ##
ok('h2 数量 = 3', (h.match(/<h2 class="md-h">/g) || []).length === 3, String((h.match(/<h2/g) || []).length))
ok('字面 ## 消失', hasNot(h, '##'))
ok('标题文字正确', has(h, '<h2 class="md-h">结论</h2>') && has(h, '<h2 class="md-h">依据与适用</h2>'))

// 2) 加粗：样本 3 处 **…** → 3 个 <strong>
ok('strong 数量 = 3', (h.match(/<strong>/g) || []).length === 3, String((h.match(/<strong>/g) || []).length))
ok('字面 ** 消失', hasNot(h, '**'))
ok('加粗内容正确', has(h, '<strong>押金性质与返还义务</strong>'))

// 3) 有序列表：1./2. → <ol class="md-ol">，两项
ok('ol 存在', has(h, '<ol class="md-ol">'))
ok('ol 项数 = 2', (h.match(/<li>/g) || []).length >= 2)
ok('序号原文不再可见', hasNot(h, '1. **押金'))

// 4) 无序列表：2 个 - → <ul class="md-ul">
ok('ul 存在', has(h, '<ul class="md-ul">'))
ok('ul 项数 = 2', (h.match(/<ul class="md-ul"><li>/g) || []).length === 1 && (h.split('<li>').length - 1) === 4)

// 5) 列表续行（3 空格缩进）并入同一 li，而不是另起段落
ok('续行不在 li 外', hasNot(h, '</li><p class="md-p">押金在法律上'))

// 6) 安全：HTML 必须被转义
const evil = '<script>alert(1)</script><img src=x onerror=alert(2)>'
const eh = render(evil)
ok('script 被转义', hasNot(eh, '<script') && has(eh, '&lt;script&gt;'))
ok('img 被转义', hasNot(eh, '<img') && has(eh, '&lt;img'))

// 7) ref 协议标记：解析前抽取、解析后还原
const withRef = '结论：应当返还<ref id="《民法典》#第577条"/>。'
const { text, ids } = extractRefs(withRef)
ok('抽出 ref id', ids.length === 1 && ids[0] === '《民法典》#第577条')
const rh = restoreRefs(render(text), n => `<button class="ref ref-btn" data-ref="${esc(ids[n])}">[1]</button>`)
ok('ref 还原为按钮', has(rh, 'data-ref="《民法典》#第577条"'))
ok('ref 不再包在 p 外', has(rh, '<p class="md-p">结论'))
ok('# 未被当标题', hasNot(rh, '<h1'))

// 8) 行内：乘号不被误吃、代码里不解析
ok('2 * 3 不误判斜体', has(inline('面积 2 * 3 米'), '2 * 3'))
ok('行内代码不解析', has(inline('`**不粗**`'), '<code class="md-code">**不粗**</code>'))
ok('链接只放行 http(s)', has(inline('[a](javascript:alert(1))'), '[a](javascript:alert(1))'))
ok('http 链接可点', has(inline('[官网](https://example.com)'), 'href="https://example.com"'))

// 9) CRLF 归一（旧实现残留裸 \r）
ok('CR 不残留', !render('a\r\nb').includes('\r'))

// 10) 表格 / 代码围栏 / 引用块
ok('表格渲染', has(render('| a | b |\n| --- | --- |\n| 1 | 2 |'), '<table class="md-table">'))
ok('围栏代码转义', has(render('```\nconst a = 1 < 2\n```'), '1 &lt; 2'))
ok('引用块', has(render('> 提示：速办'), '<blockquote class="md-quote">'))

// 11) 纯文本不回归：没有 Markdown 时应只剩 p + br
const plain = render('第一段\n第二段')
ok('普通换行仍是 br', has(plain, '第一段<br>第二段'))

console.log(`[base] ${pass} passed, ${fails.length} failed`)

/* 12) 真实样本回放：logs/traces.jsonl:246（chat 会话，1279 字，含 5 个 ## / 13 处 ** /
      3 个有序列表 / 2 个无序列表 / 1 个引用块）。样本已固化到本目录 fixture。 */
try {
  const { readFileSync } = await import('node:fs')
  const real = readFileSync(new URL('./fixtures/sample-trace-246.md', import.meta.url), 'utf8')
  const { text, ids } = extractRefs(real)
  const h2 = restoreRefs(render(text), n => `<button class="ref ref-btn" data-ref="${esc(ids[n])}">[${n + 1}]</button>`)
  const cnt = (re) => (h2.match(re) || []).length
  ok('真实样本：5 个 h2', cnt(/<h2 class="md-h">/g) === 5, String(cnt(/<h2 class="md-h">/g)))
  ok('真实样本：13 处 strong', cnt(/<strong>/g) === 13, String(cnt(/<strong>/g)))
  ok('真实样本：3 个 ol', cnt(/<ol class="md-ol"/g) === 3)
  ok('真实样本：2 个 ul', cnt(/<ul class="md-ul"/g) === 2)
  ok('真实样本：1 个引用块', cnt(/<blockquote/g) === 1)
  ok('真实样本：标题序列正确', JSON.stringify([...h2.matchAll(/<h2 class="md-h">([^<]*)<\/h2>/g)].map(m => m[1]))
    === JSON.stringify(['结论', '依据与适用', '适用条件与例外', '待确认事实（请补充）', '行动建议']))
  ok('真实样本：无字面 ##', !h2.includes('##'))
  ok('真实样本：无字面 **', !h2.includes('**'))
  ok('真实样本：嵌套列表缩进不破坏 li', !h2.includes('</li><p class="md-p">'))
} catch (e) {
  fails.push('真实样本回放失败: ' + e.message)
}

console.log(`\n[after real sample] ${pass} passed, ${fails.length} failed`)
if (fails.length) { fails.forEach(f => console.log('  FAIL ' + f)); process.exit(1) }

/* 13) ref 标签容错：三种自闭合写法都必须被抽出（旧实现只认 `/ >` 紧凑写法） */
try {
  const cases = [
    ['<ref id="《民法典》#第577条"/>', '紧凑自闭合'],
    ['<ref id="《民法典》#第577条" />', '斜杠前有空格'],
    ['<ref id="《民法典》#第577条">', '漏斜杠'],
    ['<ref  id = "《民法典》#第577条"  />', '多余空格']
  ]
  for (const [tag, name] of cases) {
    const r = extractRefs('甲' + tag + '乙')
    ok(`ref 容错：${name}`, r.ids.length === 1 && r.ids[0] === '《民法典》#第577条', JSON.stringify(r.ids))
  }
} catch (e) {
  fails.push('ref 容错用例异常: ' + e.message)
}

console.log(`\n[after ref tolerance] ${pass} passed, ${fails.length} failed`)
if (fails.length) { fails.forEach(f => console.log('  FAIL ' + f)); process.exit(1) }
