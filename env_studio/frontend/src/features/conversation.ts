/**
 * 助手会话的数据层：两块状态和把它们按"轮"整理好的纯函数。唯一的使用者是 Assistant.tsx。
 *
 * - useSessions(task)：一道题的会话列表和当前打开的那一个；
 * - useConversation(sessionID)：一个会话的消息、忙闲、等待确认的权限请求，以及正在输出的那段内容；
 * - turns()：把消息按"一条用户消息 + 其后的助手消息"整理成一轮一轮，再从里面找出待确认的卡片。
 *
 * 数据来自 Studio 托管的 OpenCode 服务（api/opencode.ts）。两块状态都靠服务的实时事件保持新鲜：
 * 收到相关事件后隔一小会儿重新读一次，期间文字和推理的增量直接拼在界面上，所以模型输出的是一个字一个字出来的。
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { call, subscribe, type Job, type Message, type ModelRef, type OpencodeEvent, type Part, type PermissionRequest, type SessionInfo } from '../api/opencode'
import { request, type Params } from '../environment'
import type { Action } from './Decision'
import { endReview, useWorkspace } from '../stores/workspace'

/** 新建会话时的标题；用户发出第一条消息后换成那条消息的开头。 */
export const UNTITLED = '新对话'
/** 助手的模式：task 是本题（每条消息带当前题目的草稿），overview 是总览（不针对某道题，带的是全部评测和执行框架的概览，接入和搭建评测也在这里做）。 */
export type Mode = 'task' | 'overview'
/** 总览模式的标记：会话的 metadata.studio.mode 是它时，这个会话属于总览；useSessions(OVERVIEW) 列出这些会话，每条消息的 metadata.studio 也带着它。 */
export const OVERVIEW = 'overview'
/** 以前"构建"模式的标记：这个模式已经并进总览，但服务里存着的旧会话还带着它，所以认会话属于哪里时照旧当成总览的（见 scopeOf）。新的会话不再写它。 */
export const FORMER_BUILD = 'build'
/** 一个会话范围对应哪种助手模式：总览的范围就是它的标记，其余的范围是题包的键，属于本题模式。 */
export function modeOf(scope: string): Mode {
  return scope === OVERVIEW ? OVERVIEW : 'task'
}
/** 一条权限规则：action 是操作（shell、edit、read 等），resource 是对象（文件名模式或 *），effect 是 allow、ask、deny。 */
export type Rule = { action: string; resource: string; effect: string }
/**
 * "完全访问"模式下给会话加的权限规则：一切放行。
 * 会话规则排在 agent 规则之后、后写的优先，所以 agent 里"改文件、执行命令要先确认"不再生效。
 * 含密钥的 .env 文件由服务里的项目级插件兜底，两种模式下都读不到。
 */
export const FULL_ACCESS: Rule[] = [{ action: '*', resource: '*', effect: 'allow' }]
/**
 * "逐项确认"模式下给会话加的权限规则：studio agent 自己声明的规则里，从第一条要问（ask）或禁止（deny）的起的全部。
 * 运行时从服务的 agent 列表读取，不在这里另写一份；改 agents/studio.md 就够了。
 * 例：读到的规则里 edit、shell 是 ask，browser 是 deny，它们连同其余 ask、deny 的规则成为会话规则；排在 deny 之后的 read *.env.example 的 allow 也带上，
 * 它是例外：不带上的话，会话里那条 read *.env.* 的 deny 排在 agent 规则之后，会盖过它。
 * 排在第一条 ask、deny 之前的规则不带（例：开头的 * → allow），那本来就是默认。
 *
 * 之所以要放在会话上：会话规则会传给这个会话派出的子代理，而子代理自带的规则里执行命令、改文件是放行的。
 * 不带这组规则时，模型把一条命令派给子代理就能绕过确认直接执行；带上之后，子代理执行前同样弹出确认。
 */
export function confirmRules(): Promise<Rule[]> {
  // agent 的声明只在服务重启时才会变，一次打开页面只读一次；读失败时不缓存，下次再试。
  confirming ??= call<{ data: { permissions?: Rule[] } }>('GET', 'agent/studio')
    .then(r => {
      const rules = r.data.permissions ?? []
      const first = rules.findIndex(rule => rule.effect === 'ask' || rule.effect === 'deny')
      return first < 0 ? [] : rules.slice(first)
    })
    .catch(e => { confirming = undefined; throw e })
  return confirming
}
let confirming: Promise<Rule[]> | undefined
/** 留下待确认卡片的工具：模型调用它们之后，工具结果里带着给界面的卡片数据（metadata.studio）。 */
const CARD_TOOLS = new Set(['adam_propose_patch', 'adam_create_branch', 'adam_prepare_evaluation', 'adam_edit_suite', 'adam_stop_evaluation', 'adam_connect_benchmark'])
/** 查询成绩的工具：查到的批次交给界面显示运行链接。 */
const RUN_TOOL = 'adam_get_results'
// 收到事件后隔这么久再重新读（毫秒）：把一阵连续的事件合并成一次读取。
const SETTLE = 160

function read(key: string) {
  try { return localStorage.getItem(key) || '' } catch { return '' }
}
function write(key: string, value: string) {
  try { localStorage.setItem(key, value) } catch { /* 浏览器禁止存储：下次打开时重新选会话。 */ }
}
/** 记住一个范围（题包键，或总览的标记）上次打开的会话，面板挂载时从 useSessions 读它。跳到别的题目或另一种模式的对话之前先调它（见 Assistant 的 jump）。 */
export function rememberChat(scope: string, id: string) {
  write(`studio:chat:v2:${scope}`, id)
}

/** 用户已经看过哪些对话的回复，记在服务器上（后端 assistant/panel.py）：before 是第一次使用运行时面板的时刻，ids 是会话编号 → 看的时候那段对话最近一次执行结束的时刻（都是毫秒）。 */
type Seen = { before: number; ids: Record<string, number> }
// 以前这份记录记在浏览器里时的键。
const SEEN = 'studio:seen:v1'
// 服务器上那份记录在手里的一份副本，runtimeOf 用它判断。
// 还没取回来时 before 是此刻：这之前就有了的对话都算看过，不会先把全部历史对话都提醒一遍。
let seen: Seen = { before: Date.now(), ids: {} }
/**
 * 从服务器取"已看过"的记录。第一次使用时服务器把此刻记下来当作分界线：这之前就有了的对话都算看过，
 * 用户不必把历史对话补看一遍，只有这之后的更新才提醒。
 * 以前这份记录记在浏览器里（studio:seen:v1）：服务器上还没有时把那份搬过去，分界线取两边更早的那个，搬完删掉。
 * 取不到时手里的副本不变。
 */
export async function loadSeen(): Promise<void> {
  try {
    seen = await request<Seen>('assistant/seen')
    let legacy: Partial<Seen> = {}
    try { legacy = JSON.parse(localStorage.getItem(SEEN) || 'null') ?? {} } catch { /* 旧记录损坏时当没有。 */ }
    if (!Object.keys(seen.ids).length && legacy.ids && legacy.before) {
      for (const [id, time] of Object.entries(legacy.ids)) if (Number.isFinite(time)) await request('assistant/seen', { session: id, time })
      if (legacy.before < seen.before) await request('assistant/seen', { before: legacy.before })
      seen = await request<Seen>('assistant/seen')
    }
    try { localStorage.removeItem(SEEN) } catch { /* 删不掉也不影响。 */ }
  } catch { /* 读不到就先用手里的副本。 */ }
}
/**
 * 记下一段对话已经看过，settled 是看的时候它最近一次执行结束的时刻。
 * 之后它再跑完一轮（这个时刻变晚），运行时面板就重新把它列为"有新回复"；用户在那里点"忽略"调的也是它。
 */
export function markSeen(id: string, settled: number) {
  seen.ids[id] = Math.max(seen.ids[id] ?? 0, settled)
  void request('assistant/seen', { session: id, time: settled }).catch(() => { /* 写不到服务器：副本里已经记下，这次打开的页面里不再提醒。 */ })
}
/**
 * 一段对话是不是还没说上话的空会话：以服务此刻的记录为准——标题还是"新对话"，并且一条消息都没有。
 * 不看界面上的缓存：用户刚发出第一条消息、标题和消息还没读到界面上时，缓存里它仍是空的，照缓存删会删掉正在进行的对话。
 * 读不到时当作不是空会话，宁可不删。
 */
export async function isEmptyChat(id: string): Promise<boolean> {
  try {
    const [info, messages] = await Promise.all([
      call<{ data: SessionInfo }>('GET', `session/${id}`), call<{ data: unknown[] }>('GET', `session/${id}/message?limit=1`)])
    return (info.data.title || UNTITLED) === UNTITLED && !messages.data.length
  } catch { return false }
}
/** 收起面板、切换模式或开新对话时，顺手删掉还没说上话的空会话（isEmptyChat 为真才删）。 */
export async function dropEmpty(id: string, left = () => true): Promise<void> {
  if (id && await isEmptyChat(id) && left()) await call('DELETE', `session/${id}`).catch(() => {})
}
/** 一个会话属于哪个助手的范围：总览模式的会话是总览的标记（旧构建模式的会话也算总览），本题模式的是题包的键；子代理的会话和别的 agent 建的会话没有。 */
function scopeOf(session: SessionInfo): string | undefined {
  const studio = session.metadata?.studio as { task?: unknown; mode?: unknown } | undefined
  if (studio?.mode === OVERVIEW || studio?.mode === FORMER_BUILD) return OVERVIEW
  return typeof studio?.task === 'string' && studio.task ? studio.task : undefined
}
/**
 * 运行时面板里的一段对话：scope 是它所属助手的范围，mode 是那种助手（本题或总览），running 表示服务正在为它执行，since 是这次执行开始的时刻，
 * settled 是最近一次执行结束的时刻（还没执行过是 0）。
 */
export type RuntimeEntry = { id: string; title: string; scope: string; mode: Mode; running: boolean; since: number; settled: number }
/**
 * 运行时面板要列出的对话：正在运行的，和运行结束但用户还没看过回复的。
 * "还没看过"比的是最近一次执行结束的时刻（time.idle）和上次看它的时刻（markSeen）：执行结束后服务还会再更新会话（生成摘要、套用权限），
 * 那些更新不该让看过的对话重新变成"有新回复"。还没说上话的空会话不列。
 * sessions 是项目里的全部会话，只看助手自己的对话（scopeOf 有值的），子代理的会话不算。
 */
export function runtimeOf(sessions: SessionInfo[]): RuntimeEntry[] {
  return sessions.filter(s => !s.parentID && scopeOf(s)).map(s => {
    const scope = scopeOf(s)!
    return { id: s.id, title: s.title || UNTITLED, scope, mode: modeOf(scope),
      running: (s.time.busy ?? 0) > (s.time.idle ?? 0), since: s.time.busy ?? 0, settled: s.time.idle ?? 0 }
    // 还没说上话的空会话没有回复可看，不列。
  }).filter(entry => entry.running || (entry.settled > Math.max(seen.before, seen.ids[entry.id] ?? 0)))
    // 运行中的排在前面（最近开始的在前），其后是有新回复的（最近回复的在前）。
    .sort((a, b) => Number(b.running) - Number(a.running) || (b.running ? b.since - a.since : b.settled - a.settled))
}

/**
 * 一个范围内的会话列表和当前打开的会话：一道题的（本题模式），或者总览模式的全部会话（scope 是 OVERVIEW）。
 * 会话存在服务里（不在这个浏览器里）；浏览器只在 localStorage 记着这个范围上次打开的是哪个会话（键名 studio:chat:v2:<题包键或 overview>）。
 * 返回：rows 是这个范围的会话（按更新时间从新到旧，不含子代理的会话），active 是当前会话的编号（可能还没有），
 *   activate 切换当前会话，ensure 保证有一个当前会话（没有就建一个，返回它的编号），create 新建一个并切换过去（返回新会话的编号），
 *   rename 改名，remove 删除所选会话，reload 重新读列表。
 */
export function useSessions(scope: string) {
  // scope 是题包的键（本题模式），或者是 OVERVIEW（总览模式的会话不属于任何一道题）。
  const mode = modeOf(scope)
  const storage = `studio:chat:v2:${scope}`
  const [rows, setRows] = useState<SessionInfo[]>([])
  // 每次进入题包都有独立的身份。例：A → B → A，第一次 A 的新建请求不能选中第二次 A 的会话。
  const binding = useMemo(() => ({
    id: read(storage), pending: undefined as Promise<string> | undefined, version: 0,
    named: new Set<string>(), titles: new Map<string, Promise<unknown>>(),
  }), [storage])
  const current = useRef<typeof binding | undefined>(binding)
  const [selected, setCurrent] = useState({ binding, id: binding.id })
  const active = selected.binding === binding ? selected.id : binding.id
  const here = useCallback(() => current.current === binding, [binding])
  useLayoutEffect(() => {
    current.current = binding
    setRows([])
    return () => {
      current.current = undefined
      const id = binding.id
      void dropEmpty(id, () => current.current?.id !== id)
    }
  }, [binding])
  const load = useCallback(async () => {
    const version = ++binding.version
    const all = (await call<{ data: SessionInfo[] }>('GET', 'session?limit=200')).data
    // 会话属于哪里记在 metadata.studio 里（scopeOf）：本题模式的会话带 task（题包的键），总览模式的会话带 mode；子代理的会话没有，也不单独列出。
    if (here() && binding.version === version) setRows(all.filter(s => scopeOf(s) === scope).sort((a, b) => b.time.updated - a.time.updated))
  }, [scope, here, binding])
  useEffect(() => {
    void load().catch(() => { /* 读不到列表时只是历史为空，不影响当前会话。 */ })
    let timer = 0
    const settle = () => { clearTimeout(timer); timer = window.setTimeout(() => void load().catch(() => {}), SETTLE) }
    const changes = /^session\.(created|updated|deleted|execution\.(started|succeeded|failed|cancelled)|revert\.committed)$/
    const unsubscribe = subscribe(event => { if (changes.test(event.type)) settle() })
    return () => { clearTimeout(timer); unsubscribe() }
  }, [load])
  function activate(id: string) {
    if (!here()) return
    binding.id = id
    write(storage, id)
    setCurrent({ binding, id })
  }
  /**
   * 保证有一个当前会话：有就直接返回它的编号；没有，或者它已经不存在了（missing），就按 permissions 建一个。
   * 同时发起的调用共用同一次新建。
   * 例：刷新页面时浏览器记着的会话已经在别处被删掉了，读它得到 404，面板以 missing 为真调用这个函数，于是建出一个新会话并切换过去。
   */
  async function ensure(permissions: Rule[], missing = false) {
    return !missing && active ? active : create(permissions)
  }
  /**
   * 新建一个空会话并切换过去；permissions 是它的权限规则（见 FULL_ACCESS 和 confirmRules）。会话属于哪里记在 metadata.studio 里（见 load）。
   * 已经有一次新建还没完成时直接等它，不再建第二个：面板刚打开（自动建的那个还没返回）就点了"新对话"，或者马上发了第一条消息，都只会得到一个空会话。
   */
  function create(permissions: Rule[]) {
    return binding.pending ??= (async () => {
      const session = (await call<{ data: SessionInfo }>('POST', 'session', { agent: 'studio', title: UNTITLED, metadata: { studio: mode === 'task' ? { task: scope } : { mode } }, permissions })).data
      if (!here()) void dropEmpty(session.id)
      else activate(session.id)
      return session.id
    })().finally(() => { binding.pending = undefined })
  }
  /** 手动命名优先于首条消息生成的标题。例：新建空会话后先改名，再发送第一条消息。 */
  async function rename(id: string, title: string, automatic = false) {
    const pending = binding.titles.get(id)
    if (pending) await pending.catch(() => {})
    if (automatic && binding.named.has(id)) return
    const writeTitle = call('PATCH', `session/${id}`, { title })
    binding.titles.set(id, writeTitle)
    try { await writeTitle }
    finally { binding.titles.delete(id) }
    if (!automatic) binding.named.add(id)
    if (!here()) return
    binding.version++
    setRows(list => list.map(row => row.id === id ? { ...row, title } : row))
  }
  /** 只处理用户确认过的编号。删除当前会话后让面板统一建一次新会话，其他情况保留输入和滚动位置。 */
  async function remove(ids: string[]) {
    const removed = new Set<string>()
    for (const id of ids) {
      if (modelWrites.has(id) || binding.titles.has(id)) continue
      try { await call('DELETE', `session/${id}`) }
      catch (e) { if ((e as { status?: number }).status !== 404) continue }
      removed.add(id)
      const review = useWorkspace.getState().review
      if (review?.session === id) endReview(review.part)
      void request('assistant/cards/forget', { session: id }).catch(() => {})
    }
    if (here()) {
      binding.version++
      setRows(list => list.filter(row => !removed.has(row.id)))
      if (removed.has(binding.id)) activate('')
    }
    return ids.filter(id => !removed.has(id))
  }
  return { rows, active, here, activate, ensure, create, rename, remove, reload: load }
}

/** 流式片段比历史接口先到。ordinal 区分同一步中的多段正文，ended 带的是本段全文。 */
type Fragment = { type: 'text' | 'reasoning'; ordinal: number; text: string; complete: boolean }
type StreamStep = { id: string; parts: Fragment[]; ended: boolean }
export type Live = { messageID: string; text: string; reasoning: string }

function appendFragment(steps: StreamStep[], event: string, data: NonNullable<OpencodeEvent['data']>) {
  const id = data.assistantMessageID
  if (typeof id !== 'string') return steps
  const type = event.startsWith('session.text.') ? 'text' : 'reasoning'
  const ordinal = Number(data.ordinal ?? 0)
  const step = steps.find(s => s.id === id)
  if (step?.ended) return steps
  const parts = step?.parts.slice() ?? []
  const index = parts.findIndex(p => p.type === type && p.ordinal === ordinal)
  const previous = parts[index]?.text ?? ''
  const complete = event.endsWith('.ended')
  const text = complete ? String(data.text ?? previous) : previous + String(data.delta ?? '')
  parts[index < 0 ? parts.length : index] = { type, ordinal, text, complete }
  const next = { id, parts, ended: false }
  return step ? steps.map(s => s === step ? next : s) : [...steps, next]
}

/** 只替换本次收过增量的文字，保留历史中的工具、卡片和其它步骤。 */
function withStream(history: Message[], steps: StreamStep[]): Message[] {
  if (!steps.length) return history
  const messages = history.slice()
  for (const step of steps) {
    const index = messages.findIndex(m => m.id === step.id)
    const message: Message = messages[index] ?? { type: 'assistant', id: step.id }
    const content = message.content?.slice() ?? []
    for (const part of step.parts) {
      const positions = content.flatMap((p, i) => p.type === part.type ? [i] : [])
      content[positions[part.ordinal] ?? content.length] = part
    }
    messages[index < 0 ? messages.length : index] = { ...message, content }
  }
  return messages
}

/** 服务安排的一次重试：第 attempt 次尝试模型接口，at 是重试的时刻（毫秒时间戳）。上一次失败的原因服务自己记在消息里，这里不再带。 */
export type Retry = { attempt: number; at: number }

/**
 * 读一个会话的全部消息，按时间正序（最旧在前）。
 * 接口默认"最新在前"，一页最多 200 条（limit 的上限）：先按 order=asc 读第一页，再跟着返回的 cursor.next 把后面的页读完。
 */
async function readHistory(sessionID: string): Promise<Message[]> {
  const messages: Message[] = []
  let path = `session/${sessionID}/message?order=asc&limit=200`
  for (let page = 0; path && page < 20; page++) {
    const { data, cursor } = await call<{ data: Message[]; cursor?: { next?: unknown } }>('GET', path)
    messages.push(...data)
    // 翻页令牌只认字符串；读不出来（接口变了或已经读完）就停在已读到的部分。
    path = cursor && typeof cursor.next === 'string' && cursor.next ? `session/${sessionID}/message?cursor=${encodeURIComponent(cursor.next)}&limit=200` : ''
  }
  return messages
}

/** 会话 id 是不是 root 的后代（root 派出的子代理，或子代理再派出的）：沿着 parentID 一层层往上找。查不到会话（已经删掉）时算不是。 */
async function descends(id: string, root: string): Promise<boolean> {
  for (let depth = 0; depth < 8 && id; depth++) {
    if (id === root) return true
    id = (await call<{ data: SessionInfo }>('GET', `session/${id}`)).data.parentID ?? ''
  }
  return false
}

/** 服务表单里的一道题（"提问"工具留下的）：带选项时从选项里选，custom 为真时也可以自己写一句。 */
export type FormField = { key: string; title?: string; description?: string; type: string; placeholder?: string; custom?: boolean; options?: { value: string; label: string; description?: string }[] }
/** 一张等待回答的表单：助手用"提问"工具问用户的一件事或几件事。回答或取消之后它就不在会话的表单列表里了。 */
export type FormInfo = { id: string; sessionID?: string; title?: string; fields: FormField[] }
export type FormAnswer = Record<string, string | string[]>

// 同一会话的模型选择顺序写入。例：第一档还在保存时连选第二、第三档，只需再写第三档。
// 离开后马上回到同一会话也要等这次写入，不能用旧的 GET 结果把滑块拉回去。
const modelWrites = new Map<string, { model: ModelRef; done: Promise<void> }>()

function saveModel(id: string, model: ModelRef) {
  const pending = modelWrites.get(id)
  if (pending) { pending.model = model; return pending.done }
  const write = { model, done: Promise.resolve() }
  modelWrites.set(id, write)
  write.done = (async () => {
    try {
      for (;;) {
        const desired = write.model
        try { await call('POST', `session/${id}/model`, { model: desired }) }
        catch (e) { if (write.model === desired) throw e }
        if (write.model === desired) return
      }
    } finally { modelWrites.delete(id) }
  })()
  return write.done
}

export function pendingModel(id: string) { return modelWrites.get(id)?.done }

/**
 * 一个会话的消息、忙闲、等待确认的权限请求、等待回答的提问和正在输出的内容。
 * sessionID 为空时什么都不读。
 * 等待确认的请求和等待回答的提问包括它派出的子代理发出的：子代理要用户确认或提问时，卡片显示在派出它的那个会话里。
 * 返回：messages、info（会话状态）、busy（服务正在为这个会话执行）、permissions（等用户确认的请求，含子代理的）、forms（等用户回答的提问，含子代理的）、
 *   live（正在输出的一步）、answerForm、skipForm（回答、跳过一张表单）、
 *   children（子代理会话编号 → 它最近一次执行的结果）、retry（服务排着的下一次重试）、
 *   missing（会话已经不存在）、error（最近一次读取失败的原因）、reload（立即重读）。
 */
export function useConversation(sessionID: string) {
  const [messages, setMessages] = useState<Message[]>([])
  const [info, setInfo] = useState<SessionInfo>()
  const [choice, setChoice] = useState<ModelRef>()
  const [permissions, setPermissions] = useState<PermissionRequest[]>([])
  // 等待回答的提问（服务的表单）：助手执行中用"提问"工具问用户，回答之前这一轮停在那个工具调用上。
  const [forms, setForms] = useState<FormInfo[]>([])
  const [steps, setSteps] = useState<StreamStep[]>([])
  const visible = useMemo(() => withStream(messages, steps), [messages, steps])
  const latest = steps.at(-1)
  const live = latest && !latest.ended ? {
    messageID: latest.id,
    text: latest.parts.filter(p => p.type === 'text').map(p => p.text).join('\n\n'),
    reasoning: latest.parts.filter(p => p.type === 'reasoning' && !p.complete).map(p => p.text).join('\n\n'),
  } : undefined
  const current = useRef(sessionID)
  const readVersion = useRef(0)
  // 服务安排的重试（session.retry.scheduled）：模型接口这次没成功，隔一会儿再试。下一次尝试开始或结束时清掉。
  const [retry, setRetry] = useState<Retry>()
  // 子代理的执行情况（子代理会话编号 → 最近一次执行的结果，如 running、succeeded、interrupted）："操作步骤"里派子代理的那一步用它说明子代理的现状。
  const [children, setChildren] = useState<Record<string, string>>({})
  // 读不到的那个会话的编号：只有它正是当前会话时才算 missing（刚新建的会话还没读过，不能算）。
  const [gone, setGone] = useState<{ id: string } | null>(null)
  const [error, fail] = useState('')
  // 别的会话与当前会话的亲缘（会话编号 → 它是不是当前会话的后代）：每个会话只查一次，换了当前会话就清掉。
  const kin = useRef(new Map<string, Promise<boolean>>())
  /** 发出请求或事件的那个会话，是不是当前会话或它派出的子代理。 */
  const related = useCallback((id: unknown): Promise<boolean> => {
    const other = typeof id === 'string' ? id : ''
    if (!other || other === sessionID) return Promise.resolve(other === sessionID)
    let known = kin.current.get(other)
    if (!known) kin.current.set(other, known = descends(other, sessionID).catch(() => false))
    return known
  }, [sessionID])
  const reload = useCallback(async () => {
    if (!sessionID || current.current !== sessionID) return
    const version = ++readVersion.current
    try {
      // 重新打开正在保存模型的会话时，成功和失败都以随后读到的服务端设置为准。
      await pendingModel(sessionID)?.catch(() => {})
      if (version !== readVersion.current) return
      const [status, history, pending, asking] = await Promise.all([
        call<{ data: SessionInfo }>('GET', `session/${sessionID}`),
        readHistory(sessionID),
        call<{ data: PermissionRequest[] }>('GET', 'permission/request'),
        call<{ data: FormInfo[] }>('GET', `session/${sessionID}/form`),
      ])
      if (version !== readVersion.current) return
      // 当前会话和它派出的子代理正在等确认的请求。
      const waiting = await Promise.all(pending.data.map(p => related(p.sessionID)))
      if (version !== readVersion.current) return
      setInfo(status.data)
      setChoice(undefined)
      setMessages(history)
      // 历史里的空壳消息不是最终回复，不能用它覆盖已上屏的增量。
      setSteps(list => {
        if (!list.length) return list
        const idle = (status.data.time.idle ?? 0) >= (status.data.time.busy ?? 0)
        return list.filter(step => {
          const saved = history.find(m => m.id === step.id)
          if (!saved) return true
          if (saved.finish || saved.error) return false
          if (!step.ended && !idle) return true
          return step.parts.some(p => {
            const part = saved.content?.filter(c => c.type === p.type)[p.ordinal]
            return p.text && (!part || part.type === 'tool' || part.text !== p.text)
          })
        })
      })
      setPermissions(pending.data.filter((_, i) => waiting[i]))
      // 这个会话里还没回答的提问（子代理的提问由事件 form.created 带进来）。
      setForms(asking.data)
      // 子代理的结果也记在对话里（服务投递结果时写的那条系统说明）：重新打开对话时，"操作步骤"里派子代理的那一步据此说明结果；实时事件带来的更新留着。
      const delivered = Object.fromEntries(history.flatMap(m => {
        if (m.type !== 'synthetic' || !m.text) return []
        const result = subagentNote(m.text)
        return result ? [[result.id, result.state]] : []
      }))
      setChildren(list => ({ ...delivered, ...list }))
      setGone(null)
      fail('')
    } catch (e) {
      if (version !== readVersion.current) return
      // 会话在别处被删掉了：交给调用方去新建一个。
      if ((e as { status?: number }).status === 404) setGone({ id: sessionID })
      else fail(e instanceof Error ? e.message : String(e))
    }
  }, [sessionID, related])
  useLayoutEffect(() => {
    current.current = sessionID
    kin.current.clear()
    setChoice(undefined); setMessages([]); setInfo(undefined); setSteps([]); setRetry(undefined); setForms([]); fail('')
    setPermissions([]); setChildren({})
    void reload()
    return () => { readVersion.current++; current.current = '' }
  }, [sessionID, reload])
  useEffect(() => {
    if (!sessionID) return
    let timer = 0
    // 增量直接显示；状态更新限频重读，连续工具事件也不能无限延后刷新。
    const settle = () => {
      if (!timer) timer = window.setTimeout(() => { timer = 0; void reload() }, SETTLE)
    }
    function apply(type: OpencodeEvent['type'], data: NonNullable<OpencodeEvent['data']>) {
      switch (type) {
        case 'session.text.started': case 'session.text.delta': case 'session.text.ended':
        case 'session.reasoning.started': case 'session.reasoning.delta': case 'session.reasoning.ended':
          setSteps(list => appendFragment(list, type, data))
          break
        // 模型接口这次没成功，服务隔一会儿重试：记下第几次、什么时候，状态条据此说明这段时间在等什么。
        case 'session.retry.scheduled':
          setRetry({ attempt: Number(data.attempt), at: Number(data.at) })
          break
        case 'session.step.started':
          setRetry(undefined)
          settle()
          break
        case 'session.step.ended': case 'session.step.failed':
          setSteps(list => list.map(s => s.id === data.assistantMessageID ? { ...s, ended: true } : s))
          settle()
          break
        case 'session.execution.interrupted': case 'session.execution.succeeded':
        case 'session.execution.failed': case 'session.execution.cancelled': case 'session.idle':
          setRetry(undefined)
          setSteps(list => list.map(s => ({ ...s, ended: true })))
          settle()
          break
        case 'session.revert.committed':
          setSteps([])
          settle()
          break
        case 'session.tool.called': case 'session.tool.success': case 'session.tool.error': case 'session.tool.failed':
        case 'session.execution.started': case 'session.inbox.delivered': case 'session.status': case 'session.updated':
        case 'session.compaction.started': case 'session.compaction.ended': case 'session.compaction.failed':
          settle()
          break
        case 'permission.asked':
          setPermissions(list => [...list.filter(p => p.id !== data.id), data as unknown as PermissionRequest])
          break
        case 'permission.replied':
          setPermissions(list => list.filter(p => p.id !== data.requestID))
          settle()
          break
        // 助手（或它派出的子代理）用"提问"工具问了用户：加进等待回答的列表；回答或跳过之后去掉。
        case 'form.replied': case 'form.cancelled':
          setForms(list => list.filter(f => f.id !== data.id))
          settle()
          break
      }
    }
    function handle(event: OpencodeEvent) {
      const data = event.data ?? {}
      if (event.type === 'server.connected') return settle()
      if (data.sessionID === sessionID) return apply(event.type, data)
      // 别的会话的事件只管三类，而且只管当前会话派出的子代理：它的权限请求、它的提问（确认卡和提问卡显示在这里），以及它每次执行的结束。
      const asked = event.type === 'permission.asked' || event.type === 'permission.replied' || event.type === 'form.created'
      const ended = /^session\.execution\.(started|succeeded|failed|cancelled|interrupted)$/.test(event.type)
      if (!asked && !ended) return
      const form = data.form as FormInfo | undefined
      void related(form?.sessionID ?? data.sessionID).then(yes => {
        if (!yes || current.current !== sessionID) return
        if (ended) setChildren(list => ({ ...list, [String(data.sessionID)]: event.type.slice('session.execution.'.length) }))
        else if (form) setForms(list => [...list.filter(f => f.id !== form.id), form])
        else apply(event.type, data)
      })
    }
    const unsubscribe = subscribe(handle)
    return () => { clearTimeout(timer); unsubscribe() }
  }, [sessionID, reload, related])
  /** 回答一张表单（POST session/<编号>/form/<表单编号>/reply）。 */
  const answerForm = useCallback((id: string, answer: FormAnswer) => call('POST', `session/${sessionID}/form/${id}/reply`, { answer }), [sessionID])
  /** 跳过一张表单（DELETE，带上原因）：助手收到"没人回答"和这句原因，自己拿主意继续。 */
  const skipForm = useCallback((id: string, message: string) => call('DELETE', `session/${sessionID}/form/${id}?message=${encodeURIComponent(message)}`, {}), [sessionID])
  return {
    model: choice ?? info?.model,
    choose(model: ModelRef) {
      if (!sessionID || current.current !== sessionID) return
      // 选择立即上屏，作废选择之前开始的历史读取；保存后再让服务端状态接管。
      ++readVersion.current
      setChoice(model)
      const saved = saveModel(sessionID, model)
      void saved.catch(() => {
        if (current.current === sessionID) setChoice(latest => latest === model ? undefined : latest)
      })
      return saved
    },
    messages: visible, info, permissions, forms, live, retry, children, missing: gone?.id === sessionID, error, reload, answerForm, skipForm,
    // busy 是最近一次开始执行的时刻，idle 是最近一次空闲的时刻；还没执行过时两者都没有。
    busy: (info?.time.busy ?? 0) > (info?.time.idle ?? 0),
  }
}

/**
 * 项目里所有会话正在运行的后台任务（子代理、后台 shell 命令），加上按编号查会话的索引（任务属于哪段对话）。
 * 服务的任务列表只列正在运行的任务，结束后自动消失。输入区运行时角标另按需要留意的会话数计算。
 * 收到执行和工具相关的事件后隔一小会儿重读；另外每 5 秒读一次，事件漏了也能赶上。
 * stop 停止一条任务：子代理中断它的会话；shell 命令从服务的命令表里移除，服务随之结束这个进程。停完重读列表。 */
export function useBackground() {
  const [jobs, setJobs] = useState<Job[]>([])
  const [sessions, setSessions] = useState<Record<string, SessionInfo>>({})
  const reload = useCallback(async () => {
    try {
      const [list, all] = await Promise.all([
        call<{ data: Job[] }>('GET', 'experimental/job'),
        call<{ data: SessionInfo[] }>('GET', 'session?limit=200'),
      ])
      setJobs(list.data)
      setSessions(Object.fromEntries(all.data.map(s => [s.id, s])))
    } catch { /* 读不到时列表保持原样，下一次再读。 */ }
  }, [])
  useEffect(() => {
    void reload()
    let timer = 0
    const settle = () => { clearTimeout(timer); timer = window.setTimeout(() => void reload(), SETTLE) }
    const changes = /^session\.(created|deleted|idle|status|execution\.(started|succeeded|failed|cancelled|interrupted)|tool\.(called|success|error))$/
    const unsubscribe = subscribe(event => { if (changes.test(event.type)) settle() })
    const poll = window.setInterval(() => void reload(), 5000)
    return () => { clearTimeout(timer); clearInterval(poll); unsubscribe() }
  }, [reload])
  /** 图片生成没有可以单独停止的对象，面板不为它提供停止按钮；这里什么都不做。 */
  async function stop(job: Job) {
    if (job.kind === 'shell') await call('DELETE', `shell/${job.shellID}`)
    else if (job.kind === 'subagent') await call('POST', `session/${job.childSessionID}/interrupt`)
    await reload()
  }
  return { jobs, sessions, reload, stop }
}

/**
 * 一轮对话：一条用户消息，加上其后到下一条用户消息之前的全部助手消息。
 * inContext 为假表示这一轮在最近一次成功的压缩之前，还照常显示，但不再发给模型；
 * compaction 是紧挨在这一轮前面的那条压缩记录，只有上下文起点所在的那一轮才有。
 */
export type Turn = { id: string; question?: Message; answers: Message[]; outcome?: string; inContext: boolean; compaction?: Message }
/** 工具留给界面的卡片：参数修改（patch）带着改动与生成时的草稿；其余几种就是 Decision.tsx 的 Action。revision 都是生成时的草稿版本。 */
export type Card =
  | { kind: 'patch'; partID: string; patch: Params; before: Params; revision: number }
  | { kind: Action['kind']; partID: string; action: Action; revision: number }

/**
 * 把消息整理成轮：遇到用户消息就开一轮，之后的助手消息和系统说明都归这一轮；idle 消息的 outcome（interrupted 等）记在它所属的这一轮上。
 * 开头就没有用户消息的助手消息（例如回退后残留）归入一轮没有提问的轮。
 */
export function turns(messages: Message[]): Turn[] {
  const list: Turn[] = []
  // 最近一次成功的压缩记录：它之后的消息才是当前发给模型的上下文，之前各轮不再发给模型。失败的压缩不改变上下文，不算起点。
  let boundary = -1
  for (const [index, message] of messages.entries()) if (message.type === 'compaction' && message.status !== 'failed') boundary = index
  // 还没有归到某一轮上的压缩记录：归到它后面的第一轮上，界面上在那里画出上下文的起点。
  let pending: Message | undefined
  const open = (message: Message, index: number): Turn => {
    const turn: Turn = { id: message.id, answers: [], inContext: index > boundary, compaction: pending }
    pending = undefined
    return turn
  }
  for (const [index, message] of messages.entries()) {
    if (message.type === 'compaction') pending = message
    else if (message.type === 'user') list.push({ ...open(message, index), question: message })
    else if (message.type === 'assistant' || message.type === 'synthetic') {
      if (!list.length) list.push(open(message, index))
      list.at(-1)!.answers.push(message)
    }
    else if (list.length) list.at(-1)!.outcome = message.outcome
  }
  return list
}

/** 一轮里的一段助手输出：text 是几条助手消息的文字（各段之间空一行），note 是紧随其后的一条系统说明（没有就缺省）。 */
export type Segment = { text: string; note?: string }

/**
 * 服务把子代理的结果投递给父会话时，写的是这样一条系统说明：<subagent sessionID="…" state="…" description="…">输出</subagent>。
 * 例：<subagent sessionID="ses_a" state="completed" description="Run echo">ok\n</subagent> 解析成 { id: 'ses_a', state: 'completed', description: 'Run echo', output: 'ok\n' }；
 *   不是这种形式（例如前端自己补的"用户拒绝了子代理的请求"）返回 undefined。
 */
const SUBAGENT_NOTE = /^<subagent sessionID="([^"]*)" state="([^"]*)"(?: description="([^"]*)")?>([\s\S]*)<\/subagent>$/
export function subagentNote(text: string): { id: string; state: string; description: string; output: string } | undefined {
  const match = SUBAGENT_NOTE.exec(text.trim())
  return match ? { id: match[1], state: match[2], description: match[3] ?? '', output: match[4] } : undefined
}

/**
 * 后台命令结束时，服务写给模型的说明：<shell id="…" state="…" command="…">输出</shell>，state 是 completed、cancelled 或 error。
 * 例：<shell id="sh_a" state="completed" command="sleep 5">done\n</shell> 解析成 { id: 'sh_a', state: 'completed', command: 'sleep 5', output: 'done\n' }；
 *   不是这种形式返回 undefined。
 * 命令原样嵌在引号里（服务不转义，命令里的引号会照原样出现），所以命令部分取到第一个「引号、大于号、换行」之前。
 */
const SHELL_NOTE = /^<shell id="([^"]*)" state="([^"]*)" command="([\s\S]*?)">\n([\s\S]*)\n<\/shell>$/
export function shellNote(text: string): { id: string; state: string; command: string; output: string } | undefined {
  const match = SHELL_NOTE.exec(text.trim())
  return match ? { id: match[1], state: match[2], command: match[3], output: match[4] } : undefined
}

/** 子代理的执行结果（事件里看到的，或结果说明里写的）在"操作步骤"里的说法。 */
export function outcomeLabel(outcome: string): string {
  return outcome === 'succeeded' || outcome === 'completed' ? '子代理已完成' : outcome === 'running' || outcome === 'pending' ? '后台运行中' : '子代理已停止'
}

/**
 * 把一轮里的助手消息和系统说明按先后顺序分段：每遇到一条系统说明就结束当前段。
 * 例：一轮里依次是助手消息"已派出子代理"、系统说明"用户拒绝了它的请求"、助手消息"好的，已停止"，得到两段：
 *   第一段 text 是"已派出子代理"、note 是那句说明；第二段 text 是"好的，已停止"。
 */
export function segmentsOf(turn: Turn): Segment[] {
  const list: Segment[] = []
  for (const message of turn.answers) {
    if (message.type === 'synthetic') {
      const open = list.at(-1)
      if (open && !open.note) open.note = message.text ?? ''
      else list.push({ text: '', note: message.text ?? '' })
    } else {
      const text = (message.content ?? []).flatMap(p => (p.type === 'text' ? [p.text] : [])).join('\n\n')
      const open = list.at(-1)
      if (open && !open.note) open.text = [open.text, text].filter(Boolean).join('\n\n')
      else list.push({ text })
    }
  }
  return list
}

/** 一次工具调用（助手消息 content 里的一段）。 */
export type ToolPart = Part & { type: 'tool' }

/** 一轮里的全部工具调用（按发生的顺序）。 */
export function toolsOf(turn: Turn): ToolPart[] {
  return turn.answers.flatMap(a => (a.content ?? []).filter((p): p is ToolPart => p.type === 'tool'))
}

/** 工具结果里留给界面的卡片数据（metadata.studio）：没有、或这次调用没有成功时返回 undefined。 */
function studioOf(part: ToolPart): Record<string, unknown> | undefined {
  const data: unknown = part.state.metadata?.studio
  return part.state.status === 'completed' && typeof data === 'object' && data !== null && !Array.isArray(data) ? data as Record<string, unknown> : undefined
}

/** 一轮里留下的待确认卡片：一轮只应有一张（服务里的工具保证），取第一张。 */
export function cardOf(turn: Turn): Card | undefined {
  for (const part of toolsOf(turn)) {
    const data = studioOf(part)
    if (!data || !CARD_TOOLS.has(part.name)) continue
    if (data.kind === 'patch') {
      return { kind: 'patch', partID: part.id, patch: data.patch as Params, before: data.before as Params, revision: Number(data.revision) }
    }
    const { revision, ...action } = data
    return { kind: data.kind as Action['kind'], partID: part.id, action: action as unknown as Action, revision: Number(revision) }
  }
  return undefined
}

/** 一轮里查到并留给界面显示运行链接的批次。 */
export function runsOf(turn: Turn): { id: string; benchmark: string }[] {
  return toolsOf(turn).filter(p => p.name === RUN_TOOL).map(p => studioOf(p)).filter(Boolean)
    .map(data => ({ id: String(data!.id), benchmark: String(data!.benchmark) }))
}

/** 一轮里模型写下的全部文字，各段之间空一行。 */
export function textOf(turn: Turn): string {
  return turn.answers.flatMap(a => (a.content ?? []).flatMap(p => (p.type === 'text' ? [p.text] : []))).join('\n\n')
}

/** 一轮里推理过程的全文（已经写完的部分；正在输出的部分在 live 里）。 */
export function reasoningOf(turn: Turn): string {
  return turn.answers.flatMap(a => (a.content ?? []).flatMap(p => (p.type === 'reasoning' ? [p.text] : []))).join('\n\n')
}

/** 回复里正文之前的时间线上的一块：一段思考过程，或者一条消息里调用的工具。 */
export type Block = { kind: 'reasoning'; id: string; text: string; live?: boolean } | { kind: 'tools'; parts: ToolPart[] }

/**
 * 把一轮里各条助手消息按先后排成时间线：每条消息先列它的思考过程，再列它调用的工具，所以一段思考过程总在它引出的工具调用前面。
 * 文字从合并过增量的消息里读；live 仅标记当前还在输出的思考块。
 * 例：一轮里第一条消息思考后调用了一次 shell，第二条消息思考后直接写了回答，时间线是 [思考1, 工具(shell), 思考2]；回答的文字不在其中。
 */
export function blocksOf(turn: Turn, live?: Live): Block[] {
  const list: Block[] = []
  for (const message of turn.answers) {
    if (message.type !== 'assistant') continue
    const parts = message.content ?? []
    const current = live?.messageID === message.id && !!live.reasoning
    const reasoning = parts.flatMap(p => (p.type === 'reasoning' ? [p.text] : [])).join('\n\n')
    if (reasoning) list.push({ kind: 'reasoning', id: message.id, text: reasoning, live: current })
    // todowrite 不进时间线：它写下的计划由计划卡显示（PlanCard.tsx）。
    const tools = parts.filter((p): p is ToolPart => p.type === 'tool' && p.name !== 'todowrite')
    if (tools.length) list.push({ kind: 'tools', parts: tools })
  }
  return list
}

/** 一轮里服务记下的错误（例如被停止），取最后一条助手消息的。 */
export function failureOf(turn: Turn): string | undefined {
  const error = turn.answers.at(-1)?.error
  if (!error) return undefined
  // 被用户停止时服务写的也是一句英文说明，换成界面自己的说法。
  return error.type === 'aborted' || turn.outcome === 'interrupted' ? undefined : error.message
}

/** 工具调用用时的毫秒数；还在执行时 undefined。 */
export function durationOf(part: ToolPart): number | undefined {
  const { created, completed } = part.time ?? part.state.time ?? {}
  return created != null && completed != null && completed >= created ? completed - created : undefined
}
