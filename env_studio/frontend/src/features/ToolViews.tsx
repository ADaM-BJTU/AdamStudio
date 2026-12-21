/**
 * 助手对话里的专用工具视图：把原本只摊出原始 JSON 的工具结果渲染成纸面编辑风格的可视化卡片，同时保留 "{ }" 按钮按需展开原始数据。
 *
 * 覆盖三类组件，由 TurnActivity.tsx 与 Assistant.tsx 的 SystemNote 调用：
 * - ShellStep：shell 命令与后台命令结束通知（双段轻纸面卡片，上段命令与状态，下段可折叠暖底输出与悬浮复制按钮）；
 * - renderSpecialTool：adam_get_results（批次成绩表 + 斜纹进度条 + 评测中心直达）、adam_get_trajectory（可点击轨迹调用链）、
 *   adam_list_runs（批次历史简表）、adam_list_benchmarks（已接入评测清单）、adam_list_branches（分支列表）；
 * - renderedBatchId：确认成绩卡已经提供批次入口，避免再画重复的链接。
 *
 * 所有解析都容错：工具还在运行、出错、返回纯提示（如 {message}）或结构不匹配时返回 null，由调用方退回通用步骤行。
 */
import { useState, type ReactNode } from 'react'
import { ArrowRight, Check, ChevronDown, Copy, LoaderCircle, Terminal } from 'lucide-react'
import { showRuns } from '../stores/workspace'
import { durationOf, type ToolPart } from './conversation'

/** 把工具输出文字按 JSON 解析成对象；不是合法 JSON 对象时返回 undefined。 */
function parseJson(raw: string): Record<string, unknown> | undefined {
  const text = raw.trim()
  if (!text.startsWith('{')) return undefined
  try {
    const data = JSON.parse(text)
    return data && typeof data === 'object' && !Array.isArray(data) ? data as Record<string, unknown> : undefined
  } catch { return undefined }
}

/** 一次工具调用的原始输出全文（供解析与 "{ }" 抽屉使用；过长时截断给抽屉显示）。 */
export function rawResultOf(part: ToolPart): string {
  return part.state.error
    ? String((part.state.error as { message?: string }).message ?? part.state.error)
    : (part.state.content ?? []).map(c => c.text).join('\n')
}

/** 用时文本：例 1420ms 显示 "1.4s"，仍在执行时显示 "进行中"。 */
function timeLabel(part: ToolPart): string {
  const status = part.state.status
  if (status === 'streaming' || status === 'pending' || status === 'running') return '进行中'
  if (status === 'error') return '失败'
  const ms = durationOf(part)
  return ms != null ? `${(ms / 1000).toFixed(1)}s` : '完成'
}

/** 复制一段文字到剪贴板，并在按钮上短暂显示"已复制"。 */
function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)
  function copy() {
    void navigator.clipboard?.writeText(text).then(() => {
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1400)
    }).catch(() => {})
  }
  return <button type="button" className="shell-copy" onClick={copy} title="复制输出">
    {copied ? <><Check />已复制</> : <><Copy />复制</>}
  </button>
}

/** 去掉命令开头常见的 "cd <路径> && " 前缀，让标题行直接露出真正执行的命令。 */
function stripCd(command: string): string {
  return command.trim().replace(/^cd\s+(?:"[^"]+"|'[^']+'|\S+)\s*&&\s*/, '')
}

/** 按命令首词给出简洁的中文动作标签，避免所有 shell 调用都生硬地堆一整串原始命令。 */
function shellAction(cmd: string): string {
  const first = cmd.trim().split(/\s+/)[0]?.replace(/^.*\//, '') ?? ''
  if (first === 'grep' || first === 'rg' || first === 'ag') return '搜索代码'
  if (first === 'find' || first === 'fd' || first === 'ls' || first === 'tree') return '查找文件'
  if (first === 'cat' || first === 'head' || first === 'tail' || first === 'sed' || first === 'wc') return '查看内容'
  if (first === 'git') return 'Git'
  if (first === 'pytest' || first === 'vitest' || first === 'jest') return '运行测试'
  if (first === 'npm' || first === 'pnpm' || first === 'yarn' || first === 'bun' || first === 'tsc' || first === 'vite') return '执行脚本'
  if (first === 'python' || first === 'python3' || first === 'node') return '运行脚本'
  return '执行命令'
}

/** 识别 grep -n / rg -n 风格的 "行号:内容" 或 "文件:行号:内容" 输出，解析成结构化代码行而不是裸文本。 */
type MatchLine = { file?: string; line: string; code: string }
function parseMatchLines(output: string): MatchLine[] | null {
  const rawLines = output.split('\n').filter(l => l.trim().length > 0)
  if (rawLines.length === 0 || rawLines.length > 80) return null
  const parsed: MatchLine[] = []
  for (const line of rawLines) {
    // 形式一：257:   description: ...
    const simple = /^\s*(\d+)[:\-](.*)$/.exec(line)
    if (simple) { parsed.push({ line: simple[1], code: simple[2] }); continue }
    // 形式二：path/to/file.ts:257:   code...
    const withFile = /^([^:\s][^:]*):(\d+)[:\-](.*)$/.exec(line)
    if (withFile) { parsed.push({ file: withFile[1], line: withFile[2], code: withFile[3] }); continue }
    return null
  }
  return parsed
}

/** 容器保持挂载以便反向过渡；长输出只在第一次展开后渲染。 */
export function StepFold({ open, children }: { open: boolean; children: ReactNode }) {
  const [mounted, setMounted] = useState(open)
  if (open && !mounted) setMounted(true)
  return <div className="step-fold" inert={!open}><div>{mounted && children}</div></div>
}

/**
 * Shell 命令卡片（工具调用的 shell 和后台命令结束的 SystemNote 共用）：
 * - 标题栏优先显示模型写的中文说明（description），没有时按命令类型给出中文动作名 + 去掉 cd 前缀的精简命令；
 * - 正常完成只显示简洁耗时，不写误导性的"通过"；默认收起成功输出，出错时自动展开；
 * - 展开后顶部带完整命令条（可一键复制），输出若为 grep/rg 的行号匹配结果则自动渲染为带行号列的代码清单。
 */
export function ShellStep({ command, description, state, running, error, output, label, autoShowError = true }: {
  command: string; description?: string; state: string; running?: boolean; error?: boolean; output: string; label?: string; autoShowError?: boolean
}) {
  const trimmed = output.trim()
  const cleanCmd = stripCd(command)
  const title = label || description?.trim() || shellAction(cleanCmd)
  // 后台通知直接展示错误，时间线内的命令只标记失败，由用户决定是否展开。
  const [expanded, setOpen] = useState<boolean>()
  const open = expanded ?? Boolean(autoShowError && error && trimmed)
  const clipped = trimmed.length > 3000 ? trimmed.slice(0, 3000) + '\n…' : trimmed
  const matches = trimmed && !error ? parseMatchLines(clipped) : null
  const hasDetail = Boolean(trimmed || cleanCmd !== command.trim() || command.length > 56)

  return <div className="shell-card" data-status={error ? 'error' : running ? 'running' : 'ok'}>
    <button type="button" className="shell-head" disabled={!hasDetail} aria-expanded={hasDetail ? open : undefined} onClick={() => setOpen(!open)}>
      <span className="shell-icon">{running ? <LoaderCircle className="spin" /> : <Terminal />}</span>
      <span className="shell-title">{title}</span>
      {!open && <code className="shell-cmd">{cleanCmd || 'shell'}</code>}
      <span className="shell-meta">
        {(error || running) && <span className={`s-dot ${error ? 'fail' : 'run'}`} />}
        {state && <span>{state}</span>}
        {hasDetail && <ChevronDown className="shell-chev" />}
      </span>
    </button>
    {hasDetail && <StepFold open={open}><div className="shell-drawer">
      <div className="shell-cmd-full">
        <code>$ {command}</code>
        <CopyButton text={trimmed || command} />
      </div>
      {trimmed && (matches ? <div className="shell-matches">
        {matches.map((m, idx) => <div key={idx} className="shell-match-row">
          {m.file && <span className="m-file" title={m.file}>{m.file}</span>}
          <span className="m-num">{m.line}</span>
          <code className="m-code">{m.code}</code>
        </div>)}
      </div> : <div className="shell-out"><pre>{clipped}</pre></div>)}
    </div></StepFold>}
  </div>
}

/** 批次成绩里的一条试次（与后端 assistant/agent.py 的 _trial 对齐）。 */
type TrialRow = { trial: number; reward: number | null; passed: boolean | null; steps?: number; tool_calls?: number; timeout?: boolean; error?: string }
/** 批次成绩里的一道题（与后端 assistant/agent.py 的 summary().cases 对齐）。 */
type CaseRow = { index: number; task: string; kind: string; status: string; status_label?: string; branch?: string; reason?: string; results: TrialRow[] }
/** 批次成绩主体（与后端 assistant/agent.py 的 summary() 对齐）。 */
type ResultsPayload = {
  id: string; benchmark: string; name?: string; state: string; state_label?: string
  harness?: string; model?: string; scope?: string
  total: number; done: number; passed: number; scored: number; timeouts?: number
  cases: CaseRow[]
}

/** 一道题的综合得分药丸样式与展示文案：全通过为 full，部分通过为 partial，全失败为 zero，未出成绩为 pending。 */
function caseScore(row: CaseRow): { tone: 'full' | 'partial' | 'zero' | 'pending'; label: string; issue?: string; passedAll: boolean } {
  const scored = row.results.filter(r => r.passed !== null && r.passed !== undefined)
  const timeout = row.results.find(r => r.timeout)
  const err = row.results.find(r => r.error)
  const issue = timeout ? `试次 #${timeout.trial + 1} 超时` : err ? `试次 #${err.trial + 1} 出错` : row.reason || undefined
  if (!scored.length) {
    return { tone: 'pending', label: row.status_label || row.status || '等待中', issue, passedAll: false }
  }
  const passed = scored.filter(r => r.passed === true).length
  const rewards = scored.map(r => r.reward).filter((v): v is number => typeof v === 'number')
  const avg = rewards.length ? rewards.reduce((a, b) => a + b, 0) / rewards.length : passed / scored.length
  const label = rewards.length ? avg.toFixed(2) : `${passed}/${scored.length}`
  if (passed === scored.length) return { tone: 'full', label, issue, passedAll: true }
  if (passed > 0) return { tone: 'partial', label, issue, passedAll: false }
  return { tone: 'zero', label, issue, passedAll: false }
}

/**
 * adam_get_results 专属卡片：批次成绩表 + Studio 同款斜纹进度条 + 评测中心直达按钮。
 * 超过 6 道题默认折叠其余题目，支持按"未通过"快速筛选，右上角 "{ }" 查看原始 JSON。
 */
function ResultsCard({ data, raw }: { data: ResultsPayload; raw: string }) {
  const [filter, setFilter] = useState<'all' | 'fail'>('all')
  const [expanded, setExpanded] = useState(false)
  const [showJson, setShowJson] = useState(false)
  const rate = data.scored > 0 ? Math.round((data.passed / data.scored) * 100) : null
  const passPct = data.total > 0 ? Math.min(100, (data.passed / data.total) * 100) : 0
  const failCount = Math.max(0, data.scored - data.passed)
  const failPct = data.total > 0 ? Math.min(100 - passPct, (failCount / data.total) * 100) : 0
  const enriched = data.cases.map(row => ({ row, info: caseScore(row) }))
  const failedRows = enriched.filter(item => !item.info.passedAll)
  const visible = filter === 'fail' ? failedRows : enriched
  const shown = expanded ? visible : visible.slice(0, 6)
  const meta = [data.harness, data.model].filter(Boolean).join(' · ')
  const live = data.state === 'running' || data.state === 'stopping'

  return <div className="tool-card score-card">
    <div className="tool-card-head">
      <span className={`s-dot ${live ? 'run' : failCount === 0 && data.scored > 0 ? 'ok' : 'warn'}`} />
      <span className="tool-card-title">{data.name || '批次成绩'}</span>
      <code className="tool-card-id">{data.id}</code>
      <button type="button" className="tool-json-btn" aria-pressed={showJson} onClick={() => setShowJson(v => !v)} title="查看原始 JSON">{'{ }'}</button>
    </div>

    <div className="score-hero">
      <span className="score-big">{rate !== null ? `${rate}%` : (data.state_label || '进行中')}</span>
      <div className="score-meter-wrap">
        <span className="hatched-meter" aria-hidden="true">
          <i className="fill-pass" style={{ width: `${passPct}%` }} />
          <i className="fill-fail" style={{ width: `${failPct}%` }} />
        </span>
        <div className="score-sub">
          <span>通过 {data.passed} / {data.scored} 次{data.total > data.scored ? `（共 ${data.total} 次）` : ''}{data.timeouts ? ` · 超时 ${data.timeouts}` : ''}</span>
          {meta && <span className="score-meta">{meta}</span>}
        </div>
      </div>
    </div>

    {failedRows.length > 0 && enriched.length > 1 && <div className="score-filters">
      <button type="button" className={`chip-filter ${filter === 'all' ? 'active' : ''}`} onClick={() => setFilter('all')}>全部 {enriched.length} 题</button>
      <button type="button" className={`chip-filter ${filter === 'fail' ? 'active' : ''}`} onClick={() => setFilter('fail')}>未通过 {failedRows.length} 题</button>
    </div>}

    {!!shown.length && <div className="score-rows">
      {shown.map(({ row, info }) => <div key={`${row.index}-${row.task}`} className="score-row" data-tone={info.tone}>
        <span className={`s-dot ${info.tone === 'full' ? 'ok' : info.tone === 'zero' ? 'fail' : info.tone === 'partial' ? 'warn' : 'run'}`} />
        <span className="score-task">
          <span className="score-task-name">{row.task}{data.scope === 'both' && <em>{row.kind === 'branch' ? '分支' : '原题'}</em>}</span>
          {info.issue && <small>{info.issue}</small>}
        </span>
        <span className={`ev-pill ${info.tone}`}>{info.label}</span>
      </div>)}
      {visible.length > 6 && <button type="button" className="score-more" onClick={() => setExpanded(v => !v)}>
        {expanded ? '收起题目列表' : `展开其余 ${visible.length - 6} 道题`}
      </button>}
    </div>}

    {showJson && <pre className="tool-raw-json">{raw.length > 2400 ? raw.slice(0, 2400) + '\n…' : raw}</pre>}

    <button type="button" className="score-foot" onClick={() => showRuns(data.id)}>
      <span>在评测中心打开完整批次</span>
      <ArrowRight />
    </button>
  </div>
}

/** adam_get_trajectory 专属卡片：可点击的工具调用链丝带或工具频次分布。 */
function TrajectoryCard({ data, raw }: { data: Record<string, unknown>; raw: string }) {
  const tools = Array.isArray(data.tools) ? data.tools.filter((t): t is string => typeof t === 'string') : []
  const countsObj = data.tool_counts && typeof data.tool_counts === 'object' && !Array.isArray(data.tool_counts)
    ? data.tool_counts as Record<string, unknown> : undefined
  const [picked, setPicked] = useState<number>(() => Math.max(0, tools.length - 1))
  const [showJson, setShowJson] = useState(false)
  const task = typeof data.task === 'string' ? data.task : typeof data.trial === 'string' ? data.trial : '试次轨迹'
  const trialNum = typeof data.trial === 'number' ? `#${data.trial + 1}` : ''
  const passed = data.passed === true ? '通过' : data.passed === false ? '未通过' : ''
  const reward = typeof data.reward === 'number' ? data.reward.toFixed(2) : ''
  const steps = typeof data.steps === 'number' ? `${data.steps} 步` : ''
  const calls = typeof data.tool_calls === 'number' ? `${data.tool_calls} 次调用` : typeof data.call_count === 'number' ? `${data.call_count} 次调用` : tools.length ? `${tools.length} 次调用` : ''

  // 把连续重复的同名工具压缩成 "read ×3"，避免几十步轨迹拉爆卡片高度；保留展开看前 16 个节点。
  const compressed: { name: string; count: number; start: number }[] = []
  for (let i = 0; i < tools.length; i++) {
    const prev = compressed.at(-1)
    if (prev && prev.name === tools[i]) prev.count++
    else compressed.push({ name: tools[i], count: 1, start: i })
  }
  const counts = countsObj
    ? Object.entries(countsObj).filter(([, v]) => typeof v === 'number').map(([k, v]) => [k, v as number] as const).sort((a, b) => b[1] - a[1])
    : []
  const maxCount = counts[0]?.[1] || 1

  return <div className="traj-strip">
    <div className="traj-top">
      <span className={`s-dot ${data.passed === true ? 'ok' : data.passed === false ? 'fail' : 'warn'}`} />
      <b>轨迹</b>
      <span className="traj-name">{task}{trialNum ? ` · ${trialNum}` : ''}</span>
      <span className="traj-meta">{[steps, calls, reward ? `得分 ${reward}` : passed].filter(Boolean).join(' · ')}</span>
      <button type="button" className="tool-json-btn" aria-pressed={showJson} onClick={() => setShowJson(v => !v)}>{'{ }'}</button>
    </div>

    {!!compressed.length && <>
      <div className="traj-chain">
        {compressed.slice(0, 18).map((node, idx) => <span key={`${node.start}-${node.name}`} className="traj-item">
          {idx > 0 && <span className="traj-sep">→</span>}
          <button type="button" className={`traj-node ${picked === idx ? 'active' : ''}`} onClick={() => setPicked(idx)}>
            {node.name}{node.count > 1 ? ` ×${node.count}` : ''}
          </button>
        </span>)}
        {compressed.length > 18 && <span className="traj-sep">… +{compressed.length - 18}</span>}
      </div>
      {compressed[picked] && <div className="traj-note">
        第 {compressed[picked].start + 1}{compressed[picked].count > 1 ? `–${compressed[picked].start + compressed[picked].count}` : ''} 次调用：<code>{compressed[picked].name}</code>
      </div>}
    </>}

    {!compressed.length && !!counts.length && <div className="traj-bars">
      {counts.slice(0, 6).map(([name, count]) => <div key={name} className="traj-bar-row">
        <code>{name}</code>
        <span className="traj-bar-track"><i style={{ width: `${(count / maxCount) * 100}%` }} /></span>
        <span>{count}</span>
      </div>)}
    </div>}

    {showJson && <pre className="tool-raw-json">{raw.length > 2400 ? raw.slice(0, 2400) + '\n…' : raw}</pre>}
  </div>
}

/** adam_list_runs 专属卡片：最近的评测批次列表，点任意一行直接跳去评测中心看详情。 */
function RunsListCard({ runs, raw }: { runs: Record<string, unknown>[]; raw: string }) {
  const [showJson, setShowJson] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const shown = expanded ? runs : runs.slice(0, 5)
  return <div className="tool-card list-card">
    <div className="tool-card-head">
      <span className="tool-card-title">评测批次记录</span>
      <span className="tool-card-id">共 {runs.length} 批</span>
      <button type="button" className="tool-json-btn" aria-pressed={showJson} onClick={() => setShowJson(v => !v)}>{'{ }'}</button>
    </div>
    <div className="mini-list">
      {shown.map(run => {
        const id = String(run.id ?? '')
        const state = String(run.state ?? '')
        const passed = Number(run.passed ?? 0), scored = Number(run.scored ?? 0), total = Number(run.total ?? 0)
        const live = state === 'running' || state === 'stopping'
        return <button key={id} type="button" className="mini-row" onClick={() => id && showRuns(id)}>
          <span className={`s-dot ${live ? 'run' : scored > 0 && passed === scored ? 'ok' : scored > 0 ? 'warn' : 'idle'}`} />
          <span className="mini-main">
            <b>{String(run.name || id)}</b>
            <small>{[run.harness, run.model, run.state_label].filter(Boolean).map(String).join(' · ')}</small>
          </span>
          <span className="mini-stat">{scored > 0 ? `${passed}/${scored}` : `0/${total}`}</span>
          <ArrowRight className="mini-arrow" />
        </button>
      })}
      {runs.length > 5 && <button type="button" className="score-more" onClick={() => setExpanded(v => !v)}>
        {expanded ? '收起' : `查看其余 ${runs.length - 5} 批`}
      </button>}
    </div>
    {showJson && <pre className="tool-raw-json">{raw.length > 2400 ? raw.slice(0, 2400) + '\n…' : raw}</pre>}
  </div>
}

/** adam_list_benchmarks 专属卡片：项目里已接入的评测概览。 */
function BenchmarksCard({ rows, raw }: { rows: Record<string, unknown>[]; raw: string }) {
  const [showJson, setShowJson] = useState(false)
  return <div className="tool-card list-card">
    <div className="tool-card-head">
      <span className="tool-card-title">已接入评测</span>
      <span className="tool-card-id">{rows.length} 个</span>
      <button type="button" className="tool-json-btn" aria-pressed={showJson} onClick={() => setShowJson(v => !v)}>{'{ }'}</button>
    </div>
    <div className="mini-list">
      {rows.map(b => {
        const harnesses = Array.isArray(b.harnesses) ? b.harnesses.map(String).join('、') : ''
        return <div key={String(b.benchmark)} className="mini-row static">
          <span className={`s-dot ${b.runnable ? 'ok' : 'idle'}`} />
          <span className="mini-main">
            <b>{String(b.label || b.benchmark)}</b>
            <small>{[b.benchmark, harnesses].filter(Boolean).map(String).join(' · ')}</small>
          </span>
          <span className="mini-stat">{String(b.tasks ?? 0)} 题</span>
        </div>
      })}
    </div>
    {showJson && <pre className="tool-raw-json">{raw.length > 2400 ? raw.slice(0, 2400) + '\n…' : raw}</pre>}
  </div>
}

/** adam_list_branches 专属卡片：一道题的历史分支清单。 */
function BranchesCard({ branches, total, raw }: { branches: Record<string, unknown>[]; total: number; raw: string }) {
  const [showJson, setShowJson] = useState(false)
  return <div className="tool-card list-card">
    <div className="tool-card-head">
      <span className="tool-card-title">题目分支</span>
      <span className="tool-card-id">共 {total} 个</span>
      <button type="button" className="tool-json-btn" aria-pressed={showJson} onClick={() => setShowJson(v => !v)}>{'{ }'}</button>
    </div>
    <div className="mini-list">
      {branches.slice(0, 6).map(b => <div key={String(b.branch_id)} className="mini-row static">
        <span className="s-dot ok" />
        <span className="mini-main">
          <b><code>{String(b.branch_id)}</code></b>
          {!!b.summary && <small>{String(b.summary)}</small>}
        </span>
      </div>)}
    </div>
    {showJson && <pre className="tool-raw-json">{raw.length > 2400 ? raw.slice(0, 2400) + '\n…' : raw}</pre>}
  </div>
}

/**
 * 尝试用专属视图渲染一次工具调用；工具未完成、出错、没有结构化结果或不属于专用视图时返回 null（退回通用单行步骤）。
 * 例：adam_get_results 返回完整批次时渲染 ResultsCard；返回 {message: '没有匹配的运行记录'} 时返回 null。
 */
export function renderSpecialTool(part: ToolPart): ReactNode {
  if (part.state.status !== 'completed') return null
  const raw = rawResultOf(part)
  const data = parseJson(raw)
  if (!data) return null

  if (part.name === 'adam_get_results' && typeof data.id === 'string' && Array.isArray(data.cases)) {
    return <ResultsCard data={data as unknown as ResultsPayload} raw={raw} />
  }
  if (part.name === 'adam_get_trajectory' && (Array.isArray(data.tools) || (data.tool_counts && typeof data.tool_counts === 'object'))) {
    return <TrajectoryCard data={data} raw={raw} />
  }
  if (part.name === 'adam_list_runs' && Array.isArray(data.runs) && data.runs.length > 0) {
    return <RunsListCard runs={data.runs as Record<string, unknown>[]} raw={raw} />
  }
  if (part.name === 'adam_list_benchmarks' && Array.isArray(data.benchmarks) && data.benchmarks.length > 0) {
    return <BenchmarksCard rows={data.benchmarks as Record<string, unknown>[]} raw={raw} />
  }
  if (part.name === 'adam_list_branches' && Array.isArray(data.branches) && data.branches.length > 0) {
    return <BranchesCard branches={data.branches as Record<string, unknown>[]} total={Number(data.total ?? data.branches.length)} raw={raw} />
  }
  return null
}

/** 一次工具调用是否已由 ResultsCard 呈现（供 Assistant.tsx 避免在回复末尾重复画一条 RunLink）。 */
export function renderedBatchId(part: ToolPart): string | undefined {
  if (part.name !== 'adam_get_results' || part.state.status !== 'completed') return undefined
  const data = parseJson(rawResultOf(part))
  return data && typeof data.id === 'string' && Array.isArray(data.cases) ? data.id : undefined
}

export { timeLabel }
