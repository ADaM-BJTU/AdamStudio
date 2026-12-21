import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { ArrowUpRight, BookOpen, ChartNoAxesColumn, ChevronDown, ChevronsDownUp, ChevronsUpDown, FileText, GitBranch, Globe, ListChecks, Search, SlidersHorizontal, X } from 'lucide-react'
import { RunLink } from './Decision'
import { briefOf, toolNames } from './activity'
import { durationOf, outcomeLabel, type Block, type ToolPart } from './conversation'
import { rawResultOf, renderedBatchId, renderSpecialTool, ShellStep, StepFold, timeLabel } from './ToolViews'
import './activity.css'

type Run = { id: string; benchmark: string }
const sources = new Set(['read', 'webfetch', 'exa_web_fetch_exa'])
const searches = new Set(['grep', 'glob', 'list', 'websearch', 'exa_web_search_exa'])
const label = (part: ToolPart) => toolNames[part.name] ?? part.name
const running = (part: ToolPart) => ['streaming', 'pending', 'running'].includes(part.state.status)
const seconds = (ms: number) => `${(ms / 1000).toFixed(1)}s`

/** 连续读取合成一行；遇到推理、写入或错误就断开，不把不同阶段的同名文件混在一起。 */
function groupReads(parts: ToolPart[]) {
  const groups: ToolPart[][] = []
  for (const part of parts) {
    const prev = groups.at(-1)
    if (prev && sources.has(part.name) && prev[0].name === part.name && part.state.status === 'completed' && prev[0].state.status === 'completed') prev.push(part)
    else groups.push([part])
  }
  return groups
}

function Sources({ parts }: { parts: ToolPart[] }) {
  const [all, expand] = useState(false)
  const [selected, select] = useState(parts[0].id)
  const [open, toggle] = useState(false)
  const source = parts.find(p => p.id === selected) ?? parts[0]
  function pick(part: ToolPart) {
    toggle(!open || selected !== part.id)
    select(part.id)
  }
  return <li className="path-step">
    <button className="path-line" aria-expanded={open} onClick={() => toggle(!open)}>
      {parts[0].name === 'read' ? `读取了 ${parts.length} 个文件` : `查看了 ${parts.length} 次网页`}
    </button>
    <div className="path-files">
      {parts.slice(0, all ? undefined : 4).map(part => {
        const path = briefOf(part), web = part.name !== 'read'
        const name = web ? path.replace(/^https?:\/\//, '').split('/')[0] : path.split('/').at(-1)
        return <button key={part.id} title={path} aria-expanded={open && selected === part.id} onClick={() => pick(part)}>
          {web ? <Globe /> : <FileText />}<span>{name || label(part)}</span>
        </button>
      })}
      {parts.length > 4 && <button className="path-more" aria-expanded={all} onClick={() => expand(!all)}>{all ? '收起' : `+${parts.length - 4} 个`}</button>}
    </div>
    <StepFold open={open}><pre className="path-output">{briefOf(source)}{'\n'}{rawResultOf(source)}</pre></StepFold>
  </li>
}

function Thought({ text, live, only }: { text: string; live?: boolean; only: boolean }) {
  // 第一段推理可以直接阅读；后续新增的思考只追加标题，不改变前面段落的开合。
  const [initiallyOpen] = useState(only)
  const body = useRef<HTMLParagraphElement>(null)
  const follow = useRef(true)
  useLayoutEffect(() => {
    const el = body.current
    if (live && follow.current && el) el.scrollTop = el.scrollHeight
  }, [live, text])
  return <li className="path-step" data-live={live || undefined} data-only={only || undefined}>
    <details className="reasoning" open={initiallyOpen} onToggle={e => {
      const el = body.current
      if (e.currentTarget.open && live && follow.current && el) el.scrollTop = el.scrollHeight
    }}>
      <summary><span className="think-label">{live ? '思考中' : '思考过程'}</span><ChevronDown className="chev" /></summary>
      <p ref={body} onScroll={({ currentTarget: el }) => {
        follow.current = el.scrollHeight - el.clientHeight - el.scrollTop <= 4
      }}>{text}</p>
    </details>
  </li>
}

function PathStep({ parts, childStates }: { parts: ToolPart[]; childStates: Record<string, string> }) {
  const part = parts[0], { name, state } = part
  const child = name === 'subagent' && childStates[String(state.metadata?.sessionID)]
  const live = running(part) || child === 'pending' || child === 'running'
  const failed = state.status === 'error' || child === 'failed'
  const [open, toggle] = useState(false)
  if (sources.has(name) && state.status === 'completed') return <Sources parts={parts} />
  const output = rawResultOf(part), target = briefOf(part)
  const Mark = failed ? X : searches.has(name) ? Search : null
  return <li className="path-step" data-live={live || undefined} data-failed={failed || undefined} data-branch={name === 'subagent' || failed || undefined}>
    {Mark && <i className="path-mark"><Mark /></i>}
    {name === 'shell' ? <ShellStep command={target} description={typeof state.input?.description === 'string' ? state.input.description : undefined}
      state={timeLabel(part)} running={live} error={failed} output={output} autoShowError={false} /> : <>
      <button className="path-line" disabled={!output && !target} aria-expanded={output || target ? open : undefined} onClick={() => toggle(!open)}>
        <span>{live && '正在'}{label(part)}</span><span title={target}>{target}</span>
        <small>{child ? outcomeLabel(child) : timeLabel(part)}</small>
      </button>
      <StepFold open={open}><pre className="path-output">{[target, output].filter(Boolean).join('\n')}</pre></StepFold>
    </>}
  </li>
}

function ToolIcon({ part }: { part: ToolPart }) {
  const Icon = part.name === 'adam_get_task' ? FileText : part.name.includes('branch') ? GitBranch : part.name.includes('list') ? ListChecks
    : part.name.includes('results') || part.name.includes('trajectory') || part.name.includes('evaluation') ? ChartNoAxesColumn : SlidersHorizontal
  return <i className="run-icon"><Icon /></i>
}

/** 插件也会以正常返回的 JSON 报告业务错误，不能把它误标为已完成。 */
function problem(part: ToolPart) {
  if (part.state.status === 'error') return rawResultOf(part) || '工具执行失败'
  if (part.state.status !== 'completed') return ''
  try {
    const data = JSON.parse(rawResultOf(part))
    return data?.status === 'error' ? String(data.message || '操作失败') : ''
  } catch { return '' }
}

/** 能解释的结果先展示摘要，完整工具返回值放入详情。 */
function StepDetail({ part }: { part: ToolPart }) {
  const raw = rawResultOf(part), target = briefOf(part)
  let summary = '', output = raw
  try {
    const data = JSON.parse(raw)
    const first = [data?.title, data?.message, data?.summary].find(value => typeof value === 'string')
    if (first) summary = first
    else if (Array.isArray(data?.parameters)) summary = `${data.parameters.length} 项参数，${data.locked?.length ?? 0} 项已锁定`
    else if (Array.isArray(data?.suites)) summary = `可选题集 ${data.suites.length} 个`
    else if (Array.isArray(data?.harnesses)) summary = `可用执行框架 ${data.harnesses.length} 个`
    else if (typeof data?.total === 'number') summary = `共 ${data.total} 条记录`
    else if (data && typeof data === 'object') {
      const list = Object.values(data).find(Array.isArray)
      if (list) summary = `共 ${list.length} 项`
    }
    output = JSON.stringify(data, null, 2)
  } catch { /* 普通文字直接展示。 */ }
  if (!raw) return null
  if (!summary && !/^[{\[]/.test(raw.trim())) return <p>{raw}</p>
  return <>
    {summary && <p>{summary}</p>}
    <details><summary>查看调用详情</summary><pre>{[target, output].filter(Boolean).join('\n')}</pre></details>
  </>
}

/** 默认只展开最新结果。用户点过某一步后，这一步的开合由用户决定。 */
function StudioStep({ part, error, stopped, latest, children }: {
  part: ToolPart; error: string; stopped: boolean; latest: boolean; children?: ReactNode
}) {
  const [manual, toggle] = useState<boolean>()
  const open = manual ?? latest
  const live = !stopped && running(part)
  const started = (part.time ?? part.state.time)?.created
  const [now, tick] = useState(Date.now)
  useEffect(() => {
    if (!live || !started) return
    const timer = setInterval(() => tick(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [live, started])
  const input = part.state.input
  const target = input?.task_id ?? input?.batch ?? input?.benchmark
  const title = typeof target === 'string' && !part.state.metadata?.studio ? `${label(part)} · ${target}` : label(part)
  const status = error ? '失败' : stopped && running(part) ? '已停止'
    : live && started ? `${Math.max(0, Math.floor((now - started) / 1000))}s` : timeLabel(part)
  const result = error ? <p className="run-error">{error}</p> : children ?? (part.state.status === 'completed' && rawResultOf(part)
    ? renderSpecialTool(part) ?? <StepDetail part={part} /> : null)
  return <div className="run-step" data-failed={!!error || undefined} data-live={live || undefined}>
    <button className="run-step-head" type="button" disabled={!result} aria-expanded={result ? open : undefined} onClick={() => toggle(!open)}>
      <ToolIcon part={part} /><span title={title}>{title}</span><small>{status}</small>{result && <ChevronDown className="chev" />}
    </button>
    {result && <StepFold open={open}><div className="run-result">{result}</div></StepFold>}
  </div>
}

/** 按调用顺序追加结果。只有调用本身失败时，它所在的那一行才标红。 */
function StudioRun({ parts, active, pending, actionID, stopped, runs, children }: {
  runs: Run[]
  parts: ToolPart[]; active: boolean; pending: boolean; actionID?: string; stopped: boolean; children: ReactNode
}) {
  const [open, toggle] = useState(true)
  const errors = parts.map(problem)
  // 下一步还在执行、没有结果时，先保留上一张卡，避免中间闪过一段空白。
  let latest = parts.length - 1
  while (latest >= 0) {
    const part = parts[latest]
    if (errors[latest] || part.id === actionID || (part.state.status === 'completed' && rawResultOf(part))) break
    latest--
  }
  const failed = errors.filter(Boolean).length
  const state = stopped ? 'stopped' : pending ? 'waiting' : active ? 'running' : failed ? 'failed' : 'done'
  const shown = new Set(parts.map(renderedBatchId))
  const total = parts.reduce((sum, part) => sum + (durationOf(part) ?? 0), 0)
  return <section className="studio-run" data-state={state} aria-label="Studio 操作">
    <button className="run-heading" type="button" aria-expanded={open} onClick={() => toggle(!open)}>
      <img src="/adam-assistant.svg" width="23" height="23" alt="" />
      <span>Adam Studio</span>
      <b className="run-badge">{stopped ? '已停止' : pending ? '待确认' : active ? '执行中' : failed ? `${failed} 项失败` : '已完成'}</b>
      {open ? <ChevronsDownUp /> : <ChevronsUpDown />}
    </button>
    <StepFold open={open}>
      <div className="run-content">
        {parts.map((part, i) => <StudioStep key={part.id} part={part} error={errors[i]} stopped={stopped} latest={i === latest}>
          {part.id === actionID ? children : undefined}
        </StudioStep>)}
        {runs.filter(run => !shown.has(run.id)).map(run => <RunLink key={run.id} id={run.id} benchmark={run.benchmark} />)}
        {parts.length > 1 && <div className="run-footer">共 {parts.length} 次调用{total > 0 && ` · 合计 ${seconds(total)}`}</div>}
      </div>
    </StepFold>
  </section>
}

/** 一轮只有一条普通路径、一张 Studio 运行卡。例：读文件、查参数、改参数，确认按钮直接出现在卡片底部。 */
export function TurnActivity({ blocks, childStates, active, stopped, failed, pending, actionID, showGuide, runs, children }: {
  runs: Run[]
  blocks: Block[]; childStates: Record<string, string>; active: boolean; stopped: boolean; failed: boolean
  pending: boolean; actionID?: string; showGuide: () => void; children: ReactNode
}) {
  const studio: ToolPart[] = [], path: ReactNode[] = []
  let guide = false, count = 0, errors = 0, live = false
  for (const block of blocks) {
    if (block.kind === 'reasoning') {
      live ||= !!block.live
      path.push(<Thought key={'thought-' + block.id} text={block.text} live={block.live} only={blocks.length === 1} />)
      continue
    }
    const regular = block.parts.filter(part => {
      if (!part.name.startsWith('adam_')) return true
      if (part.name === 'adam_show_guide' && part.state.status === 'completed') guide = true
      else studio.push(part)
      return false
    })
    for (const parts of groupReads(regular)) {
      count += parts.length
      const part = parts[0]
      if (part.state.status === 'error' || childStates[String(part.state.metadata?.sessionID)] === 'failed') errors++
      live ||= running(part) || ['pending', 'running'].includes(childStates[String(part.state.metadata?.sessionID)])
      path.push(<PathStep key={part.id} parts={parts} childStates={childStates} />)
    }
  }
  // 普通步骤默认展开，首张 Studio 卡出现时收起。后续调用只增加数量，不再改变 open，保留用户手动展开的状态。
  const working = !stopped && !failed && (active || live || studio.some(running))
  const summary = stopped ? '已停止' : failed ? '执行中断' : count || path.length > 1 ? '执行过程' : '思考过程'
  return <>
    {!!path.length && <details className="turn-activity" open={!studio.length}>
      <summary><ChevronDown className="chev" /><span>{summary}</span>
        {!!count && <small>{count} 步操作</small>}
        {working && !pending && <small className="path-running">{live && !count ? '思考中' : '进行中'}</small>}
        {!!errors && <small className="error">{errors} 步失败</small>}
      </summary>
      <ol className="activity-log">{path}</ol>
    </details>}
    {!!studio.length ? <StudioRun parts={studio} active={working} runs={runs} stopped={stopped} pending={pending} actionID={actionID}>{children}</StudioRun> : children}
    {guide && <button className="guide-card" onClick={showGuide} aria-haspopup="dialog"><BookOpen /><span><b>助手能力一览</b><small>查看示例问法和执行效果</small></span><ArrowUpRight /></button>}
  </>
}
