/**
 * 主题（浅 / 深）的本地状态。
 *
 * 为什么默认浅色：这套界面的主场景是「答辩投影 + 白天办公」，
 * 浅色在投影仪上更稳（多数投影仪对深色会失真成一块灰），也更接近
 * 当代 AI 产品的默认外观。深色留给夜间调试。
 *
 * 必须首帧生效，所以 index.html 里有一段同步脚本读同一个 key。
 */
import { ref, watch } from 'vue'

const KEY = 'civilqa_theme'
export const THEMES = [
  { id: 'light', label: '浅色', hint: '温白纸面 · 默认' },
  { id: 'dark', label: '深色', hint: '中性炭 · 夜间' }
]

function read() {
  try {
    const v = localStorage.getItem(KEY)
    if (v === 'light' || v === 'dark') return v
    // 兼容上一版的旧值：mo（墨）曾默认，jian（笺）是浅色
    if (v === 'jian') return 'light'
    if (v === 'mo') return 'dark'
  } catch (e) { /* 隐私模式下 localStorage 可能抛错 */ }
  return 'light'
}

export const theme = ref(read())

export function setTheme(next) {
  theme.value = next === 'dark' ? 'dark' : 'light'
}

export function cycleTheme() {
  setTheme(theme.value === 'light' ? 'dark' : 'light')
}

watch(theme, (v) => {
  const root = document.documentElement
  if (v === 'light') root.removeAttribute('data-theme')
  else root.setAttribute('data-theme', v)
  try { localStorage.setItem(KEY, v) } catch (e) { /* ignore */ }
}, { immediate: true })
