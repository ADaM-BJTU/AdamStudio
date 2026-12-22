/** 直接读取题包 manifest 的分层参数，所有改动由工作台保存在当前草稿中。 */
import { useEffect, useId, useState } from 'react'
import {
  Bot,
  ChevronDown,
  CircleHelp,
  CodeXml,
  Database,
  ListChecks,
  LockKeyhole,
  LockKeyholeOpen,
  MessagesSquare,
  RotateCcw,
  SlidersHorizontal,
  TrendingUp,
} from 'lucide-react'
import { motion } from 'motion/react'
import { display, fieldName, layers, sourceLabels, type Dimension, type Params, type Spec, type Value } from './environment'
import type { DraftState } from './environment'
import { Choice } from './Choice'

// 四层分组标题旁的图标，顺序与 environment.ts 的 layers 一致：初始状态、交互条件、反馈与评分、Agent 配置。
const symbols = [Database, SlidersHorizontal, MessagesSquare, Bot]
/** draft 是草稿，spec 是 manifest；apply 接收只含被改的那一个参数的对象，例如 { task_count: 16 }。 */
type Props = { draft: DraftState; spec: Spec; apply: (params: Params) => void }

/**
 * integer / number 维度的输入：一个数字输入框，范围合适时再加一个滑块。
 * - step：清单给了就用清单的；integer 默认 1；number 没给时是 'any'（不限步长）。
 *   例：sam-cell-seg 的 mask_iou_threshold 是 0.05；
 * - 滑块只在 min 与 max 都有、且跨度不超过 100000 时出现：task_count 是 3 到 32，有滑块；seed 是 0 到 2147483647，只有输入框；
 * - 拖动滑块期间只更新画面（drag），松手时才调 change，草稿不会跟着每一帧提交；
 * - 数字输入框每敲一下只是本地状态，失焦或按 Enter 时才调 change；清空或不是有限数字时退回原值；
 * - 结果先用 toFixed(10) 取整到 10 位小数，去掉 0.1 + 0.2 这类浮点误差。
 */
function Numeric({ d, value, change }: { d: Dimension; value: number; change: (v: Value) => void }) {
  const [input, set] = useState(String(value))
  // 草稿里的值从别处变了（撤销、载入预设、助手应用）时，输入框里的文字跟着变。
  useEffect(() => set(String(value)), [value])
  const step = d.step || (d.type === 'integer' ? 1 : 'any')
  const slider = d.min != null && d.max != null && d.max > d.min && d.max - d.min <= 100000
  const [drag, setDrag] = useState<number>()
  // 拖动中显示拖动位置的值，平时显示草稿里的值；percent 是滑块填充的比例。
  const shown = drag ?? value
  const percent = slider ? Math.min(100, Math.max(0, ((shown - d.min!) / (d.max! - d.min!)) * 100)) : 0
  return (
    <div className="numeric">
      {slider && (
        <div className="liquid-range">
          <div className="track">
            <div className="fill" style={{ width: `${percent}%` }} />
          </div>
          <div className="axis" aria-hidden="true">
            <span>{d.min}</span>
            <span>{d.max}</span>
          </div>
          <input
            aria-label={`${fieldName(d)} 滑块`}
            type="range"
            min={d.min!}
            max={d.max!}
            step={step}
            value={shown}
            onPointerDown={(e) => {
              e.currentTarget.setPointerCapture(e.pointerId)
              setDrag(value)
            }}
            onPointerUp={(e) => {
              setDrag(undefined)
              change(Number(Number(e.currentTarget.value).toFixed(10)))
            }}
            onPointerCancel={() => setDrag(undefined)}
            onChange={(e) => {
              const v = Number(Number(e.target.value).toFixed(10))
              if (drag === undefined) change(v)
              else setDrag(v)
            }}
          />
        </div>
      )}
      <input
        type="number"
        aria-label={fieldName(d)}
        min={d.min ?? undefined}
        max={d.max ?? undefined}
        step={step}
        value={drag ?? input}
        onChange={(e) => set(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') e.currentTarget.blur()
        }}
        onBlur={() => {
          const v = input.trim() && Number.isFinite(+input) ? +input : value
          set(String(v))
          change(v)
        }}
      />
    </div>
  )
}

/**
 * 一个维度的控件，按 type 分派：boolean 是开关，string 是文本框，其余数值类型交给 Numeric。
 * select 按选项的数量和文字长短决定：
 * - 只有一个选项：没有可选的余地，只显示文字。
 *   例：db-wal-recovery 的 goal；
 * - 不超过 3 个选项、而且每个展示文字都很短（3 个选项时每个不超过 4 个字，否则不超过 7 个字）：分段按钮。
 *   例：mode 的 "原题 / 生成分支"，goal 的"正常完成 / 取消并等待清理"；
 * - 其余用下拉框（Choice）。
 *   例：cleanup 的"同步 / 异步 / 交错多步异步"，第三个有 6 个字，超过了 4 个字的限制。
 * 下拉框的每一项是"短标签 + 一行说明"。
 * 有的选项没有自己的标签，展示文字就是整句说明（见 environment.ts 的 display），这里在全角括号处把它拆开。
 * 例：governance_cycle_variant 的选项显示为"切换为 2026 Q4 治理会包（v2.1 当前，…）"，拆成标签 "2026 Q4 治理会包"和说明"v2.1 当前，资料日期 2026-11-01，
 *   11月冻结与12月复盘窗口"；"原题 2026 Q2 治理会包（…）"拆成 "原题 · 2026 Q2 治理会包"和后面的说明。
 * disabled 只传给下拉框；分段按钮的禁用由外层的 fieldset 负责。
 */
function Control({ d, value, change, disabled }: { d: Dimension; value: Value; change: (v: Value) => void; disabled?: boolean }) {
  // 给分段按钮里滑动的小块一个在本组件内唯一的 layoutId，换选项时它从旧位置滑到新位置。
  const id = useId()
  if (d.type === 'boolean')
    return (
      <button role="switch" aria-checked={!!value} aria-label={fieldName(d)} className="switch" onClick={() => change(!value)}>
        <span />
      </button>
    )
  if (d.type === 'string') return <input aria-label={fieldName(d)} value={String(value)} onChange={(e) => change(e.target.value)} />
  if (d.type !== 'select') return <Numeric d={d} value={Number(value)} change={change} />
  const options = d.options || []
  if (options.length === 1) return <span className="muted">{display(d, value)}</span>
  // 每个选项的展示文字（display 的结果），用来决定用分段按钮还是下拉框。
  const labels = options.map((opt) => display(d, opt.value))
  if (options.length <= 3 && labels.every((v) => v.length <= (options.length === 3 ? 4 : 7))) {
    return (
      <div className="segments" role="group" aria-label={fieldName(d)}>
        {options.map((o, i) => (
          <button key={i} aria-pressed={value === o.value} onClick={() => change(o.value)} title={o.description}>
            {value === o.value && (
              <motion.span className="knob" layoutId={id} transition={{ type: 'spring', stiffness: 520, damping: 37 }} />
            )}
            <span>{labels[i]}</span>
          </button>
        ))}
      </div>
    )
  }
  // 下拉框：Choice 的选项值用选项下标的字符串，change 里再换回真正的选项值。
  const selected = options.findIndex((o) => o.value === value)
  const choices = options.map((o, i) => {
    const label = labels[i],
      description = o.description?.trim()
    // 展示文字就是整句说明时（没有自己的标签，或者标签只是"原题"加一个空格），按"标签（说明）"在全角括号处拆成两项。
    const full = label === description || (label === '原题' && description?.startsWith('原题 '))
    const parts = full && description?.match(/^([^（）]+)（([^（）]+)）$/)
    if (parts) return { value: String(i), label: parts[1].replace(/^切换为\s*/, '').replace(/^原题 /, '原题 · '), detail: parts[2] }
    return { value: String(i), label, detail: description !== label ? description : undefined }
  })
  return (
    <Choice
      label={fieldName(d)}
      disabled={disabled}
      options={choices}
      value={selected < 0 ? '' : String(selected)}
      change={(index) => change(options[Number(index)].value)}
    />
  )
}

/**
 * 把说明文字里的标识符排成代码样式：带下划线或大小写混写的英文标识符，以及反引号包起来的片段（去掉反引号）。
 */
function DetailText({ text }: { text: string }) {
  // 只给标识符加代码样式；方括号之类一律当普通文字，不当成标记来解析。
  return text
    .split(/(\b[a-z]\w*(?:[A-Z]|_)\w+\b|`[^`\n]+`)/)
    .map((part, i) => (i % 2 ? <code key={i}>{part.replace(/^`|`$/g, '')}</code> : part))
}

/**
 * 点参数名旁的问号展开的内容。
 * 三部分：
 * - "当前配置"（禁用时写"分支设置"）：选中选项的 description；没有时显示选项文字，布尔值显示"已开启 / 已关闭"；
 * - "难度提升" / "常规变化" / "参数作用"：effect 去掉开头的方括号标记之后的正文。
 *   以"[变难 …]"开头的叫难度提升，以"[正常变化 …]"开头的叫常规变化，没有标记的叫参数作用。
 *   标记里"·"后面带着名字、而且与参数的显示名不同时，把它作为前缀写在正文前。
 *   例：sdk-status-compatibility-matrix-L4-057 的 nested_markdown_and_semver_catalog 的 effect 是 "[变难 · 初始资产数据] 3 处同步升级初始目录与变更说明资产：…"，
 *     正文显示为"初始资产数据：3 处同步升级…"；
 * - "评分变化"：effect 里"[判分联动]"后面的每一段各一行。
 *   例：workflow-backoffice-L4-002 的 async_query_race_contract 的 effect 末尾是"…严格丢弃过期响应。
 *   [判分联动] 安装 Playwright 乱序竞态探针与确定性 rule 判分项（C）。"。
 * 正文与"当前配置"相同时不重复显示。
 * 最后列出参数名，方便和 manifest 对照。
 */
function ParameterDetails({
  d,
  value,
  description,
  disabled,
}: {
  d: Dimension
  value: Value
  description?: string
  disabled?: boolean
}) {
  const effect = d.effect?.trim() || ''
  const tag = effect.match(/^\[(变难|正常变化)(?:\s*·\s*([^\]]+))?\]\s*/)
  const qualifier = tag?.[2]?.trim()
  const prefix = qualifier && qualifier.replace(/维度$/, '') !== fieldName(d) ? `${qualifier}：` : ''
  const [change, ...grading] = effect.slice(tag?.[0].length || 0).split('[判分联动]')
  const harder = tag?.[1] === '变难'
  const current = description?.trim() || (typeof value === 'boolean' ? (value ? '已开启' : '已关闭') : display(d, value))
  return (
    <div className="details">
      <dl>
        <div>
          <dt>
            <SlidersHorizontal />
            {disabled ? '分支设置' : '当前配置'}
          </dt>
          <dd>
            <DetailText text={current} />
          </dd>
        </div>
        {change.trim() && change.trim() !== current && (
          <div>
            <dt>
              {harder ? <TrendingUp /> : <CircleHelp />}
              {harder ? '难度提升' : tag ? '常规变化' : '参数作用'}
            </dt>
            <dd>
              <DetailText text={prefix + change.trim()} />
            </dd>
          </div>
        )}
        {grading.map(
          (text, i) =>
            text.trim() && (
              <div key={i}>
                <dt>
                  <ListChecks />
                  评分变化
                </dt>
                <dd>
                  <DetailText text={text.trim()} />
                </dd>
              </div>
            ),
        )}
      </dl>
      <div className="field-key">
        <CodeXml />
        参数名<code>{d.name}</code>
      </div>
    </div>
  )
}

/**
 * 参数列表里的一行：名字（带"参数说明"的问号）、来源标签、控件、锁按钮，以及展开后的说明。
 * - source：这个参数相对基线有改动时它的来源（manual / preset / ai）。
 *   点来源标签把它恢复成基线的值 draft.base[key]，改回基线值之后标签自然消失；锁定的参数不能恢复；
 * - locked：锁定的参数不能手动改，助手也不能改（发给助手的请求里带着锁定项）。
 *   点锁按钮切换；
 * - disabled：mode 为 original（原题模式）时，generated_only 的参数和名字以 suite_v 开头的参数不能改，提示"需要先切换为生成分支"。
 *   例：cancel-async-tasks 的 task_count 和 suite_v11；
 * - summary：有的清单把选项的说明当作名字下面的摘要，只在 label 与 name 相同时显示。
 */
function Field({ d, draft, apply }: Omit<Props, 'spec'> & { d: Dimension }) {
  const [more, toggle] = useState(false)
  const key = d.name,
    value = draft.params[key],
    source = draft.sources[key]
  const locked = draft.locked.includes(key)
  const disabled = draft.params.mode === 'original' && (d.generated_only || key.startsWith('suite_v'))
  // 选中选项的说明：参数说明里的"当前配置"，以及（label 与 name 相同时）名字下面的摘要。
  const description = d.options?.find((o) => o.value === value)?.description
  const summary = d.label === key && description
  return (
    <div className={`field ${source || ''}`}>
      {/* 来源同时是这一行的样式类名，标签按来源着色。 */}
      <div className="field-line">
        <div className="field-info">
          <div className="field-title">
            <div className="field-label">
              <strong title={key}>{fieldName(d)}</strong>
              <button
                className="icon help"
                title={`参数说明 · ${key}`}
                aria-label={`${fieldName(d)}参数说明`}
                aria-expanded={more}
                onClick={() => toggle(!more)}
              >
                <CircleHelp />
              </button>
            </div>
            {source && (
              <button
                className={`badge ${source}`}
                disabled={locked}
                title={`恢复原值：${display(d, draft.base[key])}`}
                onClick={() => apply({ [key]: draft.base[key] })}
              >
                <RotateCcw />
                {sourceLabels[source]}
              </button>
            )}
          </div>
          {summary && (
            <div className={'fold field-summary' + (more ? '' : ' open')} inert={more}>
              <div>
                <button title={summary} className="summary" onClick={() => toggle(true)}>
                  {summary}
                </button>
              </div>
            </div>
          )}
        </div>
        <div className="field-value">
          {/* fieldset 把里面的控件整体禁用；title 说明禁用的原因，或者显示当前值。
          右边的锁按钮在 fieldset 外面，所以始终可以点。 */}
          <fieldset disabled={locked || disabled} title={disabled ? '需要先切换为生成分支' : display(d, value)}>
            <Control d={d} value={value} disabled={locked || disabled} change={(v) => apply({ [key]: v })} />
          </fieldset>
          <button
            className={`icon lock ${locked ? 'on' : ''}`}
            title={locked ? '解除锁定' : '锁定，防止手动或助手修改'}
            aria-pressed={locked}
            onClick={() => draft.toggleLock(key)}
          >
            {locked ? <LockKeyhole /> : <LockKeyholeOpen />}
          </button>
        </div>
      </div>
      <div className={'fold ' + (more ? 'open' : '')} inert={!more}>
        <div>
          {disabled && <p>切换到生成分支后可编辑</p>}
          <ParameterDetails {...{ d, value, description, disabled }} />
        </div>
      </div>
    </div>
  )
}

/**
 * 整个编辑器：按 layers 的顺序（初始状态、交互条件、反馈与评分、Agent 配置）把 spec.parameters 分组，每组是一个可以折叠的区块，没有维度的层不显示。
 * manifest 里一个参数都没有时只显示一句提示。
 * 折叠状态 collapsed 是本地 state，换题包时 Workspace 整个重挂，所以恢复成默认的全部展开。
 * mode 为 original 而又有 generated_only 参数时，顶上提示先切换到"生成分支"。
 */
export function Editor({ spec, draft, apply }: Props) {
  const [collapsed, set] = useState<string[]>([])
  if (!spec.parameters.length) return <p className="empty">这个包没有可调参数，可以预览原题或创建基线分支。</p>
  return (
    <>
      {draft.params.mode === 'original' && spec.parameters.some((d) => d.generated_only) && (
        <div className="hint">选择「生成分支」模式后，可调整下方的分支条件。</div>
      )}
      {Object.entries(layers).map(([id, title], i) => {
        // 这一层在 manifest 里的维度；一个都没有就不画这一组。
        const fields = spec.parameters.filter((d) => d.layer === id)
        if (!fields.length) return null
        // collapsed 里有的层是收起的；图标按层的顺序取 symbols 里对应的那个。
        const open = !collapsed.includes(id),
          Icon = symbols[i]
        return (
          <section className="layer" data-layer={id} key={id}>
            <button
              aria-expanded={open}
              className="layer-title"
              onClick={() => set(open ? [...collapsed, id] : collapsed.filter((l) => l !== id))}
            >
              <span className="layer-icon">
                <Icon />
              </span>
              {title}
              <small>{fields.length}</small>
              <ChevronDown className="chev" />
            </button>
            <div className={'fold ' + (open ? 'open' : '')} inert={!open}>
              <div>
                <div className="card">
                  {fields.map((d) => (
                    <Field key={d.name} d={d} draft={draft} apply={apply} />
                  ))}
                </div>
              </div>
            </div>
          </section>
        )
      })}
    </>
  )
}
