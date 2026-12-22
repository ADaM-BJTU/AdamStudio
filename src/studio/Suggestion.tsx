// 参数修改建议：从原生卡片的 patch 和 before 生成对照，交给工作台应用或撤销。
import { useState } from 'react'
import { ArrowRight, Check, ChevronDown, CircleMinus, Undo2 } from 'lucide-react'
import { AnimatePresence, motion } from 'motion/react'
import { display, fieldName, type Dimension, type Params, type Spec, type Value } from './environment'

/** 一条参数修改建议。
 * patch 是要改的参数；before 是建议生成时的草稿值；revision 是那时的草稿版本；status 是处理结果。
 */
export type Proposal = {
  patch: Params
  before: Params
  revision: number
  status?: 'accepted' | 'rejected' | 'undone'
}

/** 卡片和展开动画共用的过渡参数，Decision 也用它。 */
export const glide = { duration: 0.3, ease: [0.22, 0.8, 0.24, 1] as const }

/**
 * 把一个参数值变成卡片上显示的文字。
 * 布尔值显示"开启 / 关闭"；有选项标签的用标签。
 * 有些开关型参数的选项标签只有"原题""启用"，或者干脆就是原始值，单看标签分不清改了什么，这时改用选项的说明文字（去掉开头的"原题 "）。
 * 对没有中文标签的参数，还先查一张按评测写的对照文案表。
 */
function comparisonText(d: Dimension, value: Value) {
  if (d.type === 'boolean') return value ? '开启' : '关闭'
  const label = display(d, value)
  const description = d.options?.find((o) => o.value === value)?.description?.trim()
  // 标签是"原题""启用"或者等于原始值时，说明文字才解释了实际改了什么；去掉说明开头的"原题 "，剩下的是改后的效果。
  if (description && (label === '原题' || label === '启用' || label === String(value))) {
    return description.replace(/^原题\s+/, '') || label
  }
  return label
}

/**
 * 卡片上的一行改动。
 * label 是参数名；from、to 是改动前后的显示文字；warning 为 true 表示这个参数改变了评分口径（Dimension.comparable_to_parent 为 false），
 *   不宜直接和基线比较。
 */
export type ChangeSummary = { label: string; from?: string; to: string; warning?: boolean }

/** 把 Proposal 变成卡片上的几行，patch 里的每个参数一行。 */
export function summarizeChanges(spec: Spec, p: Proposal): ChangeSummary[] {
  return spec.parameters
    .filter((d) => Object.hasOwn(p.patch, d.name))
    .map((d) => ({
      label: fieldName(d),
      from: comparisonText(d, p.before[d.name]),
      to: comparisonText(d, p.patch[d.name]),
      warning: d.comparable_to_parent === false,
    }))
}

/**
 * 渲染几行改动。
 * 原值和新值都很短（合计不超过 12 个字符）时排成"原值 → 新值"一行，否则上下两行。
 */
function Comparisons({ rows }: { rows: ChangeSummary[] }) {
  return rows.map(({ label, from, to, warning }, i) => (
    <div key={i} className="review-field">
      {rows.length > 1 && <strong>{label}</strong>}
      {from != null && from.length + to.length <= 12 ? (
        <div className="compare-strip">
          <span>{from}</span>
          <ArrowRight />
          <b>{to}</b>
        </div>
      ) : (
        <dl className="compare-rows">
          {from != null && (
            <>
              <dt>当前</dt>
              <dd>{from}</dd>
            </>
          )}
          <dt>建议</dt>
          <dd>{to}</dd>
        </dl>
      )}
      {warning && <p className="warning">评分口径改变，不宜直接和基线比较。</p>}
    </div>
  ))
}

/** 用户对一张待处理建议能做的操作：接受、忽略，以及把忽略的建议恢复成待处理。 */
type Action = NonNullable<Proposal['status']> | 'reopen'
/**
 * 参数修改建议的卡片。
 * spec 是题目的参数声明；proposal 是建议；revision 是当前草稿版本，用来判断建议是否过期；
 * resolve 收到处理结果。模型的说明始终留在正文里。
 * 状态有 pending（待处理）、accepted、rejected、undone，以及 stale（建议生成后草稿又改过）。
 * 除 pending 外，卡片默认折叠，点标题展开。
 */
export function Suggestion({
  spec,
  proposal: p,
  revision,
  resolve,
}: {
  spec: Spec
  proposal: Proposal
  revision: number
  resolve: (action: Action) => void
}) {
  const [details, toggle] = useState(false)
  const fields = summarizeChanges(spec, p)
  const stale = !p.status && p.revision !== revision
  const accepted = p.status === 'accepted'
  const status = p.status || (stale ? 'stale' : 'pending')
  const compact = status !== 'pending' && !details
  const title = fields.length === 1 ? fields[0].label : `${fields.length} 项参数调整`
  const breaks = fields.some((f) => f.warning)
  return (
    <div className={`review ${status} ${compact ? 'condensed' : ''}`}>
      <div className="review-head">
        <button className="review-title" disabled={status === 'pending'} aria-expanded={!compact} onClick={() => toggle(!details)}>
          <span className="review-state" key={status}>
            {status === 'pending' ? <span className="signal-dot" /> : accepted ? <Check /> : <CircleMinus />}
          </span>
          <span>
            {compact ? { accepted: '已应用', rejected: '已忽略', undone: '已撤销', stale: '已失效', pending: '' }[status] + ' · ' : ''}
            {title}
          </span>
          {status !== 'pending' && <ChevronDown className="chev" />}
        </button>
        {status === 'pending' && fields.length > 0 && (
          <span className={`review-tag ${breaks ? 'warn' : 'safe'}`}>{breaks ? '评分口径变化' : '评分口径不变'}</span>
        )}
        {/* 撤销只在"接受之后草稿没有再改"时提供（版本正好加一）；恢复只在忽略之后草稿没动时提供。 */}
        {accepted && revision === p.revision + 1 && (
          <button className="review-undo" onClick={() => resolve('undone')}>
            <Undo2 />
            撤销
          </button>
        )}
        {status === 'rejected' && revision === p.revision && (
          <button
            className="review-undo"
            onClick={() => {
              toggle(false)
              resolve('reopen')
            }}
          >
            恢复
          </button>
        )}
      </div>
      {/* 只有待处理的建议才有"忽略"和"应用到草稿"两个按钮；过期的建议只能看提示。 */}
      <AnimatePresence initial={false}>
        {!compact && (
          <motion.div
            key="content"
            className="review-clip"
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: 'auto', opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={glide}
          >
            <Comparisons rows={fields} />
            <details className="technical">
              <summary>
                <ChevronDown />
                参数详情
              </summary>
              <pre>
                <code>{JSON.stringify(p.patch, null, 2)}</code>
              </pre>
            </details>
            {status === 'pending' && (
              <div className="actions">
                <button
                  className="dismiss"
                  onClick={() => {
                    toggle(false)
                    resolve('rejected')
                  }}
                >
                  忽略
                </button>
                <button
                  className="btn primary"
                  onClick={() => {
                    toggle(false)
                    resolve('accepted')
                  }}
                >
                  <Check />
                  应用到草稿
                </button>
              </div>
            )}
            {stale && <p>草稿已更新，请重新提问。</p>}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}
