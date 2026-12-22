import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import {
  Activity,
  ArrowUp,
  ArrowUpRight,
  ChartNoAxesColumn,
  Check,
  ChevronDown,
  ChevronsDownUp,
  ChevronsUpDown,
  Globe,
  ShieldAlert,
  FolderSearch,
  FileCode2,
  GitBranch,
  ListChecks,
  MessageSquarePlus,
  PanelRight,
  Route,
  SlidersHorizontal,
} from 'lucide-react'
import { motion } from 'motion/react'
import trials from '../data/trials.json'
import { asset } from '../lib/asset'
import { PlanCard } from './PlanCard'
import { StepFold, ShellStep, BenchmarksCard, BranchesCard, ResultsCard, TrajectoryCard } from './ToolViews'

type Props = { step: number; advance: (step: number) => void; next: () => void }
const question = '用同一个模型跑原题和刚保存的分支，各跑一次，先给我看计划。'
const connectPrompt = '帮我接入 τ²-Bench，先查官方文档，装好运行环境，再试一题。'
const raw = (value: unknown) => JSON.stringify(value, null, 2)
const glide = { duration: 0.28, ease: [0.22, 0.76, 0.19, 1] as const }

// 场景时钟由工作台统一驱动。键入示例只在输入框空闲时播放，聚焦后交给用户编辑。
export function Composer({
  example,
  pause,
  send,
  placeholder,
}: {
  example: string
  pause: () => void
  send: (text: string) => void
  placeholder: string
}) {
  const [draft, setDraft] = useState<string>()
  const [length, setLength] = useState(0)
  const text = draft ?? example.slice(0, length)
  useEffect(() => {
    if (draft !== undefined || length >= example.length) return
    const timer = window.setTimeout(() => setLength(length + 1), 52)
    return () => window.clearTimeout(timer)
  }, [example, draft, length])
  function submit() {
    if (!text.trim()) return
    send(text.trim())
    setDraft('')
  }
  return (
    <div className="chat-foot">
      <div className="composer">
        <textarea
          aria-label="输入调整需求"
          placeholder={placeholder}
          value={text}
          onFocus={(e) => {
            pause()
            setDraft(text)
            e.currentTarget.select()
          }}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault()
              submit()
            }
          }}
        />
        <div className="row">
          <span className="scene-model">{trials[0].model}</span>
          <div className="spacer" />
          <button className="send" title="发送" aria-label="发送" disabled={!text.trim()} onClick={submit}>
            <ArrowUp />
          </button>
        </div>
      </div>
    </div>
  )
}

// 沉浸模式的会话区与工作栏各自滚动；窄画布把同一份卡片接在回复后面。
function Panel({
  step,
  advance,
  title,
  controls,
  prompt,
  rail,
  children,
  send,
  example = '',
  placeholder,
}: {
  step: number
  advance: Props['advance']
  title: string
  controls: ReactNode
  prompt?: string
  rail?: ReactNode
  children: ReactNode
  send: (text: string) => void
  example?: string
  placeholder: string
}) {
  const [hiddenAt, hideAt] = useState<number>()
  const hidden = hiddenAt === step
  const thread = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    // 展开过长输出后切换步骤，新回复和操作从顶部开始展示。
    const node = thread.current!
    node.scrollTop = 0
    node.querySelectorAll('.conversation, .work-rail').forEach((panel) => {
      panel.scrollTop = 0
    })
  }, [step, prompt])
  return (
    <div className="assistant-scene">
      <aside className="assistant" data-focus data-side={(!!rail && !hidden) || undefined}>
        <div className="panel-head">
          <h2>
            <img src={asset('adam-assistant.svg')} width="23" height="23" alt="" />
            adam助手
          </h2>
          {title && <span className="focus-title">{title}</span>}
          {controls}
          {rail && (
            <button
              className="icon scene-toggle"
              title={hidden ? '显示计划与操作' : '隐藏计划与操作'}
              aria-expanded={!hidden}
              onClick={() => {
                advance(step)
                hideAt(hidden ? undefined : step)
              }}
            >
              <PanelRight />
            </button>
          )}
        </div>
        <div ref={thread} className="scene-thread">
          <div className="conversation scroll">
            <div className="conversation-content" aria-live="polite">
              {prompt ? (
                <div className="turn" key={prompt}>
                  <motion.div className="user-wrap" initial={{ opacity: 0, y: 9 }} animate={{ opacity: 1, y: 0 }} transition={glide}>
                    <div className="message user">
                      <p>{prompt}</p>
                    </div>
                  </motion.div>
                  <div className="message reply">
                    <strong>
                      <span data-orb-seat />
                      adam助手
                    </strong>
                    {children}
                  </div>
                </div>
              ) : (
                children
              )}
            </div>
          </div>
          {rail && (
            <div
              className="work-rail"
              onClickCapture={(e) => {
                // 原生折叠和工具交互停在当前步，决策按钮直接跳到目标步。
                if (!(e.target as Element).closest('.actions')) advance(step)
              }}
            >
              {rail}
            </div>
          )}
        </div>
        <Composer key={step} example={example} placeholder={placeholder} pause={() => advance(step)} send={send} />
      </aside>
    </div>
  )
}

// 沿用 TurnActivity 的操作组和折叠层，工具本身负责展开原始输出、切换调用节点。
type Call = { name: string; label: string; result: ReactNode }
function StudioRun({ calls, waiting = false }: { calls: Call[]; waiting?: boolean }) {
  const [open, setOpen] = useState(true)
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  return (
    <div className="work-list">
      <section className="studio-run" data-state={waiting ? 'waiting' : 'done'} aria-label="Studio 操作">
        <button className="run-heading" aria-expanded={open} onClick={() => setOpen(!open)}>
          <img src={asset('adam-assistant.svg')} width="23" height="23" alt="" />
          <span>Adam Studio</span>
          <b className="run-badge">{waiting ? '待确认' : '已完成'}</b>
          {open ? <ChevronsDownUp /> : <ChevronsUpDown />}
        </button>
        <StepFold open={open}>
          <div className="run-content">
            {calls.map(({ name, label, result }, i) => {
              const show = expanded[name] ?? i === calls.length - 1
              const Icon = name.includes('branch')
                ? GitBranch
                : name.includes('list')
                  ? ListChecks
                  : name.includes('connect')
                    ? SlidersHorizontal
                    : ChartNoAxesColumn
              return (
                <div className="run-step" key={name}>
                  <button
                    className="run-step-head"
                    title={name}
                    aria-expanded={show}
                    onClick={() => setExpanded({ ...expanded, [name]: !show })}
                  >
                    <i className="run-icon">
                      <Icon />
                    </i>
                    <span>{label}</span>
                    <ChevronDown className="chev" />
                  </button>
                  <StepFold open={show}>
                    <div className="run-result">{result}</div>
                  </StepFold>
                </div>
              )
            })}
            {calls.length > 1 && <div className="run-footer">共 {calls.length} 次调用</div>}
          </div>
        </StepFold>
      </section>
    </div>
  )
}

const benchmarks = [
  { benchmark: 'todolist', label: 'TodoList', tasks: 1, runnable: true, harnesses: ['原生执行框架'] },
  { benchmark: 'automationbench', label: 'AutomationBench', tasks: 30, runnable: true, harnesses: ['原生执行框架'] },
  { benchmark: 'tau2bench', label: 'τ-bench 2.0', tasks: 20, runnable: true, harnesses: ['τ-bench 2 原生运行器'] },
]
const defaultBranches = trials.map((_, i) => ({
  branch_id: i ? '精简清单' : '默认清单',
  summary: i ? '删除旧任务 · 待办优先' : '保留旧任务 · 保持原序',
}))
const [base, focus] = trials
// 两个分支分别来自独立批次；成绩卡和轨迹卡都指向精简版的同一次试验。
const result = {
  id: '28769a85',
  name: '精简清单',
  benchmark: 'todolist',
  state: 'completed',
  harness: '原生执行框架',
  model: focus.model,
  total: 1,
  done: 1,
  scored: 1,
  passed: Number(focus.reward === 1),
  cases: [
    {
      index: 0,
      task: 'release-checklist',
      branch: focus.branch,
      kind: 'branch',
      status: 'completed',
      results: [{ trial: 0, reward: focus.reward, passed: focus.reward === 1, tool_calls: focus.actions.length }],
    },
  ],
}
const trajectory = {
  task: '精简清单',
  trial: 0,
  id: focus.id,
  passed: focus.reward === 1,
  reward: focus.reward,
  tools: focus.actions.map((action) => action.tool),
}
// 点击成绩卡后，在同一工作栏展开对应的实际试次。
function Score() {
  const [detail, show] = useState(false)
  if (!detail) return <ResultsCard open={() => show(true)} data={result} raw={raw(result)} />
  return (
    <div className="review">
      <div className="review-title">
        评测中心 · {result.name}
        <code>{result.id}</code>
      </div>
      <p>
        {focus.branch} · {focus.model}
      </p>
      <dl className="trial-metrics">
        <div>
          <dt>用时</dt>
          <dd>{focus.seconds} 秒</dd>
        </div>
        <div>
          <dt>Tokens</dt>
          <dd>{focus.tokens}</dd>
        </div>
        <div>
          <dt>费用</dt>
          <dd>${focus.cost}</dd>
        </div>
      </dl>
      <TrajectoryCard data={trajectory} raw={raw(trajectory)} />
      <button className="link" onClick={() => show(false)}>
        返回成绩
      </button>
    </div>
  )
}
const catalogCall = {
  name: 'adam_list_benchmarks',
  label: '列出评测',
  result: <BenchmarksCard rows={benchmarks} raw={raw(benchmarks)} />,
}
export function Assistant({
  step: position,
  advance: move,
  next,
  prepare,
  branch,
}: Props & { prepare: (names: string[]) => void; branch?: (typeof defaultBranches)[number] }) {
  const [fresh, begin] = useState(false)
  const step = fresh && position === 2 ? 0 : position
  const advance = (n: number) => {
    begin(n === 0)
    move(Math.max(2, n))
  }
  const branches = [defaultBranches[0], branch ?? defaultBranches[1]]
  const branchCall = {
    name: 'adam_list_branches',
    label: '匹配原题与新分支',
    result: <BranchesCard branches={branches} total={branches.length} raw={raw(branches)} />,
  }
  const prepareReplies = [
    '',
    '',
    '在 TodoList 找到了「整理发布清单」。我会保留原题作为对照，再找出刚才保存的分支。',
    `已匹配原题和「${branches[1].branch_id}」。分支改动：${branches[1].summary}。`,
    '两次运行使用相同的模型、执行框架和时限。这样就只改变清单规则。',
    '题单已备好：原题和分支各一次。确认后，可以在评测中心把其他题库也加进来。',
  ]

  const [session, setSession] = useState(0)
  const [task, setTask] = useState(false)
  const [custom, setCustom] = useState('')
  const [hover, setHover] = useState(-1)
  const history = !!custom && /成绩|轨迹|得分|调用|trace|耗时/.test(custom)
  const catalog = step === 2 && /有哪些|框架|已接入/.test(custom)
  function reset(current: boolean) {
    setSession((id) => id + 1)
    setTask(current)
    setCustom('')
    setHover(-1)
    advance(0)
  }
  function send(text: string) {
    if (/接入新|导入|inbox|connect/i.test(text) || (text.includes('接入') && !/已接入|哪些/.test(text))) return next()
    setCustom(text)
    advance(/成绩|轨迹|得分|调用|trace|耗时/.test(text) ? 3 : /分支|原题/.test(text) ? 3 : 2)
  }
  const suggestions = [
    { label: '准备对照评测', text: question, Icon: GitBranch },
    { label: '最近的评测成绩', text: '最近一次发布清单评测的成绩如何？', Icon: Activity },
    task
      ? { label: '分析工具调用', text: '分析精简清单的工具调用轨迹。', Icon: Route }
      : { label: '有哪些评测和框架', text: '项目有哪些评测和执行框架？', Icon: FolderSearch },
  ]
  const controls = (
    <>
      <button className="btn" onClick={() => move(1)}>
        返回编辑器
      </button>
      <div className="mode" role="group" aria-label="助手模式">
        <button aria-pressed={task} onClick={() => reset(true)}>
          本题
        </button>
        <button aria-pressed={!task} onClick={() => reset(false)}>
          总览
        </button>
      </div>
      <button className="icon" title="新对话" onClick={() => reset(task)}>
        <MessageSquarePlus />
      </button>
    </>
  )
  const welcome = step < 2
  const calls: Call[] = history ? [{ name: 'adam_get_results', label: '查询成绩 · 精简清单', result: <Score /> }] : [catalogCall]
  if (!history && step >= 3) calls.push(branchCall)
  if (!history && step >= 4)
    calls.push({
      name: 'adam_get_evaluation_options',
      label: '核对运行配置',
      result: (
        <div className="review decision-plan">
          <strong>原生执行框架</strong>
          <p>{base.model} · 每题 1 次</p>
          <p>原题与分支 · 共 2 次运行</p>
        </div>
      ),
    })
  if (!history && step === 5)
    calls.push({
      name: 'adam_prepare_evaluation',
      label: '准备评测 · TodoList',
      result: (
        <div className="review decision-card">
          <div className="review-title">确认评测计划</div>
          <div className="decision-plan">
            <strong>整理发布清单 · 2 次</strong>
            <p>{base.model} · 并发 2</p>
            {branches.map((r) => (
              <p key={r.branch_id}>{r.branch_id}</p>
            ))}
          </div>
          <div className="actions">
            <button onClick={() => advance(3)}>返回</button>
            <button className="btn primary" onClick={() => prepare(['TodoList', `原题与${branches[1].branch_id}`])}>
              带到评测中心
              <ArrowUpRight />
            </button>
          </div>
        </div>
      ),
    })
  return (
    <Panel
      key={session}
      step={step}
      advance={advance}
      controls={controls}
      title={task ? '整理发布清单' : welcome ? '' : history ? '成绩与轨迹' : '准备对照评测'}
      prompt={welcome ? undefined : custom || question}
      example={step === 1 ? question : ''}
      send={send}
      placeholder={task ? '提问、查看分支或分析轨迹…' : '问评测、执行框架或最近的评测成绩，也可以接入新评测…'}
      rail={!welcome && <StudioRun key={custom} calls={calls} waiting={step === 5 && !history} />}
    >
      {welcome ? (
        <div className="welcome">
          <div className="signature">
            <span data-orb-seat />
          </div>
          <h3>{task ? '有什么可以帮你？' : '今天想测什么？'}</h3>
          <p>
            {task ? '从「整理发布清单」开始，对比分支和工具调用。' : '告诉我实验目标，我来找题、匹配分支，再把运行计划交给你确认。'}
          </p>
          <div className="commands" onMouseLeave={() => setHover(-1)}>
            {suggestions.map(({ label, text, Icon }, i) => (
              <button
                className="quick"
                key={label}
                onClick={() => send(text)}
                onMouseEnter={() => setHover(i)}
                onFocus={() => setHover(i)}
                onBlur={() => setHover(-1)}
              >
                {hover === i && (
                  <motion.span
                    className="command-light"
                    layoutId="command-light"
                    transition={{ type: 'spring', stiffness: 560, damping: 41 }}
                  />
                )}
                <Icon />
                {label}
                <ArrowUpRight />
              </button>
            ))}
          </div>
        </div>
      ) : (
        <>
          <motion.div
            className="formatted-text"
            key={step}
            initial={{ opacity: 0, y: 4 }}
            animate={{ opacity: 1, y: 0 }}
            transition={glide}
          >
            <p>
              {history
                ? `精简清单通过了三项检查，调用了 ${focus.actions.length} 次工具。打开成绩卡可查看具体步骤。`
                : catalog
                  ? '这里有三套可用题库。选定目标后，就可以准备题单。'
                  : prepareReplies[step]}
            </p>
          </motion.div>
          <div className="follow-up">
            {history || catalog ? (
              <button onClick={() => send(question)}>准备对照评测</button>
            ) : (
              step < 5 && <button onClick={() => advance(step + 1)}>{['匹配分支', '核对运行配置', '生成评测计划'][step - 2]}</button>
            )}
            <button onClick={next}>
              接入新评测
              <ArrowUpRight />
            </button>
          </div>
        </>
      )}
    </Panel>
  )
}

// connect-benchmark：标准文本题使用内置 TextAdapter，先带目录自查，再空参请求确认卡。
const inbox = {
  benchmark: 'Inbox',
  directory: 'benchmarks/Inbox',
  standard_text: true,
  loaded: false,
  found: ['datasets/raw', 'task-packages/tasks'],
  steps: ['用 adam_connect_benchmark（不带参数）留下接入卡片，请用户在卡片上确认登记'],
}
const inboxTask = '找出今天最早到期的待办'
const baseline = [{ branch_id: 'INBOX-01-morning', summary: '原题默认参数 · 周报截止时间 16:00' }]
function ConnectDecision({ confirm, cancel }: { confirm: () => void; cancel: () => void }) {
  return (
    <motion.div className="review decision-card" initial={{ y: 4 }} animate={{ y: 0 }} transition={glide}>
      <div className="review-title">
        <span className="review-state">
          <span className="signal-dot" />
        </span>
        接入评测项目
      </div>
      <div className="choice row">
        <span>待接入项目</span>
        <b>Inbox</b>
      </div>
      <p>已核对 1 道题</p>
      <small>已找到：{inbox.found.join('、')}</small>
      <ul>
        <li>只读取公开题面和已声明参数</li>
        <li>使用项目默认模型进行文本推理</li>
        <li>由独立评分材料精确比对答案</li>
      </ul>
      <p>{inboxTask} · 1 项参数</p>
      <div className="actions">
        <button className="dismiss" onClick={cancel}>
          取消
        </button>
        <button className="btn primary" onClick={confirm}>
          <Check />
          确认接入
        </button>
      </div>
    </motion.div>
  )
}

// Inbox 单题验收完成后，成绩卡留在同一段会话里，下一章再切换到 TodoList 对照实验。
const inboxRun = {
  id: 'f0b87452',
  benchmark: 'Inbox',
  name: inboxTask,
  state: 'completed',
  model: focus.model,
  total: 1,
  done: 1,
  scored: 1,
  passed: 1,
  cases: [
    {
      index: 0,
      task: 'INBOX-01',
      branch: baseline[0].branch_id,
      kind: 'branch',
      status: 'completed',
      results: [{ trial: 0, reward: 1, passed: true }],
    },
  ],
}
export function InboxTools({ step, advance }: Pick<Props, 'step' | 'advance'>) {
  const [expanded, show] = useState(false)
  if (step === 6)
    return (
      <StudioRun
        calls={[
          {
            name: 'adam_get_results',
            label: '评测成绩 · Inbox',
            result: (
              <>
                <ResultsCard data={inboxRun} raw={raw(inboxRun)} open={() => show(!expanded)} />
                {expanded && (
                  <div className="review">
                    <b>
                      {inboxRun.id} · {inboxRun.model} · 3.09 秒
                    </b>
                    <p>模型输出「回复邮件」，与标准答案完全一致。</p>
                  </div>
                )}
              </>
            ),
          },
        ]}
      />
    )
  if (step < 2) return null
  if (step === 2)
    return (
      <StudioRun
        calls={[
          {
            name: 'adam_connect_benchmark',
            label: '检查接入进度 · Inbox',
            result: (
              <>
                <p>标准文本题 · 可直接登记</p>
                <details>
                  <summary>adam_connect_benchmark</summary>
                  <pre>{raw(inbox)}</pre>
                </details>
              </>
            ),
          },
        ]}
      />
    )
  if (step === 3)
    return (
      <StudioRun
        waiting
        calls={[
          {
            name: 'adam_connect_benchmark',
            label: '准备接入评测',
            result: <ConnectDecision confirm={() => advance(4)} cancel={() => advance(2)} />,
          },
        ]}
      />
    )
  if (step === 4)
    return (
      <StudioRun
        calls={[
          {
            name: 'adam_list_branches',
            label: '列出分支 · INBOX-01',
            result: <BranchesCard branches={baseline} total={baseline.length} raw={raw(baseline)} />,
          },
        ]}
      />
    )
  return (
    <StudioRun
      waiting
      calls={[
        {
          name: 'adam_prepare_evaluation',
          label: '准备评测 · Inbox',
          result: (
            <div className="review decision-card">
              <div className="review-title">
                <span className="review-state">
                  <span className="signal-dot" />
                </span>
                启动评测
              </div>
              <div className="decision-plan">
                <strong>Inbox · 1 次</strong>
                <p>原生执行框架 · {focus.model}</p>
                <p>仅分支 · 重复 1 次 · 并发 1</p>
                <details open>
                  <summary>题单与预算 · 1 组</summary>
                  <div>
                    <b>{inboxTask}</b>
                    <small>{baseline[0].branch_id}</small>
                  </div>
                </details>
              </div>
              <div className="actions">
                <button className="btn primary" onClick={() => advance(6)}>
                  确认运行
                  <ArrowUpRight />
                </button>
              </div>
            </div>
          ),
        },
      ]}
    />
  )
}

// 以本机实际安装和离线验收的 BranchBench-20 为例。两个选项对应两次真实生成的运行计划。
const upstream = 'https://github.com/sierra-research/tau2-bench/tree/f8de30c298689cbe0117d76a378e7315a17e5bd8'
const samples = [
  { name: '电信客服', task: 'TAU-A01', title: '恢复手机移动网络', plan: '5ac45c9e', checks: 4 },
  { name: '零售客服', task: 'TAU-C05', title: '变更收货地址并换货', plan: 'b6e2e9d2', checks: 7 },
]
const phases = [
  '读取接入规范',
  '查阅官方说明',
  '确定试跑范围',
  '核对操作授权',
  '安装独立环境',
  '检查适配器',
  '离线验收',
  '生成运行计划',
  '交接评测中心',
]
const tools = [
  'skill',
  'exa_web_search_exa',
  'AskUser',
  'permission',
  'bash',
  'adam_connect_benchmark',
  'acceptance',
  'adam_prepare_evaluation',
  'adam_get_evaluation_options',
]
function ConnectPlan({ step }: { step: number }) {
  const todos = phases.map((content, i) => ({
    content,
    status: i < step || step === 8 ? 'completed' : i === step ? 'in_progress' : 'pending',
    preview:
      i > step
        ? []
        : [{ id: tools[i], name: tools[i], state: { status: i === step && [2, 3].includes(i) ? 'pending' : 'completed' } }],
  }))
  return (
    <div className="plan-dock">
      <PlanCard todos={todos} label={(p) => p.id} pinned={step === 0} waiting={step === 2 || step === 3} />
    </div>
  )
}
export function Connect({ step, advance, prepare }: Props & { prepare: (names: string[]) => void }) {
  const [pick, choose] = useState(0)
  const [declined, decline] = useState(false)
  const task = samples[pick]
  function go(n: number) {
    decline(false)
    advance(n)
  }
  const message = [
    '先加载 connect-benchmark，检查本地已有的题包与运行器。接下来要确认上游版本、数据要求和原生评分方式。',
    '找到 Sierra Research 的官方仓库。τ² 让客服和模拟用户共同操作环境。本项目选用电信、零售两个领域，版本固定在 f8de30c。',
    '本地有 20 道可编辑题。先挑一题验证运行链路，客服与用户模拟器分别使用已配置的模型角色。',
    `已选 ${task.name} · ${task.task}。需要下载上游源码和领域数据，再把依赖装进 τ² 专用虚拟环境。请核对这次操作。`,
    '已准备 Python 3.13 独立环境并安装 101 个包。接下来检查原生执行框架能否列题、生成分支和回收评分。',
    '找到随项目提供的 τ² 适配器，读取到 20 道题。它负责把本地题包交给原生运行器，并将评分与对话轨迹交回 Studio。',
    '第一次验收缺少模拟用户的说明文件。按同一版本补齐后重新装配环境，20 个基线分支全部通过离线验收。',
    `已生成 ${task.task}-base 的单题计划。请核对模型角色、重复次数与时限，再交给评测中心。`,
    '题库已就绪。把这套评测加入下一批任务，运行后就能在 Trace 中心按批次查看原生评分和对话。',
  ]
  const action = (label: string, n: number) => (
    <button className="btn primary" onClick={() => go(n)}>
      {label}
      <ArrowUpRight />
    </button>
  )
  const detail = [
    <div className="decision-plan">
      <strong>connect-benchmark</strong>
      <p>题包 · 独立运行时 · 原生适配器 · 基线验收</p>
    </div>,
    <div className="bench-sources">
      <a href={upstream} target="_blank" rel="noreferrer">
        <Globe />
        sierra-research / tau2-bench
        <ArrowUpRight />
      </a>
      <p>README · 安装说明与数据目录</p>
      <a href={upstream.replace('/tree/', '/blob/') + '/pyproject.toml'} target="_blank" rel="noreferrer">
        <FileCode2 />
        pyproject.toml
        <ArrowUpRight />
      </a>
      <p>Python ≥ 3.10 · 原生运行依赖</p>
    </div>,
    <div className="question-card">
      <div className="ask-top">
        <span className="ask-kicker">
          <i />
          Adam 助手想先问你
        </span>
        <small>AskUser</small>
      </div>
      <fieldset>
        <legend className="ask-q">先试跑哪个场景？</legend>
        <div className="ask-options">
          {samples.map((s, i) => (
            <button key={s.task} className="ask-opt" aria-pressed={i === pick} onClick={() => choose(i)}>
              <span className="ask-num">{i + 1}</span>
              <span className="ask-opt-main">
                <span className="ask-opt-label">
                  {s.name} · {s.task}
                </span>
                <small className="ask-opt-desc">{s.title}</small>
              </span>
            </button>
          ))}
        </div>
      </fieldset>
      <div className="actions">{action('回答', 3)}</div>
    </div>,
    <div className="permission">
      <div className="permission-head">
        <ShieldAlert />
        <strong>操作授权</strong>
      </div>
      <div className="permission-target">
        <b>下载源码并安装依赖</b>
        <code>benchmarks/tau2bench/.venv-tau2</code>
      </div>
      {declined ? (
        <div className="actions">已拒绝，安装已暂停。{action('重新授权', 3)}</div>
      ) : (
        <div className="actions">
          <button className="dismiss" onClick={() => decline(true)}>
            拒绝
          </button>
          {action('允许一次', 4)}
        </div>
      )}
    </div>,
    <div className="bench-shell">
      <ShellStep
        label="创建虚拟环境"
        command="uv venv --python 3.13 .venv-tau2"
        state="完成"
        output={'Using CPython 3.13.18\nCreating virtual environment at: .venv-tau2'}
      />
      <ShellStep
        label="安装上游依赖"
        command="uv pip install --python .venv-tau2/bin/python -r upstream/pyproject.toml 'litellm<1.73' 'langfuse<3' 'pydantic<2.12' 'setuptools<81'"
        state="完成"
        output={'Resolved 101 packages\nInstalled 101 packages'}
      />
      <p className="valid">
        <Check />
        101 个包已安装
      </p>
    </div>,
    <BenchmarksCard
      rows={[benchmarks[2]]}
      raw={raw({ adapter: 'env_interface/adapters/tau2bench', profile: 'tau2', scope: 'branch', tasks: 20 })}
    />,
    <div className="bench-shell">
      <ShellStep
        label="首次验收 · 缺少文件"
        command={`acceptance tau2bench ${task.task}-base`}
        error
        autoShowError={false}
        state="待修复"
        output={`FileNotFoundError: data/tau2/user_simulator/simulation_guidelines${pick ? '' : '_tools'}.md`}
      />
      <ShellStep
        label="补齐数据后复验"
        command="env_studio/.venv/bin/python -B benchmarks/tau2bench/scripts/create_baseline_branches.py"
        state="通过"
        output={`accepted: 20\nfailed: 0\n${task.task} · ${task.checks} 项探针检查通过`}
      />
      <p className="valid">
        <Check />
        20 / 20 基线分支已通过
      </p>
    </div>,
    <div className="review decision-card">
      <div className="review-title">单题试跑 · {task.task}</div>
      <div className="decision-plan">
        <strong>{task.title}</strong>
        <p>τ² 原生运行器 · 1 次 · 900 秒</p>
        <p>solver + user_simulator</p>
        <small>计划 {task.plan} · dry run</small>
      </div>
      <div className="actions">{action('确认题单', 8)}</div>
    </div>,
    <div className="review decision-card">
      <div className="review-title">
        <Check />
        τ²-Bench 已接入
      </div>
      <p>{task.task}-base · 1 次运行</p>
      <p>原生结果 · native/results.json</p>
      <div className="actions">
        <button className="btn primary" onClick={() => prepare(['τ²-Bench', task.task + '-base'])}>
          加入批量评测
          <ArrowUpRight />
        </button>
      </div>
    </div>,
  ]
  const labels = [
    '查阅官方文档',
    '选择试跑范围',
    '回答问题',
    '核对授权',
    '检查适配器',
    '创建基线并验收',
    '准备评测',
    '确认计划',
    '进入评测中心',
  ]
  return (
    <Panel
      step={step}
      advance={advance}
      title="接入评测 · τ²-Bench"
      prompt={connectPrompt}
      controls={
        <a className="scene-download" href={upstream} target="_blank" rel="noreferrer">
          <Globe />
          上游仓库
        </a>
      }
      placeholder="选择电信或零售，也可以查阅安装记录…"
      send={(text) => {
        if (/零售|电信/.test(text)) {
          choose(text.includes('零售') ? 1 : 0)
          go(2)
        } else go(/安装|环境/.test(text) ? 4 : /验收|修复/.test(text) ? 6 : /计划|评测/.test(text) ? 7 : 1)
      }}
      rail={
        <>
          <ConnectPlan step={step} />
          {step > 0 && (
            <StudioRun
              key={step}
              waiting={[2, 3, 7].includes(step)}
              calls={[{ name: tools[step], label: phases[step], result: detail[step] }]}
            />
          )}
        </>
      }
    >
      <div className="turn-activity">
        <ol className="activity-log">
          {(step === 1 ? ['exa_web_search_exa', 'exa_web_fetch_exa'] : ['connect-benchmark', ...(step > 0 ? [tools[step]] : [])]).map(
            (tool, i) => (
              <li className="path-step" key={tool}>
                <details>
                  <summary className="path-line">
                    <span>{step === 1 ? ['搜索官方仓库', '阅读上游文档'][i] : i ? phases[step] : '加载技能'}</span>
                    <code>{tool}</code>
                    <ChevronDown />
                  </summary>
                  <pre className="path-output">
                    {step === 1
                      ? i
                        ? upstream
                        : 'τ²-Bench Sierra Research GitHub'
                      : i
                        ? message[step]
                        : 'connect-benchmark · 题库、运行时、适配器与验收'}
                  </pre>
                </details>
              </li>
            ),
          )}
        </ol>
      </div>
      <motion.div
        className="formatted-text"
        key={step}
        initial={{ opacity: 0, y: 5 }}
        animate={{ opacity: 1, y: 0 }}
        transition={glide}
      >
        <p>{message[step]}</p>
      </motion.div>
      {![2, 3, 7, 8].includes(step) && (
        <div className="follow-up">
          <button onClick={() => go(step + 1)}>
            {labels[step]}
            <ArrowUpRight />
          </button>
        </div>
      )}
    </Panel>
  )
}
