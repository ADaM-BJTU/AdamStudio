// Studio 环境接口里供题包、编辑器和参数建议共用的类型与显示函数。
export type Value = string | number | boolean
export type Params = Record<string, Value>
export type Package = { benchmark: string; benchmark_label: string; task_id: string; title: string; description?: string }
export type Preset = { id: string; label: string; question?: string; params: Params }
export type Dimension = {
  name: string
  label: string
  layer: string
  effect?: string
  type: 'number' | 'integer' | 'boolean' | 'select' | 'string'
  default: Value
  min?: number
  max?: number
  step?: number
  generated_only?: boolean
  comparable_to_parent?: boolean
  options?: { value: Value; label: string; description?: string }[]
}
export type Spec = {
  id: string
  title: string
  version: string
  description: string
  defaults: Params
  parameters: Dimension[]
  presets: Preset[]
}
export const layers: Record<string, string> = {
  initial_state: '初始状态',
  interaction: '交互条件',
  feedback: '反馈与评分',
  agent: 'Agent 配置',
}
export const sourceLabels = { manual: '手动', preset: '预设', ai: '助手' }
export function taskTitle(title: string, id: string) {
  return title && title.length <= 90 ? title : id
}
export function fieldName(d: Dimension) {
  if (d.label && d.label !== d.name) return d.label
  // 方括号里"·"后面是这份清单给维度起的名字；去掉结尾的"维度"两个字。
  const tag = d.effect?.match(/^\[[^\]]*?·\s*([^\]]+)\]/)?.[1].replace(/维度$/, '')
  if (tag) return tag
  return d.name.replaceAll('_', ' ')
}

export function display(d: Dimension, value: Value) {
  if (value == null) return '未设置'
  const option = d.options?.find((o) => o.value === value)
  if (option?.label && option.label !== String(value)) return option.label
  if (d.default === 'default' && option) {
    if (value === 'default') return '原题'
    if (d.options?.length === 2) return '启用'
    return option.description || String(value)
  }
  return String(value)
}
export function keyOf(item: Package) {
  return `${encodeURIComponent(item.benchmark)}/${encodeURIComponent(item.task_id)}`
}
export type DraftState = {
  params: Params
  base: Params
  locked: string[]
  sources: Record<string, keyof typeof sourceLabels>
  toggleLock: (key: string) => void
}
