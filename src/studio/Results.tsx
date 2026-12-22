import { useState } from 'react'
import { ArrowLeft, ArrowRight, Check, ChevronDown, Download, Route, X } from 'lucide-react'
import replay from '../data/traceRecords.json'

// 同一份 GLM 回答在两个操作预算下执行。生成用量只记一次，执行轨迹和原生评分分别保存。
const { records, review } = replay
const [limited, full] = records
type Trial = Omit<(typeof records)[number], 'lines'> & { lines: { label: string; body: string; items?: string }[] }
const titles = ['最多 3 次调用', '最多 4 次调用']
const checks = ['任务内容', '完成状态', '清单顺序']
const labels = ['查看记录', '筛出零分', '读取指标', '通读轨迹', '定位原因', '放开第 4 步', '复盘结论']
function Metrics({ trial }: { trial: Trial }) {
  const m = trial.metrics
  const pairs = [
    ['生成用时', `${trial.seconds} s`],
    ['轨迹步数', m.steps],
    ['工具调用', m.tool_calls],
    ['总 tokens', m.total_tokens],
    ['输入 / 输出', `${m.uncached_input_tokens} / ${m.output_tokens}`],
    ['费用', m.cost_usd === null ? '未计价' : `$${m.cost_usd}`],
  ]
  return (
    <dl className="trial-metrics">
      {pairs.map(([key, value]) => (
        <div key={key}>
          <dt>{key}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  )
}
function Transcript({ trial, cursor, pick }: { trial: Trial; cursor: number; pick: (n: number) => void }) {
  const row = trial.lines[cursor]
  return (
    <div className="rs-replay">
      <div className="read-chain">
        {trial.lines.map(({ label }, i) => (
          <button key={i} aria-pressed={cursor === i} onClick={() => pick(i)}>
            <span>{i + 1} · </span>
            {label}
          </button>
        ))}
      </div>
      <div className="read-line scroll" key={cursor}>
        {row.items ? (
          <>
            <b>
              工具返回 · {row.label} {row.body !== '{}' && JSON.parse(row.body).title}
            </b>
            <ol className="read-items">
              {Object.entries(JSON.parse(row.items) as Record<string, boolean>).map(([title, done], i) => (
                <li key={title} data-done={done}>
                  <span>{i + 1}</span>
                  {title}
                  {done && <Check />}
                </li>
              ))}
            </ol>
            <details>
              <summary>查看参数和返回值</summary>
              <pre>
                {row.body} → {row.items}
              </pre>
            </details>
          </>
        ) : (
          <>
            <b>{row.label === '回复' ? '模型原文' : '用户指令'}</b>
            <pre>{row.body}</pre>
          </>
        )}
      </div>
    </div>
  )
}
// 与 Studio 一致，get_results 提供 case/trial 下标，get_trajectory 按相同批次读取轨迹。
function Reading({ trial, step, cite }: { trial: Trial; step: number; cite: (t: Trial, i: number) => void }) {
  const m = trial.metrics
  const result = {
    batch: trial.batch,
    case: 0,
    trial: 0,
    reward: trial.reward,
    passed: trial.reward === 1,
    steps: m.steps,
    tool_calls: m.tool_calls,
  }
  const page = trial.lines.map((l, i) => `${i + 1} 〔${l.label}〕${l.body}${l.items ? '\n〔结果〕' + l.items : ''}`).join('\n')
  const sources = [
    ['adam_list_runs', '查找历史批次', records.map((t) => `${t.batch} · ${t.metrics.model}`).join('\n')],
    ['adam_get_results', '读取原生评分', JSON.stringify(result, null, 2)],
    ['metrics.json', '读取试次用量', JSON.stringify(m, null, 2)],
    ['adam_get_trajectory', '读取完整轨迹', page],
  ]
  const index = Math.min(step, 3)
  // 读到哪一项，就把原始字段带进会话。展开上方工具还能核对完整返回。
  const excerpt =
    step === 1
      ? `reward: ${trial.reward}   ·   passed: ${trial.reward === 1}`
      : step === 2
        ? `steps: ${m.steps}   ·   tool_calls: ${m.tool_calls}\noutput_tokens: ${m.output_tokens}   ·   total_tokens: ${m.total_tokens}`
        : step === 3
          ? `调用序列 · ${trial.lines
              .slice(2)
              .map((l) => l.label)
              .join(' → ')}`
          : ''
  const evidence = (t: Trial, n: number, label: string) => (
    <button className="read-cite" onClick={() => cite(t, n)}>
      {label} ↗
    </button>
  )
  return (
    <>
      <div className="user-wrap">
        <div className="message user">
          <p>
            {step === 0
              ? '清单得分不一样，帮我查一下这两条记录。'
              : step === 5
                ? '再给一次工具调用，结果会变吗？'
                : step === 6
                  ? '给我一个复盘结论。'
                  : trial === limited
                    ? '为什么得了 0 分？帮我读一下指标和轨迹。'
                    : '读一下这条记录，核对操作和得分。'}
          </p>
        </div>
      </div>
      <div className="read-sources">
        {sources.slice(0, index + 1).map(([tool, label, text], i) => (
          <details key={tool}>
            <summary>
              <Check />
              {label}
              <code>{tool}</code>
              <ChevronDown />
            </summary>
            <pre>{text}</pre>
            {i === 3 && <small>{trial.batch} · case 0 · trial 0</small>}
          </details>
        ))}
      </div>
      {excerpt && <pre className="read-excerpt">{excerpt}</pre>}
      <div className="message reply">
        {step === 0 ? (
          <p>同一份模型回答，分别按 3 次和 4 次调用上限执行。一次得 0 分，一次得 1 分。先核对失分项。</p>
        ) : step === 5 ? (
          <p>
            第 4 次调用执行了 {evidence(full, 5, 'pending_first')}。「测试登录」从第 2
            项移到末尾，两条待办都排在前面。顺序检查通过，得分从 0 变成 1。
          </p>
        ) : step === 6 ? (
          <>
            <p>
              <b>差在最后一次排序。</b>模型已经给出了四个操作。允许执行第 4 步，三项检查就能全部通过。
            </p>
            <details open className="model-review">
              <summary>查看 {m.model} 的复盘原文</summary>
              <p>{review.split('`').map((text, i) => (i % 2 ? <code key={i}>{text}</code> : text))}</p>
            </details>
          </>
        ) : trial === full ? (
          <p>
            共 {m.steps} 步，调用 {m.tool_calls} 次，使用 {m.total_tokens} tokens。{evidence(full, 4, '移除旧任务')}之后，
            {evidence(full, 5, '待办优先')}把已完成项移到了末尾。三项检查全部通过。
          </p>
        ) : step === 1 ? (
          <p>
            任务内容和完成状态都对，只有<b>清单顺序</b>未通过。评分器要求三项都满足，所以得了 0 分。
          </p>
        ) : step === 2 ? (
          <p>
            模型输出了 4 个操作。指标里记录了{' '}
            <b>
              {m.steps} 步轨迹、{m.tool_calls} 次调用
            </b>
            。前两步是题面和回复，接着看实际执行到哪一步。
          </p>
        ) : step === 3 ? (
          <p>
            {evidence(limited, 1, '模型原文')}里有排序指令。实际轨迹到{evidence(limited, 4, '删除同步进度')}
            就结束了，已完成的「测试登录」还在两条待办之间。
          </p>
        ) : (
          <p>
            <b>调用上限是 3 次。</b>
            {evidence(limited, 4, '第 3 次调用')}删除了旧任务。{evidence(limited, 1, '回复中的第 4 个操作')}受限跳过，顺序检查失分。
          </p>
        )}
      </div>
    </>
  )
}
export function Trace({
  step,
  advance,
  back,
  prepare,
}: {
  step: number
  advance: (n: number) => void
  back: () => void
  prepare: (values: string[]) => void
}) {
  const [manual, set] = useState<{ step: number; trial: Trial; cursor: number }>()
  const trial = manual?.step === step ? manual.trial : step === 0 || step >= 5 ? full : limited
  const cursor = manual?.step === step ? manual.cursor : step === 2 ? 1 : trial.lines.length - 1
  function cite(t: Trial, n: number) {
    set({ step, trial: t, cursor: n })
  }
  function choose(t: Trial) {
    set({ step: 3, trial: t, cursor: t.lines.length - 1 })
    advance(3)
  }
  function go(n: number) {
    set(undefined)
    advance(n)
  }
  const next = trial !== limited && step === 3 ? 1 : step + 1
  return (
    <div className="rs-scene">
      <div className="rs-trace">
        <section className="eval-content scroll" key={trial.id}>
          <div className="ev-heading">
            <h1>运行记录</h1>
            <span className="ev-tag">TodoList</span>
            <div className="spacer" />
            <button className="btn" onClick={back}>
              <ArrowLeft />
              返回批次
            </button>
            <a
              className="btn"
              download={`trace-${trial.id}.json`}
              href={'data:application/json;charset=utf-8,' + encodeURIComponent(JSON.stringify(trial, null, 2))}
            >
              <Download />
              下载轨迹
            </a>
          </div>
          <div className="rs-records">
            {records.map((t, i) => (
              <button key={t.id} className="ev-history" aria-pressed={trial === t} onClick={() => choose(t)}>
                <span>
                  <b>{titles[i]}</b>
                  <small>
                    {t.id} · {t.metrics.model}
                  </small>
                </span>
                <span className="ev-reward" data-score={t.reward ? 'full' : 'zero'}>
                  {t.reward}
                </span>
              </button>
            ))}
          </div>
          <div className="ev-trials rs-trial">
            <div className="trial-head">
              <h3>日志与轨迹</h3>
              <code>{trial.branch}</code>
              <div className="spacer" />
              <small>{trial.id}</small>
            </div>
            <Metrics trial={trial} />
            <Transcript trial={trial} cursor={cursor} pick={(n) => cite(trial, n)} />
            <div className="trial-tests">
              {Object.values(trial.checks).map((ok, i) => (
                <span key={i} className={ok ? 'valid' : 'error'}>
                  {ok ? <Check /> : <X />}
                  {checks[i]}
                </span>
              ))}
            </div>
          </div>
        </section>
        <aside className="assistant rs-chat">
          <div className="panel-head">
            <h2>
              <span data-orb-seat />
              Adam
            </h2>
            <span className="trace-note">{trial.id}</span>
          </div>
          <div className="conversation scroll" key={step + trial.id}>
            <Reading step={step} trial={trial} cite={cite} />
          </div>
          <div className="chat-foot">
            <button className="btn primary" onClick={() => (step === 6 ? prepare(['TodoList', '精简清单 · 4 次调用']) : go(next))}>
              <Route />
              {step === 6 ? '用 4 次调用配置评测' : next === 1 ? '让 Adam 复盘零分试次' : labels[next]}
              <ArrowRight />
            </button>
          </div>
        </aside>
      </div>
    </div>
  )
}
