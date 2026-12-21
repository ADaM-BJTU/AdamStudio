/**
 * 题面的弹层（TaskBrief）和打开它的按钮（TaskLink），以及评测中心的"参数说明"弹层（ConfigHelp）。
 *
 * 数据：Pair（evaluation.ts）是分支目录里的一条对照，来自 GET /api/evaluations/options 的 choices 或题集的 pairs，题名、目标、交付条件、改动说明都在里面。
 * 题面全文按需读取：
 * GET /api/evaluations/questions/<分支编号>?benchmark=<评测>，返回 { original, variant }，分别是原题实际发布的题面和该分支参数下的题面。
 * 这个接口不调用模型。
 *
 * 打开方式：TaskLink 出现在评测中心的题集表格和批次的结果表里，点击后 inspectTask(pair, view) 把 { pair, view } 写进 workspace store 的 task，
 *   EvaluationCenter 据此渲染 TaskBrief。
 * 深链接 #evaluations?task=<分支>&benchmark=<评测> 走的是同一条路。
 */
import { useEffect, useState } from 'react'
import { BookOpen, Check, ChevronRight, Clock3, Link2, SlidersHorizontal } from 'lucide-react'
import { errorText, request } from '../environment'
import { FormattedText } from './FormattedText'
import { inspectTask, showEditor } from '../stores/workspace'
import { Sheet } from './EvaluationSheet'
import { kinds, type Pair } from './evaluation'
import './task-brief.css'

/** 每种分支类型的验收与提交方式，显示在题面弹层的元信息里。 */
const stages = {
  custom: '按当前分支配置验收与评分。',
  initial: '开始时就使用新条件，完成后提交一次。',
  interaction: '首次提交通过后收到更新，需在同一次会话中再次提交。',
  combined: '起始条件有变化，首次提交通过后还会收到更新，需在同一次会话中再次提交。',
}
/** 题面弹层的三个视图：compare 用 Pair.changes 画参数对照表，original 和 variant 显示题面全文。 */
const views = { compare: '参数对照', original: '原题全文', variant: '分支全文' }
type View = keyof typeof views
/** questions 接口的响应。 */
type Source = { original: string; variant: string }

/**
 * 打开题面弹层的按钮。
 * summary 为 false 时显示题名（看原题全文），为 true 时显示分支的改动说明（看参数对照）。
 * 它只改 workspace store 的 task，弹层由 EvaluationCenter 渲染。
 */
export function TaskLink({ pair, summary = false }: { pair: Pair; summary?: boolean }) {

  return <button className={summary ? 'task-change' : 'task-link'} onClick={() => inspectTask(pair, summary ? 'compare' : 'original')} aria-label={`${summary ? '查看参数变化' : '查看原题'}：${pair.title}`}>
    {summary ? <><span>{pair.summary}</span><ChevronRight /></> : <><BookOpen /><span>{pair.title}</span></>}
  </button>
}

/**
 * 题面弹层。
 * pair 是这组对照，initial 是初始视图，close 关闭。
 * 元信息里的时限：题集条目有 timeout 时按分钟显示，没有时写"原生时限"。
 * "复制题目链接"复制的是当前页面的深链接，带 task、benchmark、view 三个参数，打开后直达这道题的这个视图；
 * 剪贴板不可用时，退回到一个可以手动复制的输入框。
 */
export function TaskBrief({ pair, close, initial }: { pair: Pair; initial: View; close: () => void }) {
  const [view, setView] = useState<View>(initial)
  const benchmark = pair.benchmark
  const link = `${location.origin}${location.pathname}#evaluations?${new URLSearchParams({ task: pair.branch, benchmark, view })}`
  const [source, setSource] = useState<Source>(), [error, fail] = useState('')
  const [copied, setCopied] = useState(false), [copyFailed, setCopyFailed] = useState(false)
  // 进入弹层就读取题面全文，两个全文视图共用这一份数据；换分支时重读，卸载时取消。
  useEffect(() => {
    const controller = new AbortController()
    request<Source>(`evaluations/questions/${encodeURIComponent(pair.branch)}?benchmark=${encodeURIComponent(benchmark)}`, undefined, controller.signal)
      .then(setSource).catch(e => { if (!controller.signal.aborted) fail(errorText(e)) })
    return () => controller.abort()
  }, [pair.branch])
  async function copyLink() {
    try { await navigator.clipboard.writeText(link); setCopied(true) }
    catch { setCopyFailed(true) }
  }
  return <Sheet title={pair.title} close={close} className="task-brief">{/* 元信息：时限、分支类型和它的验收方式。 */}
    <div className="brief-meta"><span><Clock3 />{pair.timeout ? `每题 ${pair.timeout / 60} 分钟` : '原生时限'}</span><span>{kinds[pair.kind]}</span><span>{stages[pair.kind]}</span></div>
    <div className="brief-body scroll">{/* "原题要做什么"和"交付与通过条件"来自 Pair 的 goal 与 deliverable。 */}
      <div className="brief-goal"><h3>原题要做什么</h3><p>{pair.goal}</p>
        <h3>交付与通过条件</h3><p>{pair.deliverable}</p></div>
      <div className="brief-views" role="group" aria-label="题目详情">
        {(Object.keys(views) as View[]).map(key => <button key={key} aria-pressed={view === key} onClick={() => setView(key)}>{views[key]}</button>)}
      </div>{/* compare 视图：参数对照表，一行是 changes 的一项 [参数含义, 原题, 本次分支]；没有改动时提示用原题默认参数。 */}
      {view === 'compare' ? <div className="brief-table"><table>
        <thead><tr><th>参数含义</th><th>原题</th><th>本次分支</th></tr></thead>
        <tbody>{!pair.changes.length && <tr><td colSpan={3}>此分支使用原题默认参数。</td></tr>}{pair.changes.map(([what, before, after], i) => <tr key={i}><th scope="row">{what}</th><td>{before}</td><td>{after}</td></tr>)}</tbody>
      </table></div> : <div className="brief-source">
        {error ? <p className="error">{error}</p> : source ? <FormattedText text={source[view]} /> : <p>正在读取完整题面…</p>}
      </div>}
      <details className="brief-ids"><summary>查看题目编号</summary><div>原题：{pair.task}</div><div>分支：{pair.branch}</div></details>
    </div>
    <div className="eval-actions">
      {copyFailed ? <input aria-label="题目链接" readOnly value={link} onFocus={e => e.target.select()} /> :
        <button className="link" onClick={copyLink}>{copied ? <Check /> : <Link2 />}{copied ? '链接已复制' : '复制题目链接'}</button>}{/* 跳到环境编辑器：看的是原题时只打开这道题，否则把这个分支载入编辑器。 */}
      <button className="btn" onClick={() => showEditor(`${benchmark}/${pair.task}`, view === 'original' ? undefined : pair.branch)}><SlidersHorizontal />{view === 'original' ? '在编辑器查看任务' : '在编辑器载入分支'}</button>
    </div>
  </Sheet>
}

/** "参数说明"弹层：静态的名词解释，只把当前的任务数、重复次数和并发数填进对应的两条里。 */
export function ConfigHelp({ count, repeats, concurrency, close }: { count: number; repeats: number; concurrency: number; close: () => void }) {
  return <Sheet title="运行参数说明" close={close}><dl className="config-glossary scroll">
    <dt>评测集与范围</dt><dd>每组包含同一道题的原题和修改版。选“全部”会分别运行两道题，选“仅分支”则只运行修改版。</dd>
    <dt>执行框架（Harness）</dt><dd>决定智能体怎样读题、调用工具、保留上下文和提交结果。模型负责推理，执行框架负责组织这些动作。</dd>
    <dt>框架版本</dt><dd>基线版本是优化前的框架。要衡量优化效果，请只更换框架版本，保持模型、题集、范围和运行预算一致。</dd>
    <dt>重复次数</dt><dd>同一任务独立运行多少次。当前选中 {count} 个任务，每个运行 {repeats} 次，共 {count * repeats} 次。</dd>
    <dt>并发数</dt><dd>最多同时处理多少个任务。当前为 {concurrency}，只影响排队和资源占用，不增加总次数。</dd>
    <dt>输出上限与上下文</dt><dd>输出上限限制模型单次最多能生成多少内容。上下文是一次推理能容纳的题目、对话、工具结果和回答的总量。两者都按模型的文本单位计量。</dd>
    <dt>推理强度与时限</dt><dd>高强度允许模型投入更多推理。时限优先读题目包，未注明则读原题。在“查看与调整”中可以缩短本批时限，原题和分支同时生效。</dd>
    <dt>样例类别</dt><dd>能力差异：历史记录中有模型通过原题但未通过分支。稳定性对照：对照记录中原题和分支都通过了。这不是本次得分。</dd>
  </dl></Sheet>
}
