/**
 * 后台任务的列表：项目里所有对话正在后台运行的任务——子代理、后台 shell 命令、图片生成。
 * 每一行说明它是什么、来自哪段对话、已经运行了多久；子代理和后台命令可以停止，后台命令可以展开看输出。
 * 来自当前这道题的对话可以点"查看对话"跳过去。
 * 服务的任务列表只有正在运行的任务，结束后自动从列表里消失（conversation.ts 的 useBackground）。
 * 它是"运行时"面板（Runtime.tsx）的下半部分。
 */
import { useEffect, useState } from 'react'
import { Bot, CircleStop, Image as ImageIcon, Terminal } from 'lucide-react'
import { call, type Job, type SessionInfo, type ShellOutput } from '../api/opencode'
import { errorText } from '../environment'
import { UNTITLED } from './conversation'

/** 已经运行了多久：不满一分钟显示秒数，否则显示几分几秒。 */
export function elapsed(started: number, now: number): string {
  const seconds = Math.max(0, Math.floor((now - started) / 1000))
  return seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`
}

/** 一条后台命令到目前为止的输出：点"查看输出"展开，展开期间每秒读一次；任务结束时这一行整个消失，它也随之卸载。 */
function Output({ shellID }: { shellID: string }) {
  const [open, setOpen] = useState(false)
  const [text, setText] = useState('')
  useEffect(() => {
    if (!open) return
    const read = () => void call<{ data: ShellOutput }>('GET', `shell/${shellID}/output`).then(r => setText(r.data.output)).catch(() => {})
    read()
    const timer = window.setInterval(read, 1000)
    return () => clearInterval(timer)
  }, [open, shellID])
  return <>
    <button className="toggle" onClick={() => setOpen(!open)}>{open ? '收起输出' : '查看输出'}</button>
    {open && <pre className="shell-output">{text || '（还没有输出）'}</pre>}
  </>
}

export function JobList({ jobs, sessions, task, stop, jump, notify }: {
  /** 正在运行的任务，以及按编号查会话的索引。 */
  jobs: Job[]; sessions: Record<string, SessionInfo>
  /** 当前题包的键：任务来自它的对话时才能跳转。 */
  task: string
  stop: (job: Job) => Promise<void>; jump: (sessionID: string) => void; notify: (text: string) => void
}) {
  // 现在的时刻每秒更新一次，用来说明每个任务已经运行了多久。
  const [now, setNow] = useState(Date.now())
  useEffect(() => { const tick = window.setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(tick) }, [])
  return <>
    {!jobs.length && <p className="empty">没有正在运行的后台任务</p>}
    <ol className="jobs">{jobs.map(job => {
      const session = sessions[job.sessionID]
      const here = !session?.parentID && (session?.metadata?.studio as { task?: string } | undefined)?.task === task
      return <li key={job.id} data-kind={job.kind}>
        {job.kind === 'shell' ? <Terminal /> : job.kind === 'subagent' ? <Bot /> : <ImageIcon />}
        <div>
          {job.kind === 'subagent' && <><b>子代理</b><p>{job.description || job.title}</p><small>agent：{job.agent}</small></>}
          {job.kind === 'shell' && <><b>后台命令</b><code>{job.command}</code><Output shellID={job.shellID} /></>}
          {job.kind === 'image' && <><b>图片生成</b><p>{job.title}</p><small>模型：{job.model}</small></>}
          <div className="meta">
            <span>{job.status === 'running' ? '运行中' : '正在结束'} · 已运行 {elapsed(job.time.started, now)}</span>
            <span>来自对话：{session ? (session.title || UNTITLED) + (here ? '' : '（其他题包）') : '未知会话'}</span>
            {here && <button className="link" onClick={() => jump(session.id)}>查看对话</button>}
          </div>
        </div>
        {job.kind !== 'image' && <button className="icon stop" title="停止" aria-label="停止" onClick={() => void stop(job).catch(e => notify(errorText(e)))}><CircleStop /></button>}
      </li>
    })}</ol>
  </>
}
