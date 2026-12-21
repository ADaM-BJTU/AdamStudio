/**
 * 前端与 Studio 后端之间的全部约定：后端各接口返回的数据形状（下面的类型）、几个纯展示的换算函数，以及唯一发请求的函数 request。
 * App、features/ 和 stores/ 都从这里取类型和 request，自己不拼 fetch。
 *
 * request 的 path 是 /api/ 之后的路径，由 Studio 后端（env_studio/backend）转给 env_interface。
 * 环境编辑器用到的是：
 *
 *   GET  /api/packages                        → Package[]      所有环境包（题包）
 *   GET  /api/packages/{benchmark}/{task_id}  → Spec           一个题包的 manifest
 *   GET  /api/branches/{benchmark}/{task_id}  → Branch[]       这道题已有的分支
 *   POST /api/compose                         → Composition    校验一组参数，给出差异和可比性
 *   POST /api/branches                        → Branch         创建分支，返回新分支
 *
 * 评测中心（evaluations/*）、题面预览（preview*）、试次轨迹（traces/*）和接入新评测（connections/*）走同一个 request，
 *   返回类型写在各自的功能文件里。
 * adam 助手不在这里：它的对话由 Studio 托管的 OpenCode 服务完成，请求发往 /opencode/api/*（src/api/opencode.ts）。
 *
 * Package 取自 GET /api/packages 的一行，真实形状如下（评测的标识和展示名在这里用 <评测> 代替）：
 *
 *   {"benchmark": "<评测>", "task_id": "cancel-async-tasks", "title": "异步任务取消",
 *    "description": "实现异步任务的并发上限、取消传播和清理等待。", "layers": ["feedback", "initial_state", "interaction"],
 *    "parameter_count": 9, "benchmark_label": "<评测展示名>"}
 *
 * 后端还会返回 layers、parameter_count 等字段；前端只声明了其中几个。
 */
import { workbuddyLabels } from './workbuddyLabels'

/**
 * 一个参数的取值。
 * select 维度是所选选项的 value（字符串或数字），integer / number 维度是数字；
 * boolean 留给声明了布尔类型的维度。
 */
export type Value = string | number | boolean
/**
 * 整组参数，键是维度的 name。
 * 例：分支 cancel-async-tasks-package-v1-queued 的参数是
 * { mode: 'generated', goal: 'cancel', task_count: 8, max_concurrent: 2, cleanup: 'sync' }。
 */
export type Params = Record<string, Value>
/**
 * 草稿里每项改动的来源：手动编辑、助手提议、套用预设。
 * Editor 用下面的 sourceLabels 把它显示成文字。
 */
export type Source = 'manual' | 'ai' | 'preset'
/**
 * 环境包（题包）在目录里的一行，即 GET /api/packages 的一项。
 * benchmark 是评测标识，benchmark_label 是它的展示名，task_id 是题目 ID，title 是题目名（有的评测把题面开头当 title，显示时经过 taskTitle），
 *   description 是一句话说明。
 * keyOf(item) 是它在整个前端里的唯一键。
 */
export type Package = { benchmark: string; benchmark_label: string; task_id: string; title: string; description?: string }
/**
 * 一道题的一个分支：GET /api/branches/{benchmark}/{task_id} 的一项，也是 POST /api/branches 的返回值。
 * branch_id 是分支编号，params 是这个分支的整组参数，created_at 是创建时间。
 * accepted 是验收结果：true 通过，false 未通过；缺失或为 null 表示没有验收记录。
 * 例：
 *   {"branch_id": "cancel-async-tasks-package-v1-queued", "accepted": true,
 *    "created_at": "2026-11-27T02:25:07.647593+00:00",
 *    "params": {"mode": "generated", "goal": "cancel", "task_count": 8, "max_concurrent": 2,
 *               "cleanup": "sync"}}
 * 旧分支的 params 里可能没有后来才加进 manifest 的参数（上面这个分支就没有 suite_v11 等四个参数），载入草稿时由 stores/draftStore 用默认值补齐。
 */
export type Branch = { branch_id: string; params: Params; accepted?: boolean | null; created_at?: string }
/**
 * manifest 里的一个预设：params 是相对 defaults 的改动，label 是名字，question 是这个预设对应的问题（"载入配置"对话框把它显示为小字）。
 * 例：{"id": "queued", "label": "队列积压时取消", "params": {"mode": "generated", "goal": "cancel"}, "question": "排队任务过多时取消，
 *   是否会误启动排队任务？"
 * }。
 */
export type Preset = { id: string; label: string; question?: string; params: Params }
/**
 * 一个可调维度，即 manifest 的 parameters 数组里的一项。
 * 例（题包 cancel-async-tasks）：
 *   {"name": "task_count", "label": "任务总数", "type": "integer", "layer": "initial_state", "default": 8,
 *    "generated_only": true, "effect": "控制并发任务和排队任务的数量。", "min": 3, "max": 32}
 * - name：参数键，请求里的 params 用它；label：维度的名字，显示时还要经过 fieldName；
 * - layer：四层之一（见下面的 layers），决定它排在编辑器的哪一组；
 * - type：控件种类。
 *   select 用 options 做下拉或分段按钮，integer / number 用数字输入框；
 * - default、min、max、step：默认值、取值范围和步长。
 *   min 与 max 都有、且跨度不超过 100000 时编辑器加一个滑块；
 * - generated_only：只在"生成分支"模式下才能改（mode 为 original 时置灰）；
 * - comparable_to_parent：为 false 表示改了它之后，分数与基线不能直接比较；
 * - effect：给读者看的说明。
 *   有的清单在开头用方括号标出变化种类，如 "[变难 · 初始输入登记簿] …"，中间可以用 "[判分联动]" 分出评分上的变化；
 * - options：select 的候选。
 *   value 是实际取值，label 是展示名，description 是说明。
 */
export type Dimension = {
  name: string; label: string; layer: string; effect?: string
  type: 'number' | 'integer' | 'boolean' | 'select' | 'string'
  default: Value; min?: number; max?: number; step?: number; generated_only?: boolean; comparable_to_parent?: boolean
  options?: { value: Value; label: string; description?: string }[]
}
/**
 * 题包的 manifest，GET /api/packages/{benchmark}/{task_id} 的返回。
 * id、title、version、description 是题目的标识、名字、清单版本和说明；defaults 是整组默认参数，parameters 是全部维度，presets 是预设。
 * 例：cancel-async-tasks 的 version 是 '1.0.0'，
 *   defaults 是 { mode: 'original', goal: 'complete', task_count: 8, max_concurrent: 2, cleanup: 'sync'，
 *   以及四个 suite_v 开头的参数 }。
 * 后端返回前会补齐两处：defaults 里缺的维度用它的 default 补上，没有 label 的选项用 value 的字符串补上。
 * 清单里其余的字段（constraints、scoring、runtime 等）前端没有声明。
 */
export type Spec = {
  id: string; title: string; version: string; description: string
  defaults: Params; parameters: Dimension[]; presets: Preset[]
}
/**
 * POST /api/compose 的返回：后端对一组参数的校验结论。
 * params 是补全后的整组参数；changes 是相对基线有改动的参数，
 *   每项带 before、after 和所属的 layer；comparability 是可比性结论：comparable_to_parent 为 false 表示改动的维度里有不能与基线直接比较的，
 *   grading_compatibility 是评分兼容性等级（A 原评分不变，B 需重算期望结果，C 评分规则改变）。
 * 基线：请求里带了 parent_branch_id 就是那个分支的参数，否则是原题默认值。
 * 例：在 cancel-async-tasks 上把 mode 从 original 改成 generated、goal 从 complete 改成 cancel，返回
 *   changes = {"mode": {"before": "original", "after": "generated", "layer": "initial_state"}, "goal": {...}}，
 * goal 的 comparable_to_parent 是 false，所以 comparability =
 * {"comparable_to_parent": false, "breaking_dims": ["goal"], "grading_compatibility": "C"}。
 */
export type Composition = {
  params: Params
  changes: Record<string, { before: Value; after: Value; layer: string }>
  comparability: { comparable_to_parent: boolean; grading_compatibility?: 'A' | 'B' | 'C' }
}
/**
 * 四层参数的界面标题。
 * 键的顺序就是编辑器里分组的顺序，也是 Editor 里四个分组图标 symbols 的顺序。
 */
export const layers: Record<string, string> = {
  initial_state: '初始状态', interaction: '交互条件', feedback: '反馈与评分', agent: 'Agent 配置',
}
/**
 * 参数改动的来源（Source）在界面上的文字。
 * Editor 把它显示成参数名旁边的小标签。
 */
export const sourceLabels = { manual: '手动', preset: '预设', ai: '助手' }

/**
 * 目录和标题栏里显示的题目名。
 * 有的评测把题面开头当作 title，例如 xlsx-recover-data 的 title 有 134 个字符；
 * 超过 90 个字符就改用题目 ID。
 * 空标题也用 ID。
 */
export function taskTitle(title: string, id: string) {
  return title && title.length <= 90 ? title : id
}

/**
 * 维度在界面上的名字，依次取第一个可用的：
 * 1. label 与 name 不同时的 label，例如 task_count 的"任务总数"；
 * 2. effect 以"[变难"或"[正常变化"开头、且 name 在本文件开头导入的对照表里时，取对照表里的中文名，例如 governance_cycle_variant 的"治理会议批次"。
 *    有的评测把参数名原样写在 label 里，直接显示就是一串英文键；
 * 3. effect 开头方括号里"·"后面的那一段，例如 "[变难 · 初始输入登记簿] …" 的"初始输入登记簿"；
 * 4. 都没有时把 name 里的下划线换成空格。
 */
export function fieldName(d: Dimension) {
  if (d.label && d.label !== d.name) return d.label
  // 方括号里"·"后面是这份清单给维度起的名字；去掉结尾的"维度"两个字。
  const tag = d.effect?.match(/^\[[^\]]*?·\s*([^\]]+)\]/)?.[1].replace(/维度$/, '')
  if (/^\[(变难|正常变化)(?:\s*·|\])/.test(d.effect || '') && Object.hasOwn(workbuddyLabels, d.name)) return workbuddyLabels[d.name]
  if (tag) return tag
  return d.name.replaceAll('_', ' ')
}
/**
 * 一个取值在界面上的文字。
 * - 选项的 label 与 value 不同：用 label，例如 mode 的 generated 显示为"生成分支"。
 * - 默认值是字符串 'default' 的维度（这类清单的选项 label 就是 value 本身）：'default' 显示为"原题"；只有两个选项时另一个显示为"启用"；选项更多时用该选项的 description，
 *     例如 governance_cycle_variant 的 q4_nov_freeze_cycle 显示为"切换为 2026 Q4 治理会包（v2.1 当前，资料日期 2026-11-01，
 *     11月冻结与12月复盘窗口）"。
 * - 其余情况原样显示；null 或 undefined 显示为"未设置"。
 */
export function display(d: Dimension, value: Value) {
  if (value == null) return '未设置'
  const option = d.options?.find(o => o.value === value)
  if (option?.label && option.label !== String(value)) return option.label
  if (d.default === 'default' && option) {
    if (value === 'default') return '原题'
    if (d.options?.length === 2) return '启用'
    return option.description || String(value)
  }
  return String(value)
}
/**
 * 环境包在前端的唯一键 `<benchmark>/<task_id>`，两段各自做 URL 编码（斜杠会变成 %2F）。
 * 它既是接口路径里 packages/、branches/、traces/、drafts/ 后面接的那一段，也是浏览器里按题包区分界面状态（上次打开的对话）时键名的一部分。
 * 例：题包 cancel-async-tasks 的键是 <评测>/cancel-async-tasks。
 */
export function keyOf(item: Package) {
  return `${encodeURIComponent(item.benchmark)}/${encodeURIComponent(item.task_id)}`
}
/**
 * 把任何抛出来的值变成可以显示的文字：Error 取 message，其余转成字符串。
 */
export function errorText(e: unknown) { return e instanceof Error ? e.message : String(e) }

/**
 * 唯一的请求函数。
 * path 是 /api/ 之后的路径；不传 data 发 GET，传了 data 就以 JSON 发 POST；signal 用来在组件卸载时取消。
 * 成功时把响应的 JSON 作为 T 返回。
 * 失败时抛 Error，消息取后端放在 detail 里的可读原因，调用方用 errorText 取出来显示。
 * 例：GET packages/ 一个不存在的题包时，后端返回 404 和 {"detail": "未注册的任务包"}，抛出的 Error 的 message 就是"未注册的任务包"。
 */
export async function request<T>(path: string, data?: unknown, signal?: AbortSignal): Promise<T> {
  // 后端要求所有非 GET 请求的 Content-Type 是 application/json。
  const response = await fetch('/api/' + path, {
    signal, ...(data === undefined ? {} : {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
    }),
  })
  // 响应读不出 JSON 时得到 null，与状态码不成功同样按失败处理。
  const result = await response.json().catch(() => null)
  if (!response.ok || result === null) {
    const detail = result?.detail
    // detail 通常是字符串；如果是 FastAPI 默认的列表形状，取第一项的 msg；都没有时用状态码。
    throw new Error(typeof detail === 'string' ? detail : detail?.[0]?.msg || `服务请求失败 (${response.status})`)
  }
  return result
}
