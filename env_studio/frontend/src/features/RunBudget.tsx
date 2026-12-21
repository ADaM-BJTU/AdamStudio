/**
 * 评测中心里"逐题预算"的显示与调整：预算表（BudgetTable）、预算面板（RunBudget）和时间的格式化（duration）。
 *
 * 数据是计划（evaluation.ts 的 Plan）里的逐题预算 cases[].budget。
 * 只有模型开放预算参数（ModelProfile.budget 不为 null）的运行方式才有：Setup 这时用 POST evaluations/plan 按最宽范围算一份计划交给 RunBudget；BatchResults 在批次有 budget_key 时，
 *   用批次详情画同一张表。
 * 本文件自己不发请求。
 *
 * 每项预算有三个信息：生效值 values、来源 sources、可填范围 limits。
 * 例（某评测的一道题）：
 *
 *   { values: { timeout_sec: 900, output_tokens: 32768, context_window: 131072, reasoning_effort: 'high' },
 *     sources: { timeout_sec: '题目包', output_tokens: '项目配置', context_window: '项目配置',
 *                reasoning_effort: '模型配置' },
 *     limits: { output_tokens: [256, 50000], timeout_sec: [60, 900], context_window: [4096, 250000] } }
 *
 * 用户在面板里改的值叫自定义预算（overrides）。
 * Setup 把它放进请求体的 overrides，后端逐项覆盖默认值并校验范围。
 */
import { useState } from 'react'
import { RotateCcw, SlidersHorizontal } from 'lucide-react'
import { Choice } from './Choice'
import { Sheet } from './EvaluationSheet'
import type { BudgetValues, Plan } from './evaluation'
import './run-budget.css'

/** 四项预算的中文名，键名就是 BudgetValues 的键。
 * 显示哪几列由题目实际有哪几项决定，不固定是四列。
 */
const labels = { timeout_sec: '单题时限', output_tokens: '输出上限', context_window: '上下文窗口', reasoning_effort: '思考强度' }
type Field = keyof BudgetValues
const keys = Object.keys(labels) as Field[]
/**
 * 秒数转成"15 分钟"、"1 分钟 30 秒"这样的文字；不足 1 秒时返回空串，调用处显示"不足 1 秒"。
 */
export function duration(seconds: number) {
  const minutes = Math.floor(seconds / 60), rest = seconds % 60
  return [minutes && `${minutes} 分钟`, rest && `${rest} 秒`].filter(Boolean).join(' ')
}
/** 按字段格式化：时限用 duration，其余按 en-US 加千分位（32768 → '32,768'）；思考强度这类字符串原样显示。 */
function display(key: Field, value: string | number) {
  if (key === 'timeout_sec') return duration(Number(value))
  return value.toLocaleString('en-US')
}

/** 计划里每道原题只留一行：cases 在 both 范围下原题和分支各有一行，而预算按原题算，两行相同。 */
function distinct(plan: Plan) {
  return plan.cases.filter((row, i, all) => all.findIndex(c => c.task === row.task) === i)
}

/** 预算表：每道题一行，有值的预算项各一列；单元格里是生效值和它的来源。
 * 第一道题没有 budget 时不渲染。
 */
export function BudgetTable({ plan }: { plan: Plan }) {
  const rows = distinct(plan)
  if (!rows[0]?.budget) return null
  const columns = keys.filter(k => rows[0].budget?.values[k] != null)
  return <div className="budget-table scroll"><table><thead><tr><th>题目</th>{columns.map(k => <th key={k}>{labels[k]}</th>)}</tr></thead>
    <tbody>{rows.map(row => <tr key={row.task}><th scope="row">{plan.suite.pairs.find(p => p.task === row.task)?.title || row.task}</th>
      {columns.map(k => <td key={k}>{display(k, row.budget!.values[k]!)}<small>{row.budget!.sources[k]}</small></td>)}
    </tr>)}</tbody></table></div>
}

/** defaults 是带逐题预算的计划；overrides 是当前的自定义值；change 在用户点"应用到本批"后收到新的自定义值。 */
type Props = { defaults: Plan; overrides: BudgetValues; change: (next: BudgetValues) => void }
/**
 * 预算面板。
 * 收起时每项显示一行：有自定义值就显示它，并标成 overridden；否则各题的默认值相同时显示默认值，不同时显示"按题目分别设置"。
 * 标题按有没有自定义值切换"自定义预算 / 按题目默认"。
 * 点"查看与调整"打开弹层：上面是各题默认值的预算表，下面是自定义设置。
 * 留空的项继续按题目默认。
 */
export function RunBudget({ defaults, overrides, change }: Props) {
  const [editing, edit] = useState(false)
  // 弹层里的草稿：点"查看与调整"时从 overrides 复制一份，点"应用到本批"才交给 change。
  const [draft, setDraft] = useState<BudgetValues>({})
  const rows = distinct(defaults)
  const columns = keys.filter(k => rows[0].budget?.values[k] != null)
  const custom = Object.keys(overrides).length > 0
  /** 某一项的显示值：values 里有就用它；否则各题默认值相同时显示默认值，不同时显示"按题目分别设置"。 */
  function field(key: Field, values: BudgetValues) {
    if (values[key] != null) return display(key, values[key]!)
    const options = new Set(rows.map(c => c.budget!.values[key]!))
    return options.size === 1 ? display(key, rows[0].budget!.values[key]!) : '按题目分别设置'
  }
  /** 改草稿的一项；传 undefined 表示清空这一项。 */
  function set(key: Field, value?: number | string) {
    const next = { ...draft, [key]: value }
    if (value === undefined) delete next[key]
    setDraft(next)
  }
  // 冲突检查：任何一道题在套上草稿后，上下文窗口不大于输出上限就不允许应用。
  // 后端同样会拒绝（输出上限必须小于上下文窗口），这里提前拦住，省得等到检查计划时才报错。
  const conflict = rows.some(c => {
    const values = { ...c.budget!.values, ...draft }
    return values.context_window != null && values.context_window <= (values.output_tokens ?? 0)
  })
  return <div className="ev-budget">
    <div className="budget-top"><strong>{custom ? '自定义预算' : '按题目默认'}</strong>
      <button className="link" onClick={() => { setDraft(overrides); edit(true) }}><SlidersHorizontal />查看与调整</button></div>
    {columns.map(k => <span key={k}>{labels[k]}<b className={overrides[k] != null ? 'overridden' : ''}>{field(k, overrides)}{k === 'output_tokens' && typeof (overrides[k] ?? defaults.config.output_tokens) === 'number' && ' tokens'}</b></span>)}
    {editing && <Sheet title="题目预算与自定义设置" className="budget-sheet" close={() => edit(false)}>
      <form className="scroll" onSubmit={e => { e.preventDefault(); if (!conflict) { change(draft); edit(false) } }}>
        <div className="budget-body">
          <h3>各题默认值</h3><p>优先使用题目包的设置，缺少时读取原题，再由执行框架、项目和模型配置补齐。</p>
          <BudgetTable plan={defaults} />
          <div className="budget-top"><h3>自定义设置</h3><button type="button" className="link" onClick={() => setDraft({})}><RotateCcw />恢复默认</button></div>
          <p>留空的项目继续按题目默认。填写的值对本批原题和分支同时生效，不能超过任一题目的限制。</p>
          <div className="budget-fields">{columns.map(k => {
            // 思考强度只能从后端给的档位里选（defaults.efforts），外加"按题目默认"（选它等于清空这一项）。
            if (k === 'reasoning_effort') return <div key={k}>{labels[k]}<Choice label={labels[k]} value={draft[k] || 'auto'} change={v => set(k, v === 'auto' ? undefined : v)} options={[{ value: 'auto', label: '按题目默认' }, ...defaults.efforts.map(value => ({ value, label: value }))]} /></div>
            // 数值项的可填范围：所有题目下限里最大的那个，到所有题目上限里最小的那个。
            // 填的值要对每一道题都合法。
            const min = Math.max(...rows.map(c => c.budget!.limits[k]![0])), max = Math.min(...rows.map(c => c.budget!.limits[k]![1]))
            return <label key={k}>{labels[k]}（{k === 'timeout_sec' ? '秒' : 'tokens'}）<input aria-label={labels[k]} type="number" min={min} max={max} step={1} value={draft[k] ?? ''}
              onChange={e => set(k, e.target.value === '' ? undefined : Number(e.target.value))} placeholder={k === 'timeout_sec' ? '按题目默认' : field(k, {})} />
              <small>可填 {min.toLocaleString('en-US')} – {max.toLocaleString('en-US')}</small></label>
          })}</div>
          {conflict && <p className="error" role="alert">上下文窗口必须大于输出上限。</p>}
        </div>
        <div className="eval-actions"><button type="button" className="btn" onClick={() => edit(false)}>取消</button><button className="btn primary" disabled={conflict}>应用到本批</button></div>
      </form>
    </Sheet>}
  </div>
}
