/**
 * 批次详情页：一个批次的进度、通过率、逐题结果表，以及每道题的"日志与轨迹"弹层。
 * 由 EvaluationCenter 在 section 是批次编号时渲染（key 取 section，换一个批次就重新挂载）。
 *
 * 所有请求都带 benchmark 参数，值来自运行记录里这个批次对应的那一行（props.history 中 id 等于 uid 的记录）。
 * 批次编号只在所属评测内唯一，后端按 benchmark 定位 benchmarks/<评测>/output/batches/<batch_id>/，所以运行记录没到之前不发详情请求。
 * 用到的接口：
 * - GET /api/evaluations/batches/<id>?benchmark=<评测>：批次详情（evaluation.ts 的 Batch）。
 *   批次还在运行时轮询；
 * - POST /api/evaluations/batches/<id>/stop?benchmark=<评测>：停止派发，返回最新的批次详情（见 cancel 的说明）；
 * - GET /api/evaluations/batches/<id>/trace/<任务下标>/<试次下标>?benchmark=<评测>：一个试次的工具名序列 { tools }；
 * - GET /api/evaluations/batches/<另一个 id>?benchmark=<评测>：读取被选作"对比基线"的批次。
 * 基线候选由 evaluation.ts 的 comparable() 从 props.history 里筛出来。
 */
import { useEffect, useState } from 'react'
import { ArrowRight, CircleCheck, Copy, Download, FileText, Square } from 'lucide-react'
import { errorText, request } from '../environment'
import { Choice } from './Choice'
import { BudgetTable, duration } from './RunBudget'
import { Sheet } from './EvaluationSheet'
import { TaskLink } from './TaskBrief'
import { comparable, download, live, percent, scopes, states, tally, valid, when, type Batch, type Case, type HistoryRow, type Pair, type Trial } from './evaluation'

/** 试次是否因为到达答题时限而结束。
 * 这样的试次按失败计，界面上写作"答题超时"。
 */
const timedOut = (t: Trial) => t.error === 'AgentTimeoutError'

/** 没有有效成绩时显示的原因：优先用启动诊断 issue（如"终端启动失败"）；有 error 写"执行异常"，否则写"评分缺失"。 */
function issue(t: Trial) {
  return t.issue || (t.error ? '执行异常' : '评分缺失')
}

/**
 * 一个试次的得分。
 * withStatus 为 false 时只显示数值；为 true 时附带结论（通过 / 未通过 / 部分得分 / 答题超时）。
 * 例：真实批次里的一个试次是 { reward: 0.0, error: 'AgentTimeoutError', passed: false }，显示数值 0 加"答题超时"。
 * 没有有效成绩（valid 为 false）时显示原因；reward 为 null 时显示"未评分"，超时的写"答题超时"。
 */
function Reward({ trial, withStatus = false }: { trial: Trial; withStatus?: boolean }) {
  const value = trial.reward
  if (withStatus && !valid(trial)) return <span className="ev-missing">{issue(trial)}</span>
  if (value == null) return <span className="ev-missing">{withStatus && timedOut(trial) ? '答题超时' : '未评分'}</span>
  const score = value === 1 ? 'full' : value === 0 ? 'zero' : 'partial'
  const label = timedOut(trial) ? '答题超时' : trial.passed ? '通过' : value === 0 ? '未通过' : '部分得分'
  return <span className="ev-reward" data-score={score} title={timedOut(trial) ? '答题超时，计为未通过' : undefined}>
    {value}{withStatus && <span>{label}</span>}
  </span>
}

/** 一道题的评测结果：没有这一行时是 '—'；还没有试次时显示任务状态；有试次时逐个显示得分。 */
function outcome(row?: Case) {
  if (!row) return '—'
  if (!row.results.length) return states[row.status]
  return <span className="ev-rewards">
    {row.results.map(t => <Reward key={t.trial} trial={t} withStatus />)}{/* 任务记为 error，但已有的试次都有成绩（例如重复次数没跑满）：再标一句"结果不完整"。 */}
    {row.status === 'error' && row.results.every(valid) && <span className="ev-missing">结果不完整</span>}
  </span>
}

/** 一行"标签 + 可复制的值"：复制成功后按钮变成"已复制"，失败时提示手动复制。
 * 用于各种编号和交付目录。
 */
function CopyValue({ label, value }: { label: string; value: string }) {
  const [copied, set] = useState('')
  return <div className="copy-value"><span>{label}</span><code>{value}</code>
    <button title={`复制${label}`} onClick={async () => { try { await navigator.clipboard.writeText(value); set('已复制') } catch { set('请手动复制') } }}>{copied || <Copy />}</button></div>
}

/**
 * 一道题的"日志与轨迹"弹层：batch.cases[index] 的每个试次一节，外加运行时间线和各种编号。
 * index 是这道题在 batch.cases 里的下标。
 * 标题优先用题集里的题名（batch.suite.pairs 中 task 相同的那一条），找不到时用题号。
 * 工具调用序列按需读取，只有两个条件都满足才有这一节：评测适配器声明了 'tools' 能力（batch.capabilities 含 'tools'），并且这个试次有步骤数。
 * 第一次展开时才请求，结果按试次下标缓存在 tools 里。
 */
function TrialSheet({ batch, index, close }: { batch: Batch; index: number; close: () => void }) {
  const row = batch.cases[index], pair = batch.suite.pairs.find(p => p.task === row.task)
  const [tools, setTools] = useState<Record<number, string[]>>({})
  // 读取第 i 个试次的工具名序列。
  // 后端只返回工具名（每个最多 64 个字符，最多 2000 个），不含命令参数和输出。
  async function trace(i: number) {
    try {
      const data = await request<{tools: string[]}>(`evaluations/batches/${batch.id}/trace/${index}/${i}?benchmark=${encodeURIComponent(batch.benchmark)}`)
      setTools(prev => ({ ...prev, [i]: data.tools.length ? data.tools : ['无工具调用'] }))
    } catch (e) { setTools(prev => ({ ...prev, [i]: [errorText(e)] })) }
  }
  return <Sheet title={pair?.title || row.task} className="trial-sheet" close={close}><div className="dialog-content scroll ev-trials">{/* 说明行：原题写"原题"；分支写题集里的改动说明（没有条目时写"分支"）。
    后面是模型的展示名。 */}
    <p>{row.kind === 'original' ? '原题' : pair?.summary || '分支'} · {batch.labels.model}</p>
    {row.reason && row.results.every(valid) && <p className="error">{row.reason}</p>}
    {row.results.map((t, i) => {
      const elapsed = t.started_at && t.finished_at ? Math.round((Date.parse(t.finished_at) - Date.parse(t.started_at)) / 1000) : null
      const allowance = row.budget?.values.timeout_sec ?? row.timeout
      return <section key={t.trial} className="trial-section">
        <div className="trial-head"><h3>{row.results.length > 1 ? `试次 ${i + 1}` : '评测结果'}</h3><Reward trial={t} withStatus /></div>{/* 超时的说明：时限取这道题生效预算里的 timeout_sec（没有预算时用题集条目的 timeout），并提醒总用时还包括环境准备和验收。 */}
        {timedOut(t) && <p>{allowance != null && `答题时限为 ${duration(allowance)}，`}超时计为未通过。总用时还包括环境准备和验收。</p>}
        {!valid(t) && <p>本次执行没有有效成绩，不计入通过率。</p>}{/* 指标只显示有值的项：评测自行执行的批次里 steps、tool_calls 等是 null，就不显示。 */}
        <dl className="trial-metrics">{[['总用时', elapsed == null ? null : duration(elapsed) || '不足 1 秒'], ['步骤', t.steps], ['工具调用', t.tool_calls], ['输入 tokens', t.input_tokens], ['输出 tokens', t.output_tokens]].map(([label,value]) =>
          value != null && <div key={label}><dt>{label}</dt><dd>{value.toLocaleString('zh-CN')}</dd></div>)}</dl>
        {t.tests?.tests != null && <div className="trial-tests"><b>原生测试 · {t.tests.tests} 项</b><span className="valid">通过 {t.tests.passed ?? 0}</span><span className={t.tests.failed ? 'error' : ''}>失败 {t.tests.failed ?? 0}</span><span>跳过 {t.tests.skipped ?? 0}</span></div>}
        {!!t.receipts?.length && <div className="trial-stages"><h4>阶段提交</h4>{[...new Set(t.receipts.map(r => r.stage))].map(stage => {
          const attempts = t.receipts!.filter(r => r.stage === stage)
          return <div key={stage}><b>第 {stage} 阶段</b>{attempts.map((r, n) => <span key={n} className={r.accepted ? 'valid' : 'muted'}>{n + 1} · {r.accepted ? '通过' : '退回'}</span>)}</div>
        })}</div>}
        {!!t.artifacts?.length && <details open><summary>交付文件 · {t.artifacts.length}</summary>
          <div className="trial-files">{t.artifacts.map(file => <div key={file}><FileText />{file}</div>)}</div>
          {t.artifact_dir && <CopyValue label="保存目录" value={t.artifact_dir} />}
        </details>}{/* 工具调用序列。
          capabilities.includes('tools')：例如某评测的适配器声明了 "tools"，它的批次就有这一节；另一个评测的适配器没有声明，它的批次即使试次有步骤数也不显示。
          !!t.steps 再排除没有记录步骤的试次。 */}
        {batch.capabilities.includes('tools') && !!t.steps && <details onToggle={e => { if (e.currentTarget.open && !tools[i]) trace(i) }}>
          <summary>工具调用序列</summary><ol className="trial-tools">{(tools[i] || ['读取中…']).map((tool,n) => <li key={n}>{tool}</li>)}</ol></details>}
      </section>
    })}{/* 运行时间线：events 里的每个状态加时间。
      出错而试次是答题超时时写"答题超时"而不是"异常"。 */}
    <details open={!row.results.length}><summary>运行时间线</summary><ol className="trial-timeline">{row.events.map((e,i) => <li key={i}><time>{when(e.at)}</time>{e.state === 'error' && row.results.some(timedOut) ? '答题超时' : states[e.state] || e.state}</li>)}</ol></details>{/* 任务、分支、运行编号和每个试次的编号，都可以复制。 */}
    <details><summary>任务与运行编号</summary><CopyValue label="任务" value={row.task} />{row.branch && <CopyValue label="分支" value={row.branch} />}
      {row.run_id && <CopyValue label="运行编号" value={row.run_id} />}{row.results.map(t => <CopyValue key={t.trial} label="试次" value={t.trial} />)}</details>
  </div></Sheet>
}

/** 通过率之差，单位是百分点（pp）：(value − base) × 100，保留一位小数，正数带 + 号。
 * 任一方没有有效成绩时是 '—'。
 */
function delta(value: number | null, base: number | null) {
  if (value === null || base === null) return '—'
  const d = +((value - base) * 100).toFixed(1)
  return `${d > 0 ? '+' : ''}${d} pp`
}

/**
 * 批次详情。
 * props：uid 是批次编号；history 是运行记录（GET /api/evaluations/batches 的全部行）；
 * choices 是当前评测的分支目录，只在已加载的 options 属于这个批次的评测时才有内容，否则是空数组。
 * 轮询：state 是 running 或 stopping（evaluation.ts 的 live）时每 3 秒重新读取详情；请求失败 8 秒后再试；
 * 卸载时取消请求并清掉定时器。
 */
export function BatchResults({ uid, history, choices }: { uid: string; history: HistoryRow[]; choices: Pair[] }) {
  const [data, setData] = useState<Batch>(), [reference, compare] = useState<Batch>(), [error, fail] = useState('')
  const [detail, show] = useState<number>(), [stopping, stop] = useState(false)
  // 批次归属于某个评测，读取时要带上；所属评测来自运行记录列表里 id 等于 uid 的那一行。
  // history 还没到时 benchmark 是 undefined，下面的 effect 直接返回，不发详情请求。
  const owned = history.find(r => r.id === uid)
  const benchmark = owned?.benchmark
  // 批次接口共用的两段：路径里的编号，以及查询串里的所属评测。
  // /stop 这类子路径接在路径后面、查询串之前。
  const path = 'evaluations/batches/' + encodeURIComponent(uid)
  const query = benchmark ? '?benchmark=' + encodeURIComponent(benchmark) : ''
  const endpoint = path + query
  useEffect(() => {
    if (!benchmark) return
    const ctl = new AbortController()
    let timer: number
    // 读一次详情：成功且批次还在跑，3 秒后再读；失败 8 秒后重试。
    async function refresh() {
      try {
        const next = await request<Batch>(endpoint, undefined, ctl.signal)
        setData(next); fail('')
        if (live(next.state)) timer = window.setTimeout(refresh, 3000)
      } catch (e) { if (!ctl.signal.aborted) { fail(errorText(e)); timer = window.setTimeout(refresh, 8000) } }
    }
    refresh()
    return () => { ctl.abort(); clearTimeout(timer) }
  }, [endpoint, benchmark])
  /** 选择对比基线：空串表示不对比；否则读取那个批次的详情，它同样按自己的评测定位。 */
  async function select(other: string) {
    if (!other) return compare(undefined)
    try { compare(await request<Batch>(`evaluations/batches/${encodeURIComponent(other)}?benchmark=${encodeURIComponent(history.find(r => r.id === other)!.benchmark)}`)); fail('') }
    catch (e) { fail(errorText(e)) }
  }
  /**
   * 确认停止派发。
   * 后端的接口是 POST /api/evaluations/batches/<id>/stop?benchmark=<评测>：已提交的运行继续跑完，没轮到的任务记为 cancelled，返回最新的详情。
   * 子路径 /stop 必须接在查询串之前，否则它会成为 benchmark 参数值的一部分，请求也就落到只有 GET 的详情接口上。
   */
  async function cancel() {
    try { setData(await request<Batch>(path + '/stop' + query, {})); stop(false); fail('') }
    catch (e) { fail(errorText(e)) }
  }
  // 详情还没到。
  // 运行记录里找不到这个编号，说明列表旧了；否则显示错误或"读取中"。
  if (!data) {
    if (history.length && !owned) return <p className="ev-wide empty">运行记录不存在，请刷新列表。</p>
    return <p className="ev-wide empty">{error || '正在读取运行记录…'}</p>
  }
  // 基线候选：运行记录里与本批次可比较（comparable）的批次，再要求它的版本正好是本批次所用框架的基线版本。
  const refs = history.filter(r => comparable(data, r) && r.version?.commit === data.baseline)
  // 进度：completed、error、cancelled 三种状态的任务数之和是已结束的任务数。
  const running = live(data.state)
  const total = data.cases.length
  const completed = data.cases.filter(c => c.status === 'completed').length
  const failed = data.cases.filter(c => c.status === 'error').length
  const skipped = data.cases.filter(c => c.status === 'cancelled').length
  const finished = completed + failed + skipped
  // 全部通过：批次已完成，每道题都有试次，试次数等于重复次数，并且每个都通过。
  const allPassed = data.state === 'completed' && total > 0 && completed === total &&
    data.cases.every(c => c.results.length === data.config.repeats && c.results.every(t => t.passed === true))
  // 按范围分别统计原题和分支的通过率（tally）；选了对比基线时，再算与基线通过率之差。
  const summary = ['original','branch'].filter(k => data.scope === 'both' || k === data.scope).map(kind => {
    const totals = tally(data.cases.filter(c => c.kind === kind))
    const baseline = reference ? tally(reference.cases.filter(c => c.kind === kind)).score : null
    return { kind, ...totals, baseline, delta: delta(totals.score, baseline) }
  })
  return <section className="ev-wide eval-content scroll">{/* 标题行：批次状态；还在 running 时可以"停止派发"（进入 stopping 后按钮消失）；"导出结果"把详情连同按范围的汇总和基线编号存成 JSON。 */}
    <div className="ev-heading"><h1>{data.suite.name}</h1><span className="ev-tag">{states[data.state]}</span><div className="spacer" />
      {data.state === 'running' && <button className="btn" onClick={() => stop(true)}><Square />停止派发</button>}
      <button className="btn" onClick={() => download({ ...data, summary, baseline_id: reference?.id }, data.id)}><Download />导出结果</button></div>{/* 副标题是批次记录自带的运行身份：评测的展示名、版本（没有版本时是框架）的展示名、模型、范围、重复次数、并发数和提交时间。 */}
    <p className="ev-sub">{data.benchmark_label} · {data.version ? `${data.version.label} · ${data.version.commit.slice(0, 7)}` : data.labels.harness} · {data.labels.model} · {scopes[data.scope]} · 重复 {data.config.repeats} 次 · 并发 {data.concurrency} · {when(data.created)}</p>{/* 进度区：运行中显示进度条；结束后显示通过率，原题和分支分开（summary），选了基线时附上与基线之差。 */}
    <div className="ev-progress" role="status">
      {running ? <>
        <span>任务进度 <b>{finished} / {total}</b></span>
        <progress aria-label="任务进度" value={finished} max={total || 1} />
      </> : allPassed ? <span className="valid"><CircleCheck />{total} 项任务全部通过</span>
        : <span>已完成 {completed} / {total} 项任务</span>}
      {failed > 0 && <span className="error">异常 {failed} 项</span>}
      {skipped > 0 && <span className="muted">已跳过 {skipped} 项</span>}
      {summary.map(s => <span key={s.kind} className="ev-rate">
        {s.kind === 'original' ? '原题' : '分支'}通过率 <b className={allPassed ? 'valid' : ''}>{percent(s.score)}</b>
        <small>{s.scored ? `通过 ${s.passed} / ${s.scored}` : '暂无有效成绩'}</small>
        {reference && <strong>较基线 {s.delta}</strong>}
      </span>)}
    </div>{/* 只有模型开放预算的批次才有 budget_key 和逐题预算，才显示这张表。 */}
    {data.budget_key && <details><summary>逐题生效参数与来源</summary><BudgetTable plan={data} /></details>}{/* 对比基线下拉：候选只有 refs。
      选了基线就把它的详情读进来（select），结果表随之多一列"基线版本"。 */}
    {!!refs.length && <div className="ev-compare">对比基线<Choice label="对比基线" options={[{ value: 'none', label: '不对比' }, ...refs.map(b => ({ value: b.id, label: `基线版本 · ${when(b.created)}`, detail: b.id }))]} value={reference?.id || 'none'} change={v => select(v === 'none' ? '' : v)} /></div>}{/* 本批次不是基线版本，但还没有可比较的基线批次跑完：说明为什么看不到对比。 */}
    {!refs.length && data.version && data.version.commit !== data.baseline && <p className="ev-note">仅在本批次与同题集、同模型、同预算的基线版本批次都完成后展示提升。</p>}
    {error && <p className="error">{error}</p>}{/* 结果表，每道题一行。
        题目名优先用批次自带题集里的条目；它没有标题时，再到当前分支目录（choices）里找同一个分支的条目。 */}
    <div className="ev-table-wrap"><table className="ev-table"><thead><tr><th>任务</th><th>范围</th>{reference && <th>基线版本</th>}<th>评测结果</th><th>详情</th></tr></thead>
      <tbody>{data.cases.map((row, i) => {
        const prior = reference?.cases.find(c => c.branch === row.branch && c.kind === row.kind)
        const saved = data.suite.pairs.find(p => p.task === row.task)
        const pair = saved?.title ? saved : choices.find(p => p.branch === saved?.branch)
        return <tr key={i}><td>{pair ? <TaskLink pair={pair} /> : <b>{saved?.title || row.task}</b>}</td><td>{row.kind === 'original' ? '原题' : '分支'}</td>
          {reference && <td>{outcome(prior)}</td>}
          <td>{outcome(row)}</td><td><button className="link" onClick={() => show(i)}>日志与轨迹 <ArrowRight /></button></td></tr>
      })}</tbody></table></div>
    <p className="ev-note">在时限内完成且原生评分为 1 才算通过。答题超时计为未通过，环境启动失败不计入通过率。</p>{/* "日志与轨迹"弹层和停止派发的确认框都由本地状态控制。 */}
    {detail !== undefined && <TrialSheet batch={data} index={detail} close={() => show(undefined)} />}
    {stopping && <Sheet title="停止派发新任务" close={() => stop(false)}><div className="dialog-content ev-confirm"><p>已提交的运行将继续完成，未派发的任务会被跳过。</p>
      {error && <p className="error">{error}</p>}
      <div className="eval-actions"><button className="btn" onClick={() => stop(false)}>返回</button><button className="btn primary" onClick={cancel}>确认停止派发</button></div></div></Sheet>}
  </section>
}
