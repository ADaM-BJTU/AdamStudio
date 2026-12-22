/**
 * 计划卡：按对话里成功写入的计划画时间线，当前步骤下面列最近三次工具调用。
 * 例：写下「下载源码：进行中」→ 三次命令 → 更新为「下载源码：完成」，三次命令仍归在下载这一步。
 * 未完成的计划跨轮置顶，做完或取消后收回写下它的那一轮。
 */
import { useState } from 'react'
import { Check, ChevronDown, LockKeyhole } from 'lucide-react'
import { StepFold } from './ToolViews'
// 静态场景只传计划卡实际读取的工具信息。
type ToolPart = { id: string; name: string; state: { status: string }; elapsed?: number }

export type Todo = { content: string; status: string }
type Step = Todo & { preview: ToolPart[]; started?: number; elapsed?: number }

/** 例：「下载源码：网络不稳，改用镜像」分成标题和记录。「检查 http://…」里的冒号属于网址。 */
function split(content: string): [string, string?] {
  const match = /^(.+?)[：:](?!\/)(.+)$/.exec(content)
  return match ? [match[1], match[2]] : [content]
}

/** 分支从主线弯到命令圆点，再接回下一步。每行高 26，首尾各用半行转弯。 */
function Preview({ parts, next, label }: { parts: ToolPart[]; next: boolean; label: (part: ToolPart) => string }) {
  const height = parts.length * 26
  const path = `M9 0 C9 6 21 6 21 13 V${height - 13}` + (next ? ` C21 ${height - 6} 9 ${height - 6} 9 ${height}` : '')
  return (
    <div className="plan-detail">
      <svg className="plan-path" aria-hidden="true" width="30" height={height}>
        <path d={path} />
        <path className="plan-tracer" d={path} pathLength="100" />
      </svg>
      <ul className="plan-branch">
        {parts.map((part) => {
          const status = part.state.status,
            ms = part.elapsed,
            text = label(part)
          return (
            <li key={part.id} data-status={status} title={text}>
              <i />
              <span>{text}</span>
              <small>
                {status === 'streaming' || status === 'pending' || status === 'running'
                  ? '进行中'
                  : status === 'error'
                    ? '失败'
                    : ms != null
                      ? `${(ms / 1000).toFixed(1)} 秒`
                      : '完成'}
              </small>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

export function PlanCard({
  todos,
  waiting,
  label,
  pinned,
}: {
  todos: Step[]
  waiting: boolean
  label: (part: ToolPart) => string
  pinned?: boolean
}) {
  const [expanded, setExpanded] = useState(false),
    [folded, setFolded] = useState(false)
  const [review, setReview] = useState<string>()
  const done = todos.filter((t) => t.status === 'completed').length
  const active = todos.find((t) => t.status === 'in_progress')
  const current = active ?? todos.find((t) => t.status === 'pending')
  const stuck = active?.preview.at(-1)?.state.status === 'error'
  const status = done === todos.length ? 'completed' : !current ? 'inactive' : waiting ? 'waiting' : stuck ? 'stuck' : 'running'
  const state = status === 'waiting' ? '等你确认' : status === 'stuck' ? '遇到问题' : '进行中'
  // 当前步骤前后各保留两步。只折叠窗口外的行，切换时保持当前分支挂载。
  const at = current ? todos.indexOf(current) : 0
  const first = pinned && !expanded ? Math.max(at - 2, 0) : 0
  const end = pinned && !expanded ? Math.min(at + 3, todos.length) : todos.length
  const open = pinned ? !folded : expanded
  return (
    <section className="plan" data-status={status} data-pinned={pinned || undefined} aria-label="工作计划">
      <button
        className="plan-head"
        aria-expanded={open}
        onClick={() => (pinned ? setFolded((v) => !v) : setExpanded((v) => !v))}
        title={open ? '收起计划' : '展开计划'}
      >
        <b>计划</b>
        <span className="plan-track" aria-hidden="true">
          <i style={{ transform: `scaleX(${done / todos.length})` }} />
        </span>
        <span className="plan-count">
          {done} / {todos.length} 步
        </span>
        {pinned && current && (
          <span className="plan-now" aria-hidden={open}>
            {split(current.content)[0]}
          </span>
        )}
        <ChevronDown />
      </button>
      <StepFold open={open}>
        <ol className="plan-line">
          {todos.map((t, i) => {
            const [title, note] = split(t.content)
            const id = `${i}:${title}`
            const running = t === active,
              next = i + 1 < end
            const canReview = !running && !!t.preview.length
            const show = running || review === id
            const row = (
              <>
                <i className="plan-dot">{t.status === 'completed' ? <Check /> : running && waiting ? <LockKeyhole /> : null}</i>
                <span className="plan-text">
                  {title}
                  {note && <span className="plan-note">：{note}</span>}
                </span>
                {running && <small className="plan-state">{state}</small>}
                {canReview && (
                  <small className="plan-time">
                    {t.elapsed && `${Math.max(1, Math.round(t.elapsed / 1000))} 秒`}
                    <ChevronDown />
                  </small>
                )}
              </>
            )
            return (
              <li key={id} value={i + 1} className="step-fold" inert={i < first || i >= end}>
                <div>
                  <div
                    className="plan-step"
                    role={running ? 'status' : undefined}
                    data-status={t.status}
                    data-first={i === first || undefined}
                    data-next={next || (show && !!t.preview.length) || undefined}
                  >
                    {canReview ? (
                      <button
                        className="plan-row"
                        aria-expanded={show}
                        onClick={() => setReview(show ? undefined : id)}
                        title={show ? '收起操作' : '查看最近的操作'}
                      >
                        {row}
                      </button>
                    ) : (
                      <div className="plan-row">{row}</div>
                    )}
                    {!!t.preview.length && (
                      <StepFold open={show}>
                        <Preview parts={t.preview} next={next} label={label} />
                      </StepFold>
                    )}
                  </div>
                </div>
              </li>
            )
          })}
        </ol>
        {pinned && (expanded || first > 0 || end < todos.length) && (
          <button type="button" className="plan-more" aria-expanded={expanded} onClick={() => setExpanded((v) => !v)}>
            {expanded ? '只看当前进度' : `查看全部 ${todos.length} 步`}
          </button>
        )}
      </StepFold>
    </section>
  )
}
