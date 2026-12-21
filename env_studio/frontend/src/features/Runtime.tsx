/**
 * "运行时"面板：跨全部助手集中看两样东西。题目助手有很多个（每道题一个），总览助手只有一个，用户在它们之间换着对话时靠这个面板知道该回哪一段。
 * - 对话：正在运行的，和运行结束但用户还没看过回复的（conversation.ts 的 runtimeOf）。
 *   点一段对话直接跳过去：属于当前题目、当前模式的就地切换，属于别的题目或另一种模式的，先把它记成那边的当前会话，再切过去（Assistant 的 jump）。
 *   点"忽略"只是不再提醒（markSeen）：这段对话留在它所属助手的"会话历史"按钮里。
 * - 后台任务：子代理、后台命令、图片生成（BackgroundTasks.tsx 的 JobList）。
 */
import { useEffect, useState } from 'react'
import { BellDot, LoaderCircle } from 'lucide-react'
import { keyOf, request, type Package } from '../environment'
import type { Job, SessionInfo } from '../api/opencode'
import { OVERVIEW, UNTITLED, type RuntimeEntry } from './conversation'
import { Sheet } from './EvaluationSheet'
import { JobList, elapsed } from './BackgroundTasks'
import { when } from './evaluation'
import { useWorkspace } from '../stores/workspace'

let catalog: { revision: number; promise: Promise<Record<string, string>> } | undefined
/** 题包键 → 标题。题包清单按目录的版本读一次：版本（工作区的 catalogRevision）没变就沿用上一次的，接入了评测、新建了分支之后重读，新题包的标题才对得上。
 *  读不到时下次再试，面板里就显示题包键。 */
function titles(): Promise<Record<string, string>> {
  const revision = useWorkspace.getState().catalogRevision
  if (catalog?.revision !== revision) {
    const promise = request<Package[]>('packages')
      .then(items => Object.fromEntries(items.map(item => [keyOf(item), item.title || item.task_id])))
      .catch(e => { if (catalog?.promise === promise) catalog = undefined; throw e })
    catalog = { revision, promise }
  }
  return catalog.promise
}

/** 对话属于哪个助手：总览模式的写"总览助手"（以前构建模式的对话也算总览），本题模式的写题目的标题。 */
function owner(entry: RuntimeEntry, known: Record<string, string>): string {
  return entry.mode === OVERVIEW ? '总览助手' : known[entry.scope] ?? entry.scope
}

export function RuntimeSheet({ entries, scope, current, jobs, sessions, task, stop, jump, ignore, activate, close, notify }: {
  /** 运行中和有新回复的对话，新的在前。 */
  entries: RuntimeEntry[]
  /** 当前助手的范围（题包键或 OVERVIEW）和当前打开的会话：属于它自己的那一段标成"当前对话"。 */
  scope: string; current: string
  /** 后台任务及其用到的参数，原样交给 JobList；activate 是切到当前题目的一段对话。 */
  jobs: Job[]; sessions: Record<string, SessionInfo>; task: string
  stop: (job: Job) => Promise<void>; activate: (sessionID: string) => void
  jump: (entry: RuntimeEntry) => void; ignore: (entry: RuntimeEntry) => void
  close: () => void; notify: (text: string) => void
}) {
  const [known, setKnown] = useState<Record<string, string>>({})
  // 现在的时刻每秒更新一次，用来说明每段对话已经运行了多久。
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    void titles().then(setKnown, () => {})
    const tick = window.setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(tick)
  }, [])
  return <Sheet title="运行时" close={close} className="background-tasks runtime">
    <div className="dialog-content scroll">
      <h3>对话</h3>
      <p>正在运行的对话，和运行结束但还没看过回复的对话。点一段直接跳过去；点了"忽略"的对话只留在它所属助手的会话历史里。</p>
      {!entries.length && <p className="empty">没有运行中或有新回复的对话</p>}
      <ol className="jobs conversations">{entries.map(entry => {
        const here = entry.id === current && entry.scope === scope
        return <li key={entry.id} data-state={entry.running ? 'running' : 'unread'}>
          {entry.running ? <LoaderCircle className="spin" /> : <BellDot />}
          <div>
            <b>{entry.title || UNTITLED}{here && ' · 当前对话'}</b>
            <div className="meta">
              <span>{entry.running ? `运行中 · 已 ${elapsed(entry.since, now)}` : '有新回复'}</span>
              <span>{owner(entry, known)}</span>
              <span>{entry.running ? '开始于' : '回复于'} {when(new Date(entry.running ? entry.since : entry.settled).toISOString())}</span>
            </div>
          </div>
          <div className="row-actions">
            <button className="link" onClick={() => { jump(entry); close() }}>{here ? '回到对话' : '查看对话'}</button>
            <button className="link" onClick={() => ignore(entry)}>忽略</button>
          </div>
        </li>
      })}</ol>
      <h3>后台任务</h3>
      <JobList jobs={jobs} sessions={sessions} task={task} stop={stop} jump={activate} notify={notify} />
    </div>
  </Sheet>
}
