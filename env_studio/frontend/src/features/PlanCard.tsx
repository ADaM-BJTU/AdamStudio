/**
 * 计划卡：模型用 todowrite 维护的工作计划（接入评测这类步骤多的任务），按时间线的样子画出来，外观照设计稿 agent-steps。
 *
 * 主线是计划里的每一步，前面标着第几步：已完成的灰色、带对勾；进行中的一步高亮、旁边转圈；还没开始的是灰色空心圈。
 * 进行中的一步下面挂着一条小分支：它开始之后到此刻的工具调用（最近的最多三次）。
 * 哪一步失败了一眼看得出，卡点多半就在这里（例：克隆超时之后跟着的线路探测）；停在权限确认卡上时，这一步的状态写"等你确认"。
 *
 * 两处摆放：计划还在进行就钉在对话区上方（pinned，Assistant 把它放进对话区外面的 .plan-dock），压缩后也能看见；
 * 计划已经完成或取消，卡片放回写下它的那一轮的末尾。
 * 做完了几步只写在标题的进度条和"几 / 几步"里，列表里不再另起一行重复它。
 * 列表默认只列当前这一步（连它的小分支）和接下来的两步；"还有 N 步"点开看全部（连做完的）。
 * 钉在上方时点标题能整个收起，只留一行：进度条、几步、当前这一步的短标题；再点展开。
 * 收回对话里之后点标题是展开或收起全部步骤；全部做完又收起时，整张卡只有标题这一行。
 *
 * 数据全在对话里：planOf 从各轮的工具调用里找最近一次 todowrite，Studio 不另存一份。
 */
import { useState } from 'react'
import { Check, ChevronDown } from 'lucide-react'
import { StepFold } from './ToolViews'
import { durationOf, type ToolPart, type Turn } from './conversation'

/** 计划里的一步，形状同服务里 todowrite 的参数。 */
export type Todo = { content: string; status: string }

/** 最近一次写下的计划：todos 是全部步骤，tools 是这次写入之后到此刻的工具调用（不含 todowrite 自己）。 */
export type Plan = { turn: Turn; todos: Todo[]; tools: ToolPart[] }

export function planOf(turns: Turn[]): Plan | undefined {
  let plan: Plan | undefined
  // 按先后走过全部工具调用：遇到 todowrite 就换成这份新计划，之后的工具调用都算在它下面（跨轮也算，例：后台命令结束后的那一轮）。
  for (const turn of turns) {
    for (const part of turn.answers.flatMap(a => a.content ?? [])) {
      if (part.type !== 'tool') continue
      if (part.name !== 'todowrite') {
        plan?.tools.push(part)
        continue
      }
      // 流式参数里可能暂时只有空数组。只有写入成功才替换旧计划，成功写入 [] 表示清空。
      if (part.state.status !== 'completed') continue
      const todos = part.state.input?.todos ?? part.state.metadata?.todos
      if (Array.isArray(todos)) plan = todos.length ? { turn, todos, tools: [] } : undefined
    }
  }
  return plan
}

/** 计划还没做完：还有进行中或没开始的步骤。 */
export const planOpen = (plan: Plan) => plan.todos.some(t => t.status === 'in_progress' || t.status === 'pending')

/** 收起时最多露出几行没做完的步骤：当前这一步和接下来的两步。 */
const UPCOMING = 3

/**
 * 一步的文字分成标题和它后面的记录。
 * 标题是动词加对象的短标题；冒号后面是卡住时写下的半句话，解决后改成一句过去的记录（规则见 .opencode/agents/studio.md 的"计划"）。
 * 例：'下载源码：网络不稳，改走清华镜像' 分成 '下载源码' 和 '网络不稳，改走清华镜像'；'验收' 没有记录。
 * 冒号后面紧跟斜杠的不算（例：'检查 http://…' 里的冒号是网址的一部分）。
 */
function split(content: string): [string, string?] {
  const match = /^(.+?)[：:](?!\/)(.+)$/.exec(content)
  return match ? [match[1], match[2]] : [content]
}

export function PlanCard({ todos, tools, waiting, label, pinned }: {
  todos: Todo[]; tools: ToolPart[]; waiting: boolean
  /** 一次工具调用在小分支里的一句话（例："执行命令 · git clone …"）。 */
  label: (part: ToolPart) => string
  /** 为真时钉在对话区上方（不随消息滚动）。 */
  pinned?: boolean
}) {
  // expanded：全部步骤都列出来（连做完的）。folded：钉在对话上方时整个收起，只留标题一行。
  const [expanded, setExpanded] = useState(false), [folded, setFolded] = useState(false)
  const done = todos.filter(t => t.status === 'completed').length
  const last = tools.at(-1)
  const stuck = last?.state.status === 'error'
  const status = done === todos.length && done > 0 ? 'completed'
    : !todos.some(t => t.status === 'in_progress' || t.status === 'pending') ? 'inactive'
    : waiting ? 'waiting' : stuck ? 'stuck' : 'running'
  const state = status === 'waiting' ? '等你确认' : status === 'stuck' ? '遇到问题' : '进行中'
  const rest = todos.map((t, i) => ({ t, i })).filter(({ t }) => t.status !== 'completed')
  const upcoming = new Set(rest.slice(0, UPCOMING).map(({ i }) => i))
  // 收起成一行时标题里写着当前这一步：进行中的那一步，没有就是下一件要做的。
  const current = todos.find(t => t.status === 'in_progress') ?? rest[0]?.t
  // 钉在上方时点标题是整个收起或展开；收回对话里之后点标题是展开或收起全部步骤。
  const open = pinned ? !folded : expanded
  return <section className="plan" data-status={status} data-pinned={pinned || undefined} aria-label="工作计划">
    <button className="plan-head" aria-expanded={open} onClick={() => pinned ? setFolded(v => !v) : setExpanded(v => !v)}
      title={pinned ? (folded ? '展开计划' : '收起计划') : undefined}>
      <b>计划</b>
      <span className="plan-track" aria-hidden="true"><i style={{ transform: `scaleX(${todos.length ? done / todos.length : 0})` }} /></span>
      <span className="plan-count">{done} / {todos.length} 步</span>
      {pinned && current && <span className="plan-now" aria-hidden={open}>{current.content}</span>}
      <ChevronDown />
    </button>
    <StepFold open={open && todos.length > 0}>
      <ol className="plan-line">
        {todos.map((t, i) => {
          const [title, note] = split(t.content)
          // 置顶时只折叠额外的行，已经显示的三步保持挂载，避免切换列表时整块跳动。
          return <li key={i} className="step-fold" inert={!!pinned && !expanded && !upcoming.has(i)}>
            <div><div className="plan-step" data-status={t.status}>
              <i className="plan-dot">{t.status === 'completed' && <Check />}</i>
              <span className="plan-text"><b className="plan-num">{i + 1}</b>{title}{note && <span className="plan-note">：{note}</span>}</span>
              {t.status === 'in_progress' && <small className="plan-state">{state}</small>}
              {t.status === 'in_progress' && !!tools.length && <ul className="plan-branch">
                {tools.slice(-3).map(part => {
                  const status = part.state.status, ms = durationOf(part), text = label(part)
                  return <li key={part.id} data-status={status} title={text}><i /><span>{text}</span>
                    <small>{status === 'streaming' || status === 'pending' || status === 'running' ? '进行中' : status === 'error' ? '失败' : ms != null ? `${(ms / 1000).toFixed(1)} 秒` : '完成'}</small></li>
                })}
              </ul>}
            </div></div>
          </li>
        })}
        {/* 展开之后钉在上方时退回"当前这一步加接下来两步"，收回对话里后收成标题一行，所以两处的按钮不一样。 */}
        {(!pinned || expanded || rest.length > UPCOMING) && <li className="plan-more">
          <button type="button" aria-expanded={open && expanded} onClick={() => setExpanded(v => !v)}>
            {!pinned ? '收起' : expanded ? '只看剩下的' : `还有 ${rest.length - UPCOMING} 步`}
          </button>
        </li>}
      </ol>
    </StepFold>
  </section>
}
