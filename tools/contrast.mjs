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

import { readFileSync } from 'node:fs'

const source = readFileSync(new URL('../web/src/styles/tokens.css', import.meta.url), 'utf8')
const names = {
  bg: 'bg', deep: 'bg-deep', panel: 'panel', p2: 'panel-2', p3: 'panel-3',
  text: 'text', muted: 'muted', dim: 'dim', accent: 'accent', accentFill: 'accent-fill',
  onAccent: 'on-accent', accentHi: 'accent-hi', selected: 'accent-soft', onSelected: 'accent-on-soft',
  borderCtl: 'border-ctl', ok: 'ok', warn: 'warn', bad: 'bad', info: 'info', focus: 'focus-ring'
}
function readTheme(mode) {
  const block = source.match(new RegExp('color-scheme:\\s*' + mode + ';([^}]+)'))?.[1]
  if (!block) throw new Error('Missing theme ' + mode)
  const tokens = Object.fromEntries([...block.matchAll(/--([\w-]+)\s*:\s*([^;]+);/g)].map(m => [m[1], m[2].trim()]))
  return Object.fromEntries(Object.entries(names).map(([key, name]) => {
    const ref = tokens[name]?.match(/^var\(--([\w-]+)\)$/)?.[1]
    const value = ref ? tokens[ref] : tokens[name]
    if (!/^#[a-f\d]{6}$/i.test(value || '')) throw new Error(mode + ' invalid ' + name)
    return [key, value]
  }))
}
const THEMES = { light: { ...readTheme('light'), label: '浅色' }, dark: { ...readTheme('dark'), label: '深色' } }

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

  // 同时核对导航选中态和悬停态，避免仅在默认白底上达标。
  function check(fg, bg, minimum) {
    const r = ratio(t[fg], t[bg])
    if (r < minimum) {
      fails++
      failList.push(`${key}.${fg} on ${bg} = ${r.toFixed(4)}`)
    }
    return r
  }
  for (const fg of ['borderCtl', 'focus']) {
    const values = [...SURFACES, 'selected'].map(s => check(fg, s, 3))
    console.log(`${fg} 最低 = ${Math.min(...values).toFixed(4)}`)
  }
  for (const bg of ['accentFill', 'accentHi']) {
    console.log(`主按钮文字 /${bg} = ${check('onAccent', bg, 4.5).toFixed(4)}`)
  }
  for (const fg of ['onSelected', 'accent', 'text']) {
    console.log(`${fg} /selected = ${check(fg, 'selected', 4.5).toFixed(4)}`)
  }
}

console.log('\n--- 结果 ---')
if (!fails) {
  console.log('全部通过：两套主题的正文、语义色、控件边框、按钮、选中态与焦点圈均达标')
} else {
  console.log(`不达标 ${fails} 组：`)
  failList.forEach(f => console.log('  ' + f))
}
process.exit(fails ? 1 : 0)
