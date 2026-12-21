/**
 * 助手里"选择轨迹"的弹层：列出一道题在评测输出目录里留下的原生试次，选一个，把它的工具调用摘要附加到对话里。
 *
 * 数据由 env_interface.core.traces 建的索引提供，只有工具名和次数，不含命令参数、工具输出和推理：
 * - GET /api/traces/<评测>/<任务编号>：试次列表 Trial[]，按时间从新到旧；
 * - GET /api/traces/<评测>/<任务编号>/<轨迹编号>：选中的那个试次的统计 Trace。
 * 路径里的两段是 URL 编码后的 benchmark 和 task_id（environment.ts 的 keyOf）。
 * 以一道题的真实记录为例：
 *
 *   { "id": "69329ae1f7b8c0726b4bec76", "date": "2026-12-15T02:46:19+00:00",
 *     "branch": "nginx-request-logging-hard-suite-v2.1-interaction", "trial": "RfVwKta", "reward": 0.0,
 *     "call_count": 35, "tools": { "bash_command": 35 }, "last_tools": ["bash_command", …] }
 *
 * 前五个字段来自列表，后三个来自详情。
 * 选中的 Trace 由 Assistant 保存，之后每条消息都把它的 id 放进草稿（metadata.studio 的 trace_id）一起发给模型服务。
 */
import { useEffect, useRef, useState } from 'react'
import { Activity, ArrowRight, Check, LoaderCircle, X } from 'lucide-react'
import { errorText, keyOf, request, type Package } from '../environment'
import { Choice } from './Choice'

/** 索引里的一条试次记录。
 * id 是 24 位十六进制的轨迹编号；trial 是试次目录名里的随机后缀；reward 是得分，没记录时为 null。
 */
type Trial = { id: string; branch?: string; date: string; trial: string; reward: number | null }
/** 选中试次的统计：call_count 是工具调用总数，tools 是每个工具的次数，last_tools 是最后 24 次调用的工具名。 */
export type Trace = Trial & { call_count: number; tools: Record<string, number>; last_tools: string[] }

/**
 * item 是当前任务包；current 是已经附加的 Trace，有就预先选中它；select 在点"附加到对话"后收到选中的 Trace；
 * close 关闭弹层。
 */
export function TracePicker({ item, current, select, close }: {
  item: Package; current?: Trace; select: (value: Trace) => void; close: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const [trials, setTrials] = useState<Trial[]>()
  const [id, setId] = useState(current?.id)
  const [detail, setDetail] = useState<Trace>()
  const [error, setError] = useState('')
  // 两个接口共用的前缀，形如 traces/<评测>/<任务编号>。
  const path = `traces/${keyOf(item)}`
  // 打开弹层并读取试次列表。
  // 已经附加的轨迹还在列表里就预先选中它，否则选最新的一条。
  // 卸载时取消请求并关掉 dialog。
  useEffect(() => {
    const el = ref.current!, ctl = new AbortController()
    el.showModal()
    request<Trial[]>(path, undefined, ctl.signal).then(rows => {
      setTrials(rows); setId(prev => rows.find(t => t.id === prev)?.id ?? rows[0]?.id)
    }).catch(e => { if (!ctl.signal.aborted) setError(errorText(e)) })
    return () => { ctl.abort(); el.close() }
  }, [path])
  // 选中项变化时读取它的统计；读取期间清空 detail，下面的 detail.id === id 再挡一次迟到的响应。
  useEffect(() => {
    if (!trials || !id) return
    const ctl = new AbortController()
    setError(''); setDetail(undefined)
    request<Trace>(`${path}/${id}`, undefined, ctl.signal).then(setDetail)
      .catch(e => { if (!ctl.signal.aborted) setError(errorText(e)) })
    return () => ctl.abort()
  }, [trials, path, id])
  return <dialog ref={ref} aria-label="选择轨迹" onCancel={close} onClick={e => { if (e.target === ref.current) close() }}>
    <div className="dialog-body"><div className="panel-head"><h2><Activity />选择轨迹</h2><button className="icon" onClick={close} title="关闭"><X /></button></div>
      <div className="dialog-content scroll">
        <p>{item.title} · 仅附加下面的摘要，不包含命令、推理或原始输出。</p>
        {trials?.length === 0 && <p className="empty">当前环境包还没有可读取的试次。</p>}{/* 试次下拉：时间、随机后缀和得分。
          下面只显示统计数字和工具名；后端报错（轨迹被改写或删除、读不完整）时显示错误文字。 */}
        {!!trials?.length && <Choice label="试次" value={id ?? ''} change={setId} options={trials.map(t => ({
          value: t.id, label: `${new Date(t.date).toLocaleString()} · ${t.trial} · 得分 ${t.reward ?? '未记录'}`,
        }))} />}
        {error ? <p className="error">{error}</p> : detail && detail.id === id ? <div className="trace-detail reveal">
          <div>{detail.branch || '未标注分支'}</div>
          <h3>工具调用 · {detail.call_count} 次</h3>
          {Object.entries(detail.tools).map(([tool, count]) => <div className="tool-bar" key={tool}><span>{tool}</span><meter min={0} max={detail.call_count} value={count} />{count}</div>)}
          {!!detail.last_tools.length && <><h3>最后 {detail.last_tools.length} 次调用顺序</h3><div className="event-chain">{detail.last_tools.map((tool, i) => <span key={i}>{i > 0 && <ArrowRight />}{tool}</span>)}</div></>}
          <div className="actions"><button onClick={close} className="btn">取消</button><button className="btn primary" onClick={() => { select(detail); close() }}><Check />附加到对话</button></div>
        </div> : trials?.length !== 0 && <div className="loading"><LoaderCircle className="spin" />正在读取试次…</div>}
      </div>
    </div>
  </dialog>
}
