/**
 * 助手对话里的"确认卡片"。
 * adam 助手建议做一个操作（创建分支、启动评测、调整题集、接入评测项目、查看最近运行）时，后端在回复里附一张待确认的卡片（Action），由本文件渲染；用户点了确认才真正执行。
 *
 * 数据来自模型调用的工具：模型调用 adam_create_branch、adam_prepare_evaluation 等之后，工具结果里带着这张卡片
 *   （后端 assistant/agent.py 的 propose() 生成，存在工具调用的 metadata.studio 里），Assistant 取出来交给本文件。
 * 助手自己不执行任何操作，每张卡片确认后也只发一个请求：
 * - create：POST /api/branches，用当前草稿的参数创建一个独立分支；
 * - evaluate：POST /api/evaluations/batches，带上卡片里的 config 和 plan_key，也就是一次评测提交；
 *   卡片上的"检阅"把同一份配置带到评测中心的配置页（showSetup），卡片留着不结束，用户可以从评测中心顶栏的助手光球回到这里；
 * - suite：不发请求，把 config 交给评测中心（showSetup）去调整题单；
 * - connect：POST /api/connections/<目录名>，把项目里一个尚未注册的评测目录接入；
 * - stop：POST /api/evaluations/batches/<id>/stop，请求停止一个还在运行的批次；
 * - results：没有确认按钮，只有一个 RunLink，指向一个已经提交的批次。
 * 卡片由 Assistant（features/Assistant.tsx）渲染。
 * 另一类卡片是参数修改建议，见 Suggestion.tsx。
 */
import { useEffect, useEffectEvent, useRef, useState } from 'react'
import { Check, ChevronRight, LoaderCircle } from 'lucide-react'
import { motion } from 'motion/react'
import { errorText, request, taskTitle, type Branch, type Package } from '../environment'
import type { DraftState } from '../stores/draftStore'
import { submitted } from '../stores/cards'
import { refreshCatalog, showEditor, showRuns, showSetup, useWorkspace, type RequestSelection } from '../stores/workspace'
import { FormattedText } from './FormattedText'
import { Choice } from './Choice'
import { download, live, scopes, states, tally, type Batch, type Plan } from './evaluation'
import { glide } from './Suggestion'

/**
 * GET /api/connections/<目录名> 的响应。
 * ready 表示可以直接接入；found 是找到的标志性文件；count、tasks 是题数和前几道题；checks 是检查项；key 是材料的指纹，
 *   确认接入时要带上；ready 为 false 时 reason 说明原因；
 * review 是可以导出审阅的材料。
 */
type Inspection = { name: string; ready: boolean; count: number; tasks: { title: string; parameters: number }[]; checks: string[]; found: string[]; key?: string; reason?: string; review?: object }
/**
 * 待确认的卡片，形状随 kind 变化：
 * - results：{ kind: 'results', id, benchmark }，指向一个已提交的批次，读取它必须两个都带；
 * - stop：{ kind: 'stop', id, benchmark }，要停止的批次，同样两个都带；
 * - connect：{ kind: 'connect', sources: string[] }，sources 是项目里尚未注册的评测目录名；
 * - create：{ kind: 'create', follow? }。
 *   follow 表示创建完分支后接着做什么（评测或加入题集）；
 * - evaluate、suite：{ kind, config, plan }。
 *   config 是评测请求体（与后端的 Evaluation 模型一致）外加 plan_key；
 *   plan 是后端算好的计划，卡片上显示的题单、预算、次数都来自它。
 */
export type Action = { kind: 'create' | 'evaluate' | 'suite' | 'connect' | 'results' | 'stop'; id?: string; benchmark?: string; config?: RequestSelection & { plan_key?: string }; plan?: Plan; sources?: string[]; follow?: { kind: 'evaluate' | 'suite' | 'connect'; scope?: 'original' | 'branch' | 'both' } }
/** 卡片的标题。 */
const labels = { create: '创建独立分支', evaluate: '启动评测', suite: '调整题集', connect: '接入评测项目', results: '最近运行', stop: '停止评测' }

/**
 * 指向一个批次的链接按钮：显示批次的状态和通过数，点击后跳到评测中心的批次详情。
 * 必须同时带 id 与 benchmark，因为批次按所属评测定位：GET /api/evaluations/batches/<id>?benchmark=<评测>。
 * 只在环境编辑器面板可见时（evaluating 为 false）读取，助手只在那一侧；批次还在跑时每 4 秒刷新一次，读取失败就只显示"打开运行记录"。
 */
export function RunLink({ id, benchmark, onBatch }: { id: string; benchmark: string; onBatch?: (batch: Batch) => void }) {
  const [status, set] = useState('查看运行记录')
  const report = useEffectEvent((batch: Batch) => onBatch?.(batch))
  const visible = useWorkspace(s => !s.evaluating)
  useEffect(() => {
    if (!visible) return
    const ctl = new AbortController()
    let timer: number
    async function update() {
      try {
        const batch = await request<Batch>(`evaluations/batches/${id}?benchmark=${encodeURIComponent(benchmark)}`, undefined, ctl.signal)
        if (ctl.signal.aborted) return
        if (batch.id === id && batch.benchmark === benchmark) report(batch)
        const totals = tally(batch.cases)
        set(`${states[batch.state]} · 通过 ${totals.passed} / ${totals.scored} · 共 ${batch.total} 次`)
        if (live(batch.state)) timer = window.setTimeout(update, 4000)
      } catch { if (!ctl.signal.aborted) set('打开运行记录') }
    }
    update()
    return () => { ctl.abort(); clearTimeout(timer) }
  }, [id, benchmark, visible])
  return <button className="run-link" onClick={() => showRuns(id)}>{status}<ChevronRight /></button>
}

/** 一张卡片的幂等号：由那次工具调用的编号算出，同一段对话换一个浏览器打开也是同一个号。
 *
 * 后端按这个号认出"这张卡片已经提交过"，返回原来的批次，不再跑第二批（evaluation/center.py 的 submit）。
 * 写法是 4 轮 FNV-1a 散列拼成 32 位十六进制，加上前缀共 37 个字符，落在后端要求的 8 到 64 位字母、数字、短横线之内。
 * 例：编号是 prt_d7vM6yoR5TsfL9Yn8QikbZJ 的一张评测卡片，在任何浏览器里提交时 request_id 都是 card- 开头的同一个号。
 */
export function requestID(part: string) {
  let hash = 0x811c9dc5
  const rounds: string[] = []
  for (let round = 0; round < 4; round++) {
    for (const ch of `${round}/${part}`) { hash ^= ch.charCodeAt(0); hash = Math.imul(hash, 0x01000193) >>> 0 }
    rounds.push(hash.toString(16).padStart(8, '0'))
  }
  return 'card-' + rounds.join('')
}

/**
 * action 是卡片；part 是留下这张卡片的工具调用的编号；text 是助手的回复原文；revision 是生成这张卡片时的草稿版本；draft、item 是当前草稿和任务包；
 * finish 结束卡片：receipt 是显示在对话里的回执，batch 是这张卡片启动的批次（对话里随后出现 RunLink）；
 * follow 在创建分支之后接着执行下一步。
 */
type Props = {
  action: Action; part: string; session: string; notify: (message: string) => void
  revision: number; draft: DraftState; item: Package; text: string
  finish: (receipt: string, batch?: { id: string; benchmark: string }) => void; follow: (branch: Branch) => void
}
/**
 * 渲染一张确认卡片。
 * 三类情况不让提交，各有提示：草稿在卡片生成之后改过（stale）、请求进行中（busy），以及各种类自己的前置条件（blocked）。
 */
export function Decision({ action, part, session, notify, revision, item, draft, text, finish, follow }: Props) {
  const { kind, config, plan } = action
  const [name, rename] = useState(''), [busy, wait] = useState(false), [error, fail] = useState('')
  const [source, choose] = useState(''), [inspection, inspect] = useState<Inspection>()
  // 每张卡片一个幂等号，按卡片的编号算出（见 requestID）。
  // 同一个号重复提交，后端只生成一个批次：请求失败后再点一次、或者在另一个浏览器里又点了一次确认，都不会跑出两批。
  const [requestId] = useState(() => requestID(part))
  // 用 ref 记住"请求进行中"：busy 是 state，同一个事件里连点两下时它还没来得及更新。
  const pending = useRef(false)
  // 这张卡片是按某个草稿版本生成的；之后草稿又改过，它的计划和创建参数就不再可信。
  // 接入评测、停止批次与草稿无关，不受此限。
  const stale = revision !== draft.revision && kind !== 'connect' && kind !== 'stop'
  // 选中一个待接入的目录后读取检查结果；换目录时取消上一次的请求。
  useEffect(() => {
    if (!source) return
    const ctl = new AbortController()
    inspect(undefined); fail('')
    request<Inspection>('connections/' + encodeURIComponent(source), undefined, ctl.signal)
      .then(r => { if (!ctl.signal.aborted) inspect(r) }).catch(e => { if (!ctl.signal.aborted) fail(errorText(e)) })
    return () => ctl.abort()
  }, [source])
  if (kind === 'results') return <><FormattedText text={text} /><RunLink id={action.id!} benchmark={action.benchmark!} /></>
  /** "调整题单"（suite 卡片的确认）走这里：把卡片的配置交给评测中心，直接打开"调整题集"弹层，卡片随即结束。 */
  function adjust() {
    if (!config) return
    showSetup({ ...config, adjust: true })
    finish('已在评测中心打开配置，尚未启动')
  }
  /**
   * "检阅"：带着卡片上的配置到评测中心（配置页的题单、预算和次数都是这份配置），卡片本身留着不做结。
   * 用户看完可以点评测中心顶栏的助手光球回到这里，再从卡片上启动；也可以就在评测中心里启动，两种启动都会让助手收到评测通知。
   */
  function review() {
    if (!config) return
    const { plan_key: planKey = plan?.plan_key, ...selection } = config
    showSetup({ ...selection, adjust: false }, planKey ? { part, session, requestId, planKey } : undefined)
  }
  /**
   * 确认按钮，按种类各发一个请求。
   * create 创建分支后刷新目录，并把新分支交给 follow；evaluate 提交批次，和评测中心一样用 submitted 登记回执和通知；
   * stop 请求停止批次，随后对话里的 RunLink 显示"正在停止"直到它真的结束；connect 带着检查结果的 key 接入，材料变了后端会拒绝。
   * 任何一步失败都只把错误显示在卡片上，卡片不消失，可以重试。
   */
  async function confirm() {
    if (pending.current || stale) return
    pending.current = true; wait(true); fail('')
    try {
      if (kind === 'create') {
        const record = await request<Branch>('branches', { benchmark: item.benchmark, task_id: item.task_id, params: draft.params, parent_branch_id: draft.parent, name: name.trim() })
        refreshCatalog()
        finish(`已创建 ${record.branch_id}`)
        follow(record)
      } else if (kind === 'evaluate') {
        const run = await request<{id: string}>('evaluations/batches', { ...config, request_id: requestId })
        submitted({ id: run.id, benchmark: config!.benchmark }, session, part, notify)
      } else if (kind === 'stop') {
        await request(`evaluations/batches/${encodeURIComponent(action.id!)}/stop?benchmark=${encodeURIComponent(action.benchmark!)}`, {})
        finish('已请求停止', { id: action.id!, benchmark: action.benchmark! })
      } else if (kind === 'connect' && inspection?.ready) {
        const result = await request<{ benchmark: string; first: string }>('connections/' + encodeURIComponent(source), { key: inspection.key })
        finish(`已接入 ${result.benchmark}`); refreshCatalog(); showEditor(`${result.benchmark}/${result.first}`)
      } else adjust()
    } catch (e) { fail(errorText(e)) }
    finally { pending.current = false; wait(false) }
  }
  // 确认按钮的禁用条件：过期、进行中，以及各种类的前置条件——创建要有分支名，接入要检查通过，启动评测要凭据齐全。
  const blocked = stale || busy || (kind === 'create' && !name.trim()) || (kind === 'connect' && !inspection?.ready) || (kind === 'evaluate' && !!plan?.missing.length)
  return <motion.div className="review decision-card" initial={{ y: 4 }} animate={{ y: 0 }} transition={glide}>
    <div className="review-title"><span className="review-state"><span className="signal-dot" /></span>{labels[kind]}</div>
    {/* 回复是模型写的 Markdown，和普通消息一样经 FormattedText 排版；直接放进 <p> 会把 **、- 和反引号原样显示出来。 */}
    <FormattedText text={text} />
    {kind === 'create' && <><p>{taskTitle(item.title, item.task_id)} · {Object.keys(draft.sources).length} 项改动</p>
      <input aria-label="分支名称" value={name} onChange={e => rename(e.target.value)} placeholder="分支名称，如 experiment-1" disabled={busy} /></>}{/* 接入评测项目：选择目录后显示检查结果，只有 ready 时才能确认。"
        导出适配草案与测试"下载的是检查时生成的审阅材料，不是可执行的代码。 */}
    {kind === 'connect' && (action.sources?.length ? <>
      <Choice label="待接入项目" value={source} change={choose} disabled={busy} options={action.sources.map(value => ({ value, label: value }))} />
      {inspection && <><p>{inspection.ready ? `已核对 ${inspection.count} 道题` : inspection.reason}</p>
        {!!inspection.found.length && <small>已找到：{inspection.found.join('、')}</small>}
        <ul>{inspection.checks.map(line => <li key={line}>{line}</li>)}</ul>
        {inspection.tasks.map(t => <p key={t.title}>{t.title} · {t.parameters} 项参数</p>)}
        {inspection.review && <button className="link" onClick={() => download(inspection.review, source + '-adapter')}>导出适配草案与测试</button>}
      </>}
    </> : <p>项目内暂无未注册的评测目录。</p>)}{/* 评测和调整题集卡片里的计划摘要，全部来自后端算好的 plan，不是界面上的选择。 */}
    {plan && <div className="decision-plan">
      <strong>{plan.benchmark_label} · {plan.total} 次</strong>
      <p>{plan.version?.label || plan.labels.harness} · {plan.labels.model}</p>
      <p>{scopes[plan.scope]} · 重复 {plan.config.repeats} 次 · 并发 {plan.concurrency}</p>
      <details open={plan.suite.pairs.length <= 2}><summary>题单与预算 · {plan.suite.pairs.length} 组</summary>
        {plan.suite.pairs.map(pair => {
          const budget = plan.cases.find(c => c.task === pair.task)?.budget?.values
          return <div key={pair.task}><b>{pair.title}</b><small>{plan.scope !== 'original' && pair.summary}</small>
            {budget && <small>{budget.timeout_sec} 秒 · 输出 {budget.output_tokens?.toLocaleString()} tokens{budget.context_window && ` · 上下文 ${budget.context_window.toLocaleString()}`}{budget.reasoning_effort && ` · 推理 ${budget.reasoning_effort}`}</small>}</div>
        })}</details>
      {kind === 'evaluate' && <p className="warning">{plan.missing.length ? '模型凭据未配置，暂时无法启动。' : '确认后将调用模型，可能产生费用。'}</p>}
    </div>}{/* 停止评测：说明停止的含义，批次的状态由后面的 RunLink 持续显示。 */}
    {kind === 'stop' && <p>还没开始的题不再运行，正在运行的题会跑完，已经得到的成绩保留。</p>}
    {(stale || error) && <p className="error" role="alert">{stale ? '草稿已更新，请重新生成方案。' : error}</p>}
    <div className="actions"><button className="dismiss" disabled={busy} onClick={() => finish('已取消')}>取消</button>
      {kind === 'evaluate' && <button className="btn" disabled={busy || stale} onClick={review}>检阅</button>}
      {(kind !== 'connect' || inspection?.ready) && <button className={`btn primary ${kind === 'evaluate' ? 'launch' : ''}`} disabled={blocked} onClick={confirm}>{busy ? <LoaderCircle className="spin" /> : <Check />}
        {{create: '确认创建', evaluate: '确认启动', suite: '调整题单', connect: '确认接入', stop: '确认停止'}[kind]}</button>}
    </div>
  </motion.div>
}
