/**
 * 调整题集的弹层：从评测的分支目录里挑题、换分支，结果要么只用于本批，要么存成一个自定义题集。
 *
 * - 数据：props.suite 是当前题集（evaluation.ts 的 Suite），props.options 是 GET /api/evaluations/options 的可选项，
 *     本弹层只读其中的 choices（分支目录，一条就是一组对照）和 benchmark。
 *   本文件只在保存时发 POST，自己不取数。
 * - 保存：POST /api/evaluations/suites（新建）或 POST /api/evaluations/suites/<id>（更新），请求体是
 *   { benchmark, name, branches }，返回落成条目的题集。自定义题集存在
 *   <项目根>/benchmarks/<评测>/output/suites/<suite_id>.json，id 以 suite- 开头，名称在同一个评测里唯一。
 * - 应用：apply(s, saved)。
 *   saved 为 true 表示已存到服务端，false 表示只用于本批。
 *   调用方是 EvaluationCenter 的 Setup。
 *
 * 约束与后端一致：每道原题只能选一个对照分支，组数不设上限（能选多少由评测目录决定）；只能更新自定义题集，评测发布的题集不能改。
 */
import { useState } from 'react'
import { Check, Search } from 'lucide-react'
import { errorText, request } from '../environment'
import { Sheet } from './EvaluationSheet'
import { Choice } from './Choice'
import { kinds, type Options, type Pair, type Suite } from './evaluation'

/**
 * suite 当前题集；options 可选项；apply 应用结果；close 关闭。
 * 初始状态取自 suite.pairs：每道原题记住它当前用的分支，并且都是勾选的。
 */
export function SuiteEditor({ suite, options, apply, close }: {
  suite: Suite; options: Options; apply: (s: Suite, saved: boolean) => void; close: () => void
}) {
  // error 是保存失败的消息；saving 为 true 时底部换成"另存为新题集"的输入态。
  const [name, setName] = useState(''), [error, fail] = useState(''), [busy, setBusy] = useState(false)
  const [saving, saveAs] = useState(false), [query, search] = useState(''), [only, filter] = useState(false)
  // picks：每道原题当前用的分支编号；selected：勾选的原题。
  // 两者都从传入的题集初始化。
  const [picks, pick] = useState(() => Object.fromEntries(suite.pairs.map(p => [p.task, p.branch])))
  const [selected, select] = useState(() => new Set(suite.pairs.map(p => p.task)))
  // 目录按原题分组：原题编号 → 该题的全部对照分支。
  const catalog = new Map<string, Pair[]>()
  for (const p of options.choices) {
    if (!catalog.has(p.task)) catalog.set(p.task, [])
    catalog.get(p.task)!.push(p)
  }
  // 列表的行：题集里已有的原题在前，目录里其余的原题在后。
  const tasks = [...new Set([...suite.pairs.map(p => p.task), ...catalog.keys()])]
  // 搜索和"仅看已选"只决定哪些行显示，不改勾选状态。
  // 匹配题号、标题、说明和分支编号，不区分大小写。
  const visible = tasks.filter(t => (!only || selected.has(t)) && catalog.get(t)?.some(p =>
    `${t} ${p.title} ${p.summary} ${p.branch}`.toLowerCase().includes(query.trim().toLowerCase())))
  // 最终要应用的对照：只取勾选的原题，每题用 picks 里选中的分支；那个分支已不在目录里时用该题的第一个分支。
  const pairs = tasks.filter(t => selected.has(t)).flatMap(t => {
    const rows = catalog.get(t) || []
    const row = rows.find(p => p.branch === picks[t]) || rows[0]
    return row ? [row] : []
  })
  // 底部统计。
  // 移除 = 原题集的组数 + 新增 − 现有组数。
  const added = pairs.filter(p => !suite.pairs.some(old => old.task === p.task)).length
  const changed = pairs.filter(p => suite.pairs.some(old => old.task === p.task && old.branch !== p.branch)).length
  const removed = suite.pairs.length + added - pairs.length
  // 只有自定义题集（id 以 suite- 开头）能更新；评测发布的题集和"当前题单"只能另存。
  // 后端同样只接受 suite- 开头的 id。
  const editable = suite.id.startsWith('suite-')
  // 一组都没选时不能保存和应用；组数不设上限，后端对 branches 也不设。
  const disabled = busy || !pairs.length
  /**
   * 保存题集：update 为 true 时更新当前的自定义题集（沿用原名），否则用输入的名称新建。
   * 成功后调用方（Setup）把返回的题集并入 options；失败只显示错误，弹层不关。
   */
  async function submit(update: boolean) {
    if (disabled) return
    setBusy(true); fail('')
    try {
      const saved = await request<Suite>('evaluations/suites' + (update ? '/' + suite.id : ''), {
        benchmark: options.benchmark, name: update ? suite.name : name.trim(), branches: pairs.map(p => p.branch),
      })
      apply(saved, true)
    } catch (e) { fail(errorText(e)); setBusy(false) }
  }
  return <Sheet title="调整题集" className="suite-editor" close={() => { if (!busy) close() }}>
    <div className="suite-toolbar"><div className="suite-search"><Search /><input aria-label="搜索题目" placeholder="搜索题目、分支或关键词" value={query} onChange={e => search(e.target.value)} /></div>
      <button className="btn" aria-pressed={only} onClick={() => filter(!only)}>{only ? '显示全部' : '仅看已选'} · {pairs.length}</button>
      <button className="link" disabled={!pairs.length} onClick={() => { select(new Set()); filter(false) }}>清空选择</button></div>
    <div className="suite-options scroll">{!visible.length && <p className="empty">没有符合条件的题目</p>}
      {visible.map(task => {
        const rows = catalog.get(task)!, on = selected.has(task)
        const row = rows.find(p => p.branch === picks[task]) || rows[0]
        return <div key={task} data-selected={on || undefined}>
          <label><input type="checkbox" checked={on} onChange={() => {
            const next = new Set(selected); if (on) next.delete(task); else next.add(task); select(next)
          }} /><span>{row.title}<small>{row.summary}</small></span></label>{/* 同一道原题的各个分支。
            自定义分支用分支说明当选项名，对照分支用类型；小字是分支编号去掉题号前缀。 */}
          <Choice label={`${row.title} 分支`} value={row.branch} change={v => { pick({ ...picks, [task]: v }); select(new Set(selected).add(task)) }}
            options={rows.map(p => ({ value: p.branch, label: p.kind === 'custom' ? p.summary : kinds[p.kind], detail: p.kind === 'custom' ? p.branch.slice(task.length + 1) || p.branch : p.summary }))} />
        </div>
      })}</div>
    <div className="suite-footer"><p role="status">已选 {pairs.length} 组 · 新增 {added} · 移除 {removed} · 换分支 {changed}</p>
      {error && <p className="error" role="alert">{error}</p>}{/* 底部两态：saving 时输入新题集名称后"保存并使用"；否则另存、更新（仅自定义题集）或应用到本批。 */}
      <div className="eval-actions">{saving ? <>
        <input autoFocus aria-label="题集名称" placeholder="输入新题集名称" value={name} maxLength={48} onChange={e => setName(e.target.value)} />
        <button className="btn" disabled={busy} onClick={() => { saveAs(false); fail('') }}>返回</button>
        <button className="btn primary" disabled={disabled || !name.trim()} onClick={() => submit(false)}>保存并使用</button></> : <>
        <button className="link" disabled={disabled} onClick={() => saveAs(true)}>另存为新题集</button>
        {editable && <button className="btn" disabled={disabled} onClick={() => submit(true)}>更新自定义题集</button>}
        <button className="btn" disabled={busy} onClick={close}>取消</button>
        <button className="btn primary" disabled={disabled} onClick={() => apply({ ...suite, pairs }, false)}><Check />应用到本批</button></>}
      </div>
    </div>
  </Sheet>
}
