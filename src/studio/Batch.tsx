import { useEffect, useState } from 'react'
import { ArrowRight, ArrowUp, CalendarClock, Check, ChevronRight, Download, LoaderCircle, Play, Route, Search } from 'lucide-react'
import replay from '../data/traceRecords.json'
import { ResultsCard } from './ToolViews'

// 题库、助手与运行队列共用一份选择。带有实测记录的示例直接沿用原始试次编号。
const suites = [
  ['TodoList', '发布清单 · 原题与分支', '任务规划'],
  ['τ²-Bench', 'BranchBench-20', '客服对话'],
  ['Inbox', 'INBOX-01', '文本问答'],
  ['AutomationBench', 'AB-01', '办公自动化'],
  ['Terminal-Bench', '默认题集', '终端操作'],
  ['SkillsBench', '默认题集', '技能调用'],
  ['SWE-Bench Pro', '默认题集', '软件工程'],
  ['LiveCodeBench', '默认题集', '代码生成'],
  ['GDPval', '默认题集', '专业任务'],
  ['MobileGym++', '默认题集', '移动操作'],
].map(([name, scope, category], i) => ({ name, scope, category, id: `batch-${String(i + 1).padStart(2, '0')}` }))
const all = suites.map((s) => s.name)
const presets = ['全部 10 套，立即运行', '只跑 TodoList 和 Inbox', '每天 09:00 跑全部']
export type BatchRecord = { name: string; scope: string; id: string; time: string }
export type BatchProps = {
  step: number
  advance: (n: number) => void
  initial: string[]
  inspect: (r: BatchRecord) => void
  active: boolean
}
export function Batch({ step, advance, initial, inspect, active }: BatchProps) {
  const [picked, pick] = useState<string[]>()
  const [time, schedule] = useState('')
  const [filter, search] = useState('')
  const [text, type] = useState('')
  const [answer, reply] = useState('')
  const [elapsed, tick] = useState(0)
  const [manual, run] = useState(false)
  const selected = picked ?? (initial.length ? initial.slice(0, 1) : step === 0 ? all.slice(0, 1) : step === 1 ? all.slice(0, 3) : all)
  const rows = suites.filter((row) => selected.includes(row.name))
  const scopeOf = (row: (typeof suites)[number]) => (row.name === initial[0] && initial[1] ? initial[1] : row.scope)
  const visible = step >= 3 ? rows : suites.filter((s) => `${s.name} ${s.category}`.toLowerCase().includes(filter.toLowerCase()))
  const running = step === 3,
    finished = step >= 4
  const count = rows.length
  const completed = finished ? count : running ? Math.floor(elapsed * count) : 0
  const question = step === 2 && !answer && !picked && !initial.length ? presets[0] : ''
  const sample = replay.records[1]
  const short = selected.length === 1 && selected[0] === 'TodoList'
  const open = (row: (typeof suites)[number]) => inspect({ ...row, scope: scopeOf(row), time })
  // 主页回放只推进本地队列；手动发起时，进度走完后直接落在这批记录上。
  useEffect(() => {
    if (!running) {
      tick(0)
      return
    }
    if (!active) return
    const start = performance.now()
    const timer = window.setInterval(() => {
      const percent = Math.min(1, (performance.now() - start) / 2050)
      tick(percent)
      if (percent === 1) {
        clearInterval(timer)
        if (manual) {
          run(false)
          advance(4)
        }
      }
    }, 65)
    return () => clearInterval(timer)
  }, [running, active, manual])
  function update(names: string[]) {
    pick(names)
    reply('')
    advance(1)
  }
  function submit(value: string) {
    const q = value.trim().toLowerCase()
    if (!q) return
    const targets = all.filter(
      (n) =>
        q.includes(n.toLowerCase()) || (n === 'τ²-Bench' && /tau2|τ²|电信|零售/.test(q)) || (n === 'TodoList' && /清单|todo/.test(q)),
    )
    const every = /全部|所有|全选|都跑|十套|10\s*套/.test(q)
    const list = every ? all : targets.length ? targets : selected
    if (!list.length || (!targets.length && !every && !/定时|每天|立即|选中|当前/.test(q))) {
      reply('请写出题库名，例如「只跑 TodoList 和 Inbox」，或选择下方指令。')
      return
    }
    const match = q
      .replace(/([一二三四五六七八九十])点/, (_, n) => String('〇一二三四五六七八九十'.indexOf(n)) + '点')
      .match(/([01]?\d|2[0-3])[:：点]([0-5]\d)?/)
    const at = match ? `${match[1].padStart(2, '0')}:${match[2] ?? '00'}` : /每天|定时/.test(q) ? '09:00' : ''
    pick(list)
    schedule(at)
    type('')
    search('')
    reply(`已选 ${list.length} 套评测，${at ? `每天 ${at} 启动` : '立即运行'}。确认后将按各题库的原生配置执行。`)
    advance(2)
  }
  function launch() {
    pick(selected)
    search('')
    run(true)
    advance(3)
  }
  const primary = rows[0]
  return (
    <div className="rs-scene">
      <div className="batch-grid" data-step={step}>
        <section className="batch-main">
          <div className="batch-title">
            <h1>{step < 3 ? '批量评测' : '运行记录'}</h1>
            <small>{running ? `${completed} / ${count}` : finished ? '示例回放' : `已选 ${count} / ${all.length}`}</small>
            <div className="spacer" />
            {step < 3 ? (
              <label className="batch-find">
                <Search />
                <input value={filter} aria-label="搜索评测" placeholder="搜索评测" onChange={(e) => search(e.target.value)} />
              </label>
            ) : (
              <button
                className="btn"
                onClick={() => {
                  run(false)
                  advance(0)
                }}
              >
                返回配置
              </button>
            )}
          </div>
          <div className="batch-table scroll" key={step < 3 ? 'config' : 'queue'}>
            <div className="batch-line batch-label">
              {step < 3 ? (
                <label>
                  <input
                    type="checkbox"
                    aria-label="全选评测"
                    checked={count === all.length}
                    onChange={(e) => update(e.target.checked ? all : [])}
                  />
                  全选
                </label>
              ) : (
                <span>任务</span>
              )}
              <span>Benchmark</span>
              <span>{step < 3 ? '运行范围' : '执行进度'}</span>
              <span>{step < 3 ? '任务类型' : '状态'}</span>
            </div>
            {visible.map((row, i) => {
              const checked = selected.includes(row.name),
                done = i < completed
              const item = (
                <>
                  <span>
                    {step < 3 ? (
                      <input
                        type="checkbox"
                        aria-label={row.name}
                        checked={checked}
                        onChange={() => update(checked ? selected.filter((n) => n !== row.name) : [...selected, row.name])}
                      />
                    ) : (
                      String(i + 1).padStart(2, '0')
                    )}
                  </span>
                  <b>{row.name}</b>
                  <span>{step < 3 ? scopeOf(row) : <progress value={done ? 1 : Math.max(0, elapsed * count - i)} max={1} />}</span>
                  <span>
                    {step < 3 ? (
                      row.category
                    ) : done ? (
                      <>
                        <Check />
                        查看 Trace
                        <ChevronRight />
                      </>
                    ) : i === completed ? (
                      <>
                        <LoaderCircle className="spin" />
                        运行中
                      </>
                    ) : (
                      '排队中'
                    )}
                  </span>
                </>
              )
              return step < 3 ? (
                <label key={row.name} className="batch-line" data-picked={checked}>
                  {item}
                </label>
              ) : (
                <button
                  className="batch-line"
                  data-focus={step === 5 && i === 0}
                  key={row.name}
                  disabled={!done}
                  onClick={() => open(row)}
                >
                  {item}
                </button>
              )
            })}
            {!visible.length && <p className="batch-empty">{step >= 3 ? '请返回配置，至少选择一套评测。' : '没有匹配的题库'}</p>}
          </div>
        </section>
        <aside className="batch-side">
          <h2>
            <span data-orb-seat />
            Adam 助手
          </h2>
          <div className="batch-notes scroll" key={step}>
            {finished ? (
              <>
                <p>
                  {step === 5 && primary
                    ? `打开 ${primary.name} 的 Trace，核对这次运行。`
                    : `${count} 套评测已完成回放。选择一行，直接查看对应记录。`}
                </p>
                {selected.includes('TodoList') ? (
                  <ResultsCard
                    data={{
                      id: sample.id,
                      benchmark: 'TodoList',
                      name: '精简清单 · 4 次调用',
                      state: 'completed',
                      model: sample.metrics.model,
                      total: 1,
                      done: 1,
                      passed: 1,
                      scored: 1,
                      cases: [
                        {
                          index: 0,
                          task: '发布清单',
                          kind: 'branch',
                          branch: sample.branch,
                          status: 'completed',
                          results: [{ trial: 0, reward: sample.reward, passed: true, tool_calls: sample.metrics.tool_calls }],
                        },
                      ],
                    }}
                    raw={JSON.stringify(sample, null, 2)}
                    open={() => open(suites[0])}
                  />
                ) : (
                  <b>
                    {primary?.name} · {primary && scopeOf(primary)}
                  </b>
                )}
              </>
            ) : running ? (
              <>
                <p>{time ? `正在预演每天 ${time} 的任务。` : '本批已按题库分发。'}</p>
                <strong>
                  {completed} / {count}
                </strong>
                <progress value={elapsed} max={1} />
              </>
            ) : (
              <>
                {question && (
                  <div className="message user">
                    <p>{question}</p>
                  </div>
                )}
                <p>
                  {answer ||
                    (question
                      ? '已选全部 10 套评测，按各自的原生框架运行。确认后即可启动。'
                      : initial[1] && !picked
                        ? `已带入 ${initial[0]} · ${initial[1]}。可以继续勾选其他题库。`
                        : '想跑哪些评测？可以在表中勾选，也可以直接告诉我。')}
                </p>
                <div className="batch-presets">
                  {presets.map((q) => (
                    <button key={q} onClick={() => submit(q)}>
                      {q}
                      <ArrowUp />
                    </button>
                  ))}
                </div>
                <form
                  className="batch-input"
                  onSubmit={(e) => {
                    e.preventDefault()
                    submit(text)
                  }}
                >
                  <input
                    value={text}
                    aria-label="告诉 Adam 怎么跑"
                    placeholder="例如：每天 10:30 跑 Inbox"
                    onChange={(e) => type(e.target.value)}
                  />
                  <button aria-label="发送运行指令">
                    <ArrowUp />
                  </button>
                </form>
              </>
            )}
          </div>
          {step < 3 && (
            <div className="batch-mode">
              <button
                aria-pressed={!time}
                onClick={() => {
                  schedule('')
                  reply('')
                  pick(selected)
                }}
              >
                立即运行
              </button>
              <button
                aria-pressed={!!time}
                onClick={() => {
                  schedule('09:00')
                  reply('')
                  pick(selected)
                }}
              >
                <CalendarClock />
                定时
              </button>
              {time && (
                <input
                  type="time"
                  value={time}
                  aria-label="每日运行时间"
                  onChange={(e) => {
                    schedule(e.target.value)
                    reply('')
                  }}
                />
              )}
            </div>
          )}
          <button
            className="btn primary batch-launch"
            disabled={!count}
            onClick={() => (finished ? open(primary) : running ? advance(4) : launch())}
          >
            {!count ? (
              '请选择评测'
            ) : finished ? (
              <>
                <Route />
                {short ? '查看发布清单 Trace' : `查看 ${primary?.name} Trace`}
              </>
            ) : running ? (
              '查看批次结果'
            ) : (
              <>
                <Play />
                {time ? `预演 ${time} 定时任务` : `一键启动 · ${count} 套`}
              </>
            )}
          </button>
        </aside>
      </div>
    </div>
  )
}

// 示例队列保留具体题库、计划与调度事件；有实测工具链的 TodoList 使用完整的 Trace 页面。
export function DispatchTrace({
  record,
  back,
  step: event,
  advance: select,
  study,
}: {
  record: BatchRecord
  back: () => void
  step: number
  advance: (step: number) => void
  study: () => void
}) {
  const inbox = record.name === 'Inbox',
    tau = record.name === 'τ²-Bench'
  const events = [
    ['创建计划', `${record.name} · ${record.scope} · ${record.time ? `每日 ${record.time}` : '立即执行'}`],
    ['分发给原生运行器', tau ? 'τ² 双角色：solver 与 user_simulator' : `加载 ${record.name} 的题单与运行配置。`],
    [
      inbox ? '读取原生评分' : tau ? '核对离线验收' : '回收批次记录',
      inbox
        ? 'INBOX-01 · 模型回答「回复邮件」，与标准答案完全一致，1 / 1 通过。'
        : tau
          ? '20 / 20 个基线通过离线探针检查。评测计划可在评测中心查看。'
          : `${record.name} 的示例队列已完成分发与回收。`,
    ],
  ]
  return (
    <div className="rs-scene">
      <div className="dispatch-trace scroll">
        <h2>
          <span data-orb-seat />
          {record.name} · 调度轨迹
          <button className="btn" onClick={back}>
            <ArrowRight />
            返回批次
          </button>
        </h2>
        <p>{record.id} · 批量演示</p>
        {events.map(([label, body], i) => (
          <button key={label} onClick={() => select(i)} aria-expanded={event === i}>
            <Check />
            {label}
            {i === event && <small>{body}</small>}
          </button>
        ))}
        <a
          download={record.id + '.json'}
          href={'data:application/json;charset=utf-8,' + encodeURIComponent(JSON.stringify({ record, events }, null, 2))}
        >
          <Download />
          下载调度记录
        </a>
        <button className="btn" onClick={study}>
          复盘 TodoList 零分记录
        </button>
      </div>
    </div>
  )
}
