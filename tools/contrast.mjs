/**
 * 对比度验收脚本（提交前检查用，不依赖任何 npm 包）。
 *
 * 为什么需要：两套主题共用同一组语义令牌名，但取值不同，
 * 「浅色全绿」不代表「深色也全绿」。人眼判断不可靠，这里直接算 WCAG 2.2 相对亮度比。
 *
 * 判定（沿用 web/docs/DESIGN-RESEARCH.md §6 的口径）：
 *   - 正文/语义色文字对任一表面 < 4.5   → 记一次失败
 *   - 用于识别控件的边框对输入底色 < 3.0 → 记一次失败
 * 阈值不取整：4.499 就是失败。
 *
 * 用法：node tools/contrast.mjs
 */

// 唯一事实源：与 web/src/styles/tokens.css 逐值对应。
// 加了新令牌必须同步这里，否则脚本会「看不见」它——这是本文件最大的失效风险。
const THEMES = {
  light: {
    label: '泛白纸面 (light)',
    bg: '#faf9f5', deep: '#f3f1ea', panel: '#ffffff', p2: '#f7f5ef', p3: '#eeece4',
    line: '#e7e4da', lineStrong: '#d5d1c4', borderCtl: '#8d8776',
    text: '#1f1e1d', muted: '#605c54', dim: '#6b6659',
    accent: '#b04a2d', accentFill: '#b04a2d', onAccent: '#ffffff',
    ok: '#2f6b47', warn: '#7a5a10', bad: '#a03427', info: '#2b5c8a', focus: '#b04a2d'
  },
  dark: {
    label: '中性炭 (dark)',
    bg: '#1f1e1d', deep: '#191918', panel: '#262625', p2: '#2e2e2c', p3: '#383836',
    line: '#3a3a38', lineStrong: '#4b4b48', borderCtl: '#6e6a61',
    text: '#f2f0ec', muted: '#b3aea4', dim: '#a6a197',
    accent: '#e98c6a', accentFill: '#b85432', onAccent: '#ffffff',
    ok: '#7fb894', warn: '#d8b062', bad: '#e58f84', info: '#8bb4dd', focus: '#e98c6a'
  }
}

function srgb(c) {
  const v = c / 255
  return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
}

function lum(hex) {
  const h = hex.replace('#', '')
  const r = parseInt(h.slice(0, 2), 16)
  const g = parseInt(h.slice(2, 4), 16)
  const b = parseInt(h.slice(4, 6), 16)
  return 0.2126 * srgb(r) + 0.7152 * srgb(g) + 0.0722 * srgb(b)
}

export function ratio(a, b) {
  const la = lum(a)
  const lb = lum(b)
  const hi = Math.max(la, lb)
  const lo = Math.min(la, lb)
  return (hi + 0.05) / (lo + 0.05)
}

const SURFACES = ['bg', 'deep', 'panel', 'p2', 'p3']
// 这些令牌会被当作「正文 / 标签 / 数值」的前景色使用，必须对每个表面都过 4.5
const TEXT_FG = ['text', 'muted', 'dim', 'accent', 'ok', 'warn', 'bad', 'info']

let fails = 0
const failList = []

for (const [key, t] of Object.entries(THEMES)) {
  console.log(`\n=== 主题 ${key} (${t.label}) ===`)
  for (const fg of TEXT_FG) {
    const cells = SURFACES.map(s => {
      const r = ratio(t[fg], t[s])
      const ok = r >= 4.5
      if (!ok) { fails++; failList.push(`${key}.${fg} on ${s} = ${r.toFixed(4)}`) }
      return `${s}=${r.toFixed(2)}${ok ? '' : ' FAIL'}`
    })
    console.log(fg.padEnd(7), cells.join('  '))
  }

  // 控件边框（1.4.11）：用于「识别控件边界」，需对输入区底色 ≥3:1
  const br = ratio(t.borderCtl, t.deep)
  const brOk = br >= 3
  if (!brOk) { fails++; failList.push(`${key}.--border-ctl on deep = ${br.toFixed(4)}`) }
  console.log(`${'控件边框'.padEnd(9)} /deep = ${br.toFixed(4)}${brOk ? '' : ' FAIL'}  (需 >=3.0)`)

  // 主按钮：实心强调底上的文字
  const btn = ratio(t.onAccent, t.accentFill)
  const btnOk = btn >= 4.5
  if (!btnOk) { fails++; failList.push(`${key}.onAccent on accentFill = ${btn.toFixed(4)}`) }
  console.log(`主按钮文字 /accentFill = ${btn.toFixed(4)}${btnOk ? '' : ' FAIL'}`)

  // 焦点圈：必须能从背景里被看见（非文本对比 3:1）
  const fo = ratio(t.focus, t.bg)
  const foOk = fo >= 3
  if (!foOk) { fails++; failList.push(`${key}.focus on bg = ${fo.toFixed(4)}`) }
  console.log(`焦点圈     /bg = ${fo.toFixed(4)}${foOk ? '' : ' FAIL'}  (需 >=3.0)`)
}

console.log('\n--- 结果 ---')
if (!fails) {
  console.log('全部通过：两套主题的正文、语义色、控件边框、按钮与焦点圈均达标')
} else {
  console.log(`不达标 ${fails} 组：`)
  failList.forEach(f => console.log('  ' + f))
}
process.exit(fails ? 1 : 0)
