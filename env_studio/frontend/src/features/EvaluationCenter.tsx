/**
 * 评测中心：选评测 → 选执行框架与模型 → 选范围和题集 → 检查计划 → 提交批次 → 看运行记录。
 *
 * App 始终同时挂着环境编辑器和评测中心两个面板，靠 workspace store 的 evaluating 切换，所以本文件的组件在用户编辑环境时也一直挂载着：
 * - Navigation：顶栏的两个切换按钮，环境编辑器那一侧也用它；
 * - EvaluationCenter：评测中心面板，负责取数和视图切换。
 *   视图由 store 的 section 决定，它来自 URL 的 #evaluations/<section>：空串是配置页，'history' 是运行记录，其余值是批次编号，交给 BatchResults；
 * - Setup：配置页。
 *   左侧"运行配置"，右侧题集概览；把用户的选择整理成请求体，检查计划、提交批次。
 *
 * 数据都来自后端 /api/evaluations：
 * - GET /benchmarks：可运行的评测，benchmark 为空时用它取第一个；
 * - GET /options?benchmark=<评测>：题集、分支目录和运行方式，全部是评测适配器的声明；
 * - POST /plan、POST /batches：检查计划、提交批次（都在 Setup 里）；
 * - GET /batches：运行记录，跨全部评测。
 * URL 的 ?task=<分支>[&view=original|variant] 是题目的深链接，options 到达后打开对应的 TaskBrief。
 *
 * 按声明渲染：本文件不认识任何评测、执行框架或模型的名字。
 * 每个控件只在评测声明了对应的可选项时才出现，名称一律用后端给的展示名（label）。
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { ArrowLeft, ArrowRight, Check, CircleHelp, Download, FlaskConical, Gauge, GitBranch, History, Play, Settings2, SlidersHorizontal } from 'lucide-react'
import { errorText, request } from '../environment'
import { submitted } from '../stores/cards'
import { endReview, switchPanel, showRuns, showSetup, closeTask, inspectTask, useWorkspace, type RequestSelection } from '../stores/workspace'
import { SuiteEditor } from './SuiteEditor'
import { Choice } from './Choice'
import { Sheet } from './EvaluationSheet'
import { AssistantOrb } from './AssistantOrb'
import { UpdateCenter } from './UpdateCenter'
import { BudgetTable, RunBudget, duration } from './RunBudget'
import { BatchResults } from './BatchResults'
import { ConfigHelp, TaskBrief, TaskLink } from './TaskBrief'
import { download, kinds, scopes, states, when, type Benchmark, type BudgetValues, type HistoryRow, type Options, type Pair, type Plan, type RunProfile } from './evaluation'
import './evaluation.css'

/** 顶栏：在"环境编辑器"和"评测中心"之间切换，aria-current 标出当前所在的一面。 */
export function Navigation() {
  const evaluation = useWorkspace(s => s.evaluating)
  return <><div className="brand"><img src="/adam-studio.svg?v=wordmark" width="136" height="18" alt="Adam Studio" /></div>
    <UpdateCenter />
    <nav className="studio-nav" aria-label="工作区">
      <button onClick={() => switchPanel(false)} aria-current={!evaluation ? 'page' : undefined}><SlidersHorizontal />环境编辑器</button>
      <button onClick={() => switchPanel(true)} aria-current={evaluation ? 'page' : undefined}><FlaskConical />评测中心</button>
    </nav></>
}

/** 生成 1 到 max 的选项，如 counts(4) 是 [{ value: '1', label: '1' }, …, { value: '4', label: '4' }]。 */
const counts = (max: number) => Array.from({ length: max }, (_, i) => ({ value: String(i + 1), label: String(i + 1) }))

/**
 * 运行配置页：左侧是配置项，右侧是题集概览。
 * options 来自 GET /api/evaluations/options，每一项控件只在评测声明了可选项时才出现：
 * - 执行框架：options.profiles.length > 1 才显示。
 *   只声明一种运行方式的评测（例如评测自行执行）没有这一项。
 * - 框架版本：当前框架的 versions 不为 null 才显示；items 为空时下拉禁用，并提示"尚未登记任何框架版本"。
 * - 模型：当前框架的 models.length > 1 才显示。
 * - 重复次数、并发数：repeats_max、concurrency_max 大于 1 才显示，选项是 1 到上限。
 * - 评测范围：当前框架的 scopes 多于一项才显示。
 * - 预算面板：当前模型的 budget 不为 null 才显示（下面的 adjustable）；否则显示"按评测自身的配置运行"的说明，题集表格的时限一栏写"由评测规定"。
 * 例：某评测只声明一种运行方式，没有版本，只有一个模型，scopes 是 ['branch']，repeats_max 是 1、concurrency_max 是 4。
 * 它的配置页只有评测项目、评测集和并发数三项可操作，预算位置是一段说明文字。
 *
 * 对外的副作用：把当前配置发布到 workspace store 的 configured（助手发起评测时拿它当默认配置），
 *   以及 POST evaluations/plan 与 evaluations/batches 两个请求。
 */
function Setup({ options, update, warn }: { options: Options; update: (o: Options) => void; warn: (message: string) => void }) {
  const selection = useWorkspace(s => s.selection)
  // 选中的题集。
  // 默认取第一个：有发布题集时就是它，否则是"当前题单"。
  const [id, setId] = useState(options.suites[0].id)
  // 本批实际运行的分支编号。
  // undefined 表示直接用题集自己的 pairs，也就是没有"本批调整"。
  const [ids, setIds] = useState<string[]>()
  // 题集自己的条目。
  // id 在 options 里找不到时（例如刚被删掉）落回第一个。
  const original = options.suites.find(s => s.id === id) || options.suites[0]
  // 发给后端的题集：没有本批调整时就是 original；有调整时按分支编号从分支目录（choices）取回条目。
  // 目录里已经不存在的分支会被丢掉，下面的 missingBranches 据此提示用户。
  const suite = useMemo(() => {
    if (!ids) return original
    const entries = new Map(options.choices.map(p => [p.branch, p]))
    return { ...original, pairs: ids.flatMap(b => entries.get(b) || []) }
  }, [original, ids, options.choices])
  // 初始值全部取第一个声明的运行方式，与后端在请求留空时取第一项的规则一致。
  const first = options.profiles[0]
  const [harness, setHarness] = useState(first.harness)
  const profile = options.profiles.find(p => p.harness === harness) || first
  const [model, setModel] = useState(first.models[0].id)
  const chosen = profile.models.find(m => m.id === model) || profile.models[0]
  const versions = profile.versions
  const [revision, setRevision] = useState(first.versions?.baseline ?? '')
  // 这个框架支持的最宽范围：能"原题与分支"对照就取 both，否则取它声明的第一项。
  // 请求留空时后端也这样取。
  const widest = profile.scopes.includes('both') ? 'both' : profile.scopes[0]
  const [repeats, repeat] = useState(1), [concurrency, parallel] = useState(1), [scope, setScope] = useState(widest)
  // 独立启动时检查计划生成幂等号；检阅同一份计划时沿用原卡的幂等号。
  // 同一个号重复提交，后端只生成一个批次。
  const requestId = useRef('')
  const launching = useRef(false)
  const [help, setHelp] = useState(false)
  const [editing, edit] = useState(false), [busy, setBusy] = useState(false), [error, fail] = useState('')
  const [plan, preview] = useState<Plan>()
  const [checking, check] = useState(true)
  // defaults 是按最宽范围算出的一份计划，只用它的逐题预算；overrides 是用户为本批改过的预算项。
  const [defaults, setDefaults] = useState<Plan>(), [overrides, setOverrides] = useState<BudgetValues>({})
  // 模型开放预算参数（budget 不为 null）时才显示预算面板，才允许 overrides。
  const adjustable = chosen.budget !== null
  // 请求体：原样 POST 给 evaluations/plan 和 evaluations/batches。
  // 后端的 Evaluation 模型禁止多余字段。
  const config = useMemo(() => ({ benchmark: options.benchmark, suite: suite.id, branches: suite.pairs.map(p => p.branch),
    harness, model, scope, repeats, concurrency, revision: versions ? revision : null, overrides }),
    [options.benchmark, suite, harness, model, scope, repeats, concurrency, versions, revision, overrides])
  // 把当前配置发布到 workspace store。
  // 助手里"评测当前分支"的方案以它为默认配置（Assistant 请求的 selection）。
  // 没有可选分支时发布 undefined，助手这时拿不到任何默认配置。
  useEffect(() => {
    useWorkspace.setState({ configured: config.branches.length ? config : undefined })
  }, [config])
  // 从别处带着一份配置进来时，把它落到各个控件上：助手的"启动评测""调整题集"、编辑器的"评测此分支"、本页的"评测项目"下拉都走 showSetup。
  // options 必须已经是这个评测的，否则等下一次。
  // 应用完立刻清掉 selection，免得 options 重取时再应用一遍。
  useEffect(() => {
    if (!selection || selection.benchmark !== options.benchmark) return
    setId(selection.suite || options.suites[0].id); setIds(selection.branches.length ? selection.branches : undefined)
    setOverrides(selection.overrides || {})
    const declared = options.profiles.find(p => p.harness === selection.harness)
    if (declared) adopt(declared, selection)
    else {
      // 评测没有声明这个框架时（声明变过）不动框架相关的选择，只套用带进来的范围、次数和并发。
      if (selection.scope) setScope(selection.scope)
      if (selection.repeats) repeat(selection.repeats)
      if (selection.concurrency) parallel(selection.concurrency)
    }
    edit(!!selection.adjust); useWorkspace.setState({ selection: undefined })
  }, [selection, options])
  // 只在用户手动换题集、框架、模型或版本时清空预算。检阅带入的预算与配置是一套，要一起保留。
  function resetBudget() { setOverrides({}) }
  // 本批调整里有分支已经不在目录里：suite.pairs 丢了它，数量就对不上。
  const missingBranches = ids && ids.length !== suite.pairs.length
  // 读取逐题的默认预算，RunBudget 和题集表格的"时限"一栏都用它。
  // 范围固定用最宽的 widest，不随界面上的范围选择变化，所以依赖里没有 scope，切换范围不会重新请求。
  // 没有可选分支、或有分支失效时不请求。
  // 每次重跑都先取消上一次的请求，迟到的响应直接丢弃。
  useEffect(() => {
    check(true); fail(''); preview(undefined)
    if (!suite.pairs.length || missingBranches) { setDefaults(undefined); check(false); return }
    const ctl = new AbortController()
    request<Plan>('evaluations/plan', { benchmark: options.benchmark, suite: suite.id, branches: suite.pairs.map(p => p.branch), harness, model, revision: versions ? revision : null, scope: widest }, ctl.signal)
      .then(data => { if (!ctl.signal.aborted) setDefaults(data) })
      .catch(e => { if (!ctl.signal.aborted) { fail(errorText(e)); setDefaults(undefined) } })
      .finally(() => { if (!ctl.signal.aborted) check(false) })
    return () => ctl.abort()
  }, [options.benchmark, suite, harness, model, revision, versions, widest, missingBranches])
  // 记住最新的 config：计划返回时用户已经改过配置的话，就不弹出过时的确认页。
  const latest = useRef(config)
  latest.current = config
  // 任务数：每组对照在 both 范围下算原题和分支两道，其余范围算一道。
  const count = suite.pairs.length * (scope === 'both' ? 2 : 1)
  /**
   * 切换到另一个执行框架（next），并把各项选择收进它声明的范围。
   * 每个框架各自声明模型、版本、重复与并发的上限、支持的范围，所以换框架时：
   * - 模型：wanted.model 在 next.models 里才保留，否则取 next 的第一个模型。
   *   后端对不属于该框架的模型直接报错。
   * - 版本：wanted.revision，否则 next 的基线版本；没有版本声明时是空串。
   * - 重复次数、并发数：想要的值与 next 的 repeats_max / concurrency_max 取小。
   *   超限时后端拒绝整个计划。
   * - 范围：next.scopes 包含就保留，否则落回最宽范围。
   * wanted 省略时取界面当前的值。
   * 从下拉框切换框架时 wanted 为空，这时模型总是落回新框架的第一个，因为不同框架的模型列表互不相干；从 selection 进来时 wanted 是那份配置。
   */
  function adopt(next: RunProfile, wanted: Partial<RequestSelection> = {}) {
    const widest = next.scopes.includes('both') ? 'both' : next.scopes[0]
    const keep = wanted.scope ?? scope
    setHarness(next.harness)
    setModel(next.models.find(m => m.id === wanted.model)?.id || next.models[0].id)
    setRevision(wanted.revision || next.versions?.baseline || '')
    repeat(Math.min(wanted.repeats ?? repeats, next.repeats_max)); parallel(Math.min(wanted.concurrency ?? concurrency, next.concurrency_max))
    setScope(next.scopes.includes(keep) ? keep : widest)
  }
  /**
   * "检查并启动"和确认页的"启动评测"共用这个函数。
   * 没有计划时先 POST evaluations/plan，把结果放进确认页，这一步不调用模型；已有计划时 POST evaluations/batches，带上 plan_key 和 request_id。
   * 后端会重新算一遍计划，plan_key 对不上就拒绝（题单或配置在检查之后变过）；request_id 相同的重复提交只生成一个批次。
   * 例：从卡片检阅后直接启动，批次和回执归原对话；换了题单或生效预算就是另一份计划，只登记通知。
   */
  async function launch() {
    if (launching.current) return
    launching.current = true
    setBusy(true); fail(''); warn('')
    try {
      if (!plan) {
        requestId.current = crypto.randomUUID()
        const checked = await request<Plan>('evaluations/plan', config)
        if (latest.current === config && useWorkspace.getState().evaluating && !useWorkspace.getState().section) preview(checked)
      }
      else {
        const { review, assistantAt } = useWorkspace.getState()
        const card = review?.planKey === plan.plan_key ? review : undefined
        const session = card?.session ?? assistantAt?.session ?? ''
        const run = await request<{id: string}>('evaluations/batches', {
          ...config, plan_key: plan.plan_key, request_id: card?.requestId ?? requestId.current,
        })
        submitted({ id: run.id, benchmark: config.benchmark }, session, card?.part, warn)
        if (review && !card) endReview(review.part)
        preview(undefined); showRuns(run.id)
      }
    } catch (e) { fail(errorText(e)) }
    finally { launching.current = false; setBusy(false) }
  }
  /** 关闭确认页。
   * 请求进行中不允许关，免得计划返回时确认页又冒出来。
   */
  function dismiss() { if (!busy) { preview(undefined); fail('') } }
  /** 题集表格"时限"一栏：本批自定义的时限优先，其次是这道题默认预算里的时限，最后是题集条目自带的 timeout。 */
  const limit = (p: Pair) => {
    const seconds = overrides.timeout_sec ?? defaults?.cases.find(c => c.task === p.task)?.budget?.values.timeout_sec ?? p.timeout
    return seconds == null ? '—' : duration(seconds)
  }
  // 下面的 JSX 里，条件渲染的每一项都对应 options 里的一条声明：控件只在该框架声明了对应的可选项时出现。
  return <>
    <aside className="eval-config">
      <div className="eval-fields scroll"><h2><Settings2 />运行配置<button className="link ev-explain" onClick={() => setHelp(true)}><CircleHelp />参数说明</button></h2>{/* 评测项目：换评测时只带 benchmark 和空分支调用 showSetup；Setup 随后以新评测的 data.benchmark 为 key 重新挂载，所有选择回到新评测的声明值。 */}
        <div className="ev-field">评测项目<Choice label="评测项目" options={options.benchmarks.map(b => ({ value: b.benchmark, label: b.label }))} value={options.benchmark} change={benchmark => showSetup({ benchmark, branches: [] })} /></div>
        <div className="ev-field">评测集<Choice label="评测集" options={options.suites.map(s => ({ value: s.id, label: s.name, detail: `${s.pairs.length} 组对照` }))} value={suite.id} change={v => { resetBudget(); setId(v); setIds(undefined) }} /></div>{/* 执行框架：评测声明了多种运行方式才显示；切换时用 adopt() 把各项选择收进新框架的声明。 */}
        {options.profiles.length > 1 && <div className="ev-field">执行框架<Choice label="执行框架" options={options.profiles.map(p => ({ value: p.harness, label: p.label }))} value={harness} change={v => { resetBudget(); adopt(options.profiles.find(p => p.harness === v)!); fail('') }} /></div>}{/* 框架版本：当前框架声明了 versions 才显示。
          一个版本都没登记时下拉禁用，也不能启动。 */}
        {versions && <div className="ev-field">框架版本<Choice label="框架版本" disabled={!versions.items.length} value={revision} change={v => { resetBudget(); setRevision(v) }} options={versions.items.map(v => ({ value: v.commit, label: `${v.label} · ${v.commit.slice(0, 7)}`, detail: v.commit === versions.baseline ? '基线版本' : '已登记的候选版本' }))} />
          {!versions.items.length && <small className="error">尚未登记任何框架版本</small>}</div>}{/* 模型：当前框架声明了多个模型才显示。 */}
        {profile.models.length > 1 && <div className="ev-field">模型<Choice label="模型" value={chosen.id} change={v => { resetBudget(); setModel(v) }} options={profile.models.map(m => ({ value: m.id, label: m.label }))} /></div>}{/* 重复次数、并发数：上限大于 1 才显示，选项是 1 到 repeats_max / concurrency_max。 */}
        <div className="ev-twin">{[{ label: '重复次数', value: repeats, set: repeat, max: profile.repeats_max }, { label: '并发数', value: concurrency, set: parallel, max: profile.concurrency_max }]
          .filter(d => d.max > 1).map(d => <div className="ev-field" key={d.label}>{d.label}
          <Choice label={d.label} value={String(d.value)} change={v => d.set(+v)} options={counts(d.max)} /></div>)}</div>{/* 评测范围：当前框架声明的 scopes 多于一项才显示；按钮文字用 scopes 的文案，both 显示为"全部"。 */}
        {profile.scopes.length > 1 && <div className="ev-field">评测范围<div className="segments" role="group" aria-label="评测范围">{profile.scopes.map(s => <button key={s} aria-pressed={scope === s} onClick={() => setScope(s)}>{s === 'both' ? '全部' : scopes[s]}</button>)}</div></div>}{/* 预算：模型开放预算参数（adjustable）时显示 RunBudget，读取中先显示提示；不开放时显示下面这段说明。 */}
        {adjustable ? defaults ? <div inert={checking} aria-busy={checking}><RunBudget defaults={defaults} overrides={overrides} change={next => { setOverrides(next); fail('') }} /></div>
          : !!count && !error && !missingBranches && <small>正在读取题目预算…</small>
          : <p className="ev-note">按评测自身的配置运行已选分支。模型、时限和评分由对应评测管理。</p>}
      </div>{/* 启动区。"
        检查并启动"要求：逐题预算已读到（defaults，说明计划读取成功）、有可选任务、没有失效的分支，并且声明了版本时至少登记了一个版本。 */}
      <div className="eval-launch">{missingBranches && <p className="error">已选分支不可用，请重新调整题集。</p>}{error && !plan && <p className="error">{error}</p>}<span>{count} 个任务 × {repeats} 次<b>共 {count * repeats} 次</b></span>
        <button className="btn primary" disabled={busy || checking || !defaults || !count || !!missingBranches || !!versions && !versions.items.length} onClick={launch}><Play />检查并启动</button></div>
    </aside>{/* 题集名旁的标签：本批调整过是"本批调整"；用的是第一个题集（有发布题集时就是它）才是"发布版"，其余都是"自定义"。 */}
    <section className="eval-content scroll">
      <div className="ev-heading"><h1>{suite.name}</h1><span className="ev-tag">{ids ? '本批调整' : !suite.published || id !== options.suites[0].id ? '自定义' : '发布版'}</span>
        <div className="spacer" />{ids && <button className="link" onClick={() => setIds(undefined)}>恢复题单</button>}<button className="btn" disabled={!count} onClick={() => download(suite, suite.id)}><Download />导出题单</button><button className="btn" onClick={() => edit(true)}><GitBranch />调整题集</button></div>
      <p className="ev-sub">{options.benchmarks.find(b => b.benchmark === options.benchmark)!.label} <span>·</span> {suite.pairs.length} 组任务</p>{/* 一个任务都没选时显示空状态：有分支可选用"调整题集"，没有分支要先去环境编辑器创建。 */}
      {!count ? <div className="empty">{options.choices.length ? '从「调整题集」选择要运行的任务。' : '还没有可评测分支，请先在环境编辑器创建分支。'}</div> : <>
      <div className="suite-stats" aria-label="题集概览">
        {Object.entries(kinds).map(([k, label]) => ({ key: k, label, total: suite.pairs.filter(p => p.kind === k).length }))
          .filter(stat => stat.total).concat({ key: 'accepted', label: '已通过验收', total: suite.pairs.filter(p => p.accepted).length })
          .map(stat => <div key={stat.key} data-kind={stat.key}>
            <span>{stat.label}</span><strong>{stat.total}<small> / {suite.pairs.length}</small></strong>
            <span className="suite-meter" aria-hidden="true"><i style={{ transform: `scaleX(${stat.total / suite.pairs.length})` }} /></span>
          </div>)}
      </div>{/* 题集表格。"
        时限"一栏在模型开放预算时显示逐题生效的时限（limit），否则写"由评测规定"。 */}
      <div className="ev-table-wrap"><table className="ev-table task-table"><thead><tr><th>原题</th><th>本次分支改了什么</th><th>分支类型</th><th>样例类别</th><th>时限</th></tr></thead>
        <tbody>{suite.pairs.map(p => <tr key={p.branch}>
          <td><TaskLink pair={p} /></td><td><TaskLink pair={p} summary /></td>
          <td><i data-kind={p.kind} />{kinds[p.kind]}</td><td>{p.group === 'difference' ? '能力差异' : p.group === 'control' ? '稳定性对照' : '自定义'}</td><td>{adjustable ? limit(p) : '由评测规定'}</td>
        </tr>)}</tbody>
      </table></div>
      <p className="ev-note">运行前将重新验收。{scope === 'both' && '原题和分支使用相同的模型、执行框架和时限。'}</p></>}
    </section>
    {help && <ConfigHelp count={count} repeats={repeats} concurrency={concurrency} close={() => setHelp(false)} />}{/* 调整题集。
        apply 的第二个参数 saved：已存到服务端（新建或更新）时，把题集并入 options 并切换过去，之后按已保存的题集运行；只用于本批时记下分支编号（ids），题集名旁标"本批调整"。 */}
    {editing && <SuiteEditor suite={suite} options={options} close={() => edit(false)} apply={(s, saved) => {
      if (saved) {
        if (id !== s.id) resetBudget()
        update({ ...options, suites: [...options.suites.filter(v => v.id !== s.id), s] }); setId(s.id); setIds(undefined)
      } else setIds(s.pairs.map(p => p.branch))
      edit(false)
    }} />}{/* 确认页：展示的是后端算出的计划（plan），不是界面上的选择，例如总次数用 plan.total。 */}
    {plan && <Sheet title="确认评测计划" close={dismiss}><form onSubmit={e => { e.preventDefault(); launch() }} className="dialog-content scroll ev-confirm">
      <h3>{suite.name}{ids && ' · 本批调整'} · {plan.total} 次评测</h3>
      <details><summary>本次题单 · {plan.suite.pairs.length} 组</summary><ol className="plan-tasks">{plan.suite.pairs.map(p => <li key={p.branch}>{p.title}{scope !== 'original' && <small>{p.summary}</small>}</li>)}</ol></details>
      <p>{plan.labels.harness} {plan.version && `${plan.version.label} (${plan.version.commit.slice(0,7)})`} · {plan.labels.model}</p>
      <p>{scopes[scope]}，{count} 个任务，每题 {repeats} 次，并发 {concurrency}。</p>
      {adjustable && <details open={Object.keys(overrides).length > 0}><summary>逐题生效参数与来源</summary><BudgetTable plan={plan} /></details>}{/* missing 是服务端缺少的凭据环境变量名，只显示名字。
        非空时不能启动，启动按钮同时禁用。 */}
      {plan.missing.length ? <p className="error">服务端尚未配置 {plan.missing.join('、')}，无法启动。</p> : <><p className="valid"><Check />配置检查通过，尚未调用模型。</p><p>启动后将创建容器并调用模型，关闭页面不会中断批次。</p></>}
      {error && <p className="error">{error}</p>}
      <div className="eval-actions"><button type="button" className="btn" onClick={dismiss}>返回</button><button className="btn primary" disabled={busy || !!plan.missing.length}>启动评测<ArrowRight /></button></div>
    </form></Sheet>}
  </>
}

/**
 * 评测中心面板：按 workspace store 的 benchmark 与 section 取数，决定显示配置页、运行记录还是批次详情。
 * - benchmark 为空（打开页面时 URL 没带 ?benchmark=）：GET /api/evaluations/benchmarks，把登记顺序里的第一个可运行的评测写回 store，
 *     下面的 effect 随即以它重取 options。
 *   取不到时显示错误和"返回默认题集"按钮。
 * - 有 benchmark：GET /api/evaluations/options?benchmark=…。
 *   catalogRevision 变化（刚新建了分支、接入了评测）时重取。
 *   首次到达时看 URL 的 ?task=<分支>：它是本评测目录里的分支就打开 TaskBrief，否则提示链接已失效。
 * - 运行记录：停在评测中心且 section 非空时取 GET /api/evaluations/batches（跨全部评测的批次）。
 * - Setup 常驻：查看运行记录和批次详情时它只是 hidden，不卸载，回到配置页时选择都还在，configured 也一直可用。
 *   刚切换评测、新评测的 options 还没到的那一小段时间里，旧评测的 Setup 设为 inert，避免点到它的配置。
 */
export function EvaluationCenter() {
  const { evaluating, section, benchmark, task, catalogRevision } = useWorkspace()
  const [warning, warn] = useState('')
  const [data, setData] = useState<Options>(), [history, setHistory] = useState<HistoryRow[]>([]), [error, fail] = useState('')
  const first = useRef(true)
  useEffect(() => {
    const ctl = new AbortController()
    fail('')
    if (!benchmark) {
      // benchmark 为空（打开页面时 URL 没带 ?benchmark=）：取登记顺序里第一个可运行的评测，写回 store 后本 effect 重跑。
      request<Benchmark[]>('evaluations/benchmarks', undefined, ctl.signal)
        .then(list => { if (!ctl.signal.aborted && list.length) useWorkspace.setState({ benchmark: list[0].benchmark }) })
        .catch(e => { if (!ctl.signal.aborted) fail(errorText(e)) })
      return () => ctl.abort()
    }
    // 可选项。
    // 请求失败时显示错误；如果此时已经切换了评测，Setup 里还是上一个评测的数据，下面的 inert 会挡住它。
    request<Options>('evaluations/options?benchmark=' + encodeURIComponent(benchmark), undefined, ctl.signal)
      .then(options => {
        if (ctl.signal.aborted) return
        setData(options)
        // 只在第一次拿到 options 时处理 URL 里的题目深链接（#evaluations?task=<分支>&view=…）：分支在本评测的目录里就打开 TaskBrief，
          // view 只认 original 和 variant，其余按 compare；不在目录里说明链接已失效。
        if (first.current) {
          first.current = false
          const query = new URLSearchParams(location.hash.split('?')[1]), view = query.get('view')
          const pair = options.choices.find(p => p.branch === query.get('task'))
          if (pair && useWorkspace.getState().evaluating) inspectTask(pair, view === 'original' || view === 'variant' ? view : 'compare')
          else if (query.get('task') && useWorkspace.getState().evaluating) fail('该题目链接已失效。')
        }
      }).catch(e => { if (!ctl.signal.aborted) fail(errorText(e)) })
    return () => ctl.abort()
  }, [benchmark, catalogRevision])
  // 运行记录只在评测中心里查看某个 section（'history' 或批次编号）时读取。
  useEffect(() => {
    if (!evaluating || !section) return
    const ctl = new AbortController()
    request<HistoryRow[]>('evaluations/batches', undefined, ctl.signal).then(setHistory).catch(e => { if (!ctl.signal.aborted) fail(errorText(e)) })
    return () => ctl.abort()
  }, [section, evaluating])
  // 当前打开的批次在运行记录里对应的那一行；BatchResults 从它得知批次所属的评测。
  const opened = history.find(r => r.id === section)
  return <div className="studio eval-center"><header><Navigation /><div className="spacer" />{/* adam 助手的光球：点一下回到环境编辑器的助手面板和它上次停着的对话（从评测卡片"检阅"过来的用户靠它回到卡片）。 */}
    <AssistantOrb />{/* 顶部按钮：不在配置页时给"评测配置"返回；不在运行记录页时给"运行记录"入口。 */}
    {section && <button className="btn" onClick={() => showRuns('')}><ArrowLeft />评测配置</button>}
    {section !== 'history' && <button className="btn" onClick={() => showRuns('history')}><History />运行记录</button>}</header>{/* 取数失败时的提示。"
      返回默认题集"清空 benchmark 和 section：benchmark 为空会重新取第一个评测。 */}
    {warning && <div className="toast" role="alert">{warning}<button onClick={() => warn('')}>知道了</button></div>}
    {error && <div className="toast" role="alert">{error}<button onClick={() => { fail(''); useWorkspace.setState({ benchmark: '', section: '' }) }}>返回默认题集</button></div>}{/* Setup 常驻：查看运行记录和批次详情时只是 hidden，不卸载。
        key 取 data.benchmark：换评测时整个重新挂载，所有选择归零。
        data 还是上一个评测的那一小段时间里设为 inert，挡住旧评测的配置。 */}
    {data ? <div className="setup-fragment" inert={data.benchmark !== benchmark} hidden={!!section}><Setup key={data.benchmark} options={data} update={setData} warn={warn} /></div> : !section && <p className="ev-wide empty">正在读取评测集…</p>}
    {section === 'history' ? <section className="ev-wide eval-content scroll"><h1>运行记录</h1><p className="ev-sub">评测中心提交的批次 · {history.length} 条</p>
      {!history.length && <p className="empty">暂无运行记录</p>}{/* 运行记录的每一行。
        时间后面是所属评测的展示名 benchmark_label（列表跨评测，不能只写题集名）；再后面是有版本时显示版本名 r.version.label，
        没有版本（含评测自行执行）时显示框架展示名 r.labels.harness；模型一律用 r.labels.model。
        这三个展示名都是批次记录自带的，见 evaluation.ts 的 Identity。 */}
      {history.map(r => <button key={r.id} className="ev-history" onClick={() => showRuns(r.id)}><Gauge /><span><b>{r.suite.name}</b><small>{when(r.created)} · {r.benchmark_label}</small></span><span>{r.version?.label || r.labels.harness} · {r.labels.model}</span><span>{r.total} 次</span><b>{states[r.state]}</b><ArrowRight /></button>)}{/* 批次详情。
        choices 只在已加载的 options 属于这个批次所属的评测时才传，否则那是别的评测的分支目录。 */}
    </section> : section && <BatchResults key={section} uid={section} history={history} choices={data && opened && data.benchmark === opened.benchmark ? data.choices : []} />}{/* 题目弹层由 store 的 task 驱动：TaskLink 和深链接都通过 inspectTask 设置它。 */}
    {evaluating && task && <TaskBrief key={task.pair.branch} pair={task.pair} initial={task.view} close={closeTask} />}
  </div>
}
