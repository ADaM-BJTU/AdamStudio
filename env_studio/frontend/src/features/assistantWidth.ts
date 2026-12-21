/**
 * 助手面板的宽度：用户拖动面板左边缘的把手定下的像素值，记在浏览器里（localStorage，键 studio:assistant-width）。
 *
 * 宽度不经过 React：把手把它写在外层 .studio 元素的 CSS 变量 --assistant-width 上，样式用这个变量作为面板的宽度。
 * 没有保存过宽度时不写这个变量，面板用样式里的默认宽度。
 * 面板打开时（Assistant.tsx 的 AssistantGrip 挂载时）套用一次保存的宽度：.studio 元素重新挂载后变量会丢。
 */
const KEY = 'studio:assistant-width'
// 最窄 320px；最宽是窗口的 60%，给编辑页留出地方。
const MIN = 320

/** 把一个宽度限制在允许的范围内并取整。例：窗口宽 1440、传入 2000 时返回 864；传入 100 时返回 320。 */
export function clampWidth(value: number): number {
  return Math.round(Math.min(Math.max(value, MIN), Math.max(MIN, window.innerWidth * 0.6)))
}

/** 读出保存的宽度；没有保存过、或者存的不是不小于下限的数字时返回 undefined。 */
export function savedWidth(): number | undefined {
  try {
    const value = Number(localStorage.getItem(KEY))
    return Number.isFinite(value) && value >= MIN ? value : undefined
  } catch { return undefined }
}

/** 保存宽度；传 undefined 表示清除保存的值，回到样式的默认宽度。存不进去（浏览器禁止存储）时忽略。 */
export function saveWidth(value: number | undefined): void {
  try { value ? localStorage.setItem(KEY, String(value)) : localStorage.removeItem(KEY) } catch { /* 只在本次打开的页面里生效。 */ }
}

/** 把宽度写到一个 .studio 元素的 --assistant-width 上；传 undefined 时去掉这个变量。 */
export function applyWidth(studio: HTMLElement, value: number | undefined): void {
  if (value) studio.style.setProperty('--assistant-width', `${value}px`)
  else studio.style.removeProperty('--assistant-width')
}
