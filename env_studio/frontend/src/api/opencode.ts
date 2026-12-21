/**
 * 前端与 Studio 托管的 OpenCode 服务之间的约定：用到的数据形状、发请求的函数、订阅事件流的函数。
 *
 * 请求都发往 /opencode/api/*，由 Studio 后端（env_studio/backend/opencode/proxy.py）转给服务：
 * 同源、走 Studio 自己的登录校验，前端不持有服务的地址和凭据，也调不到服务里没放行的接口。
 * 用到的接口（路径是 /opencode/api/ 之后的；带 → 的是返回的 JSON）：
 *
 *   GET    session                                 → { data: SessionInfo[] }            当前项目的会话
 *   POST   session                                 → { data: SessionInfo }              新建会话
 *   GET    session/{id}                            → { data: SessionInfo }              一个会话的状态（忙闲、模型、标题）
 *   PATCH  session/{id}          { title? }                                             改标题
 *   DELETE  session/{id}                                                                删除会话
 *   GET    session/{id}/message?order=asc&limit=200 → { data, cursor }                 会话的一页消息（默认最新在前；limit 上限 200，cursor.next 读下一页）
 *   POST   session/{id}/prompt   { text, metadata? }                                    发一条消息，服务随即开始执行（不等它结束）
 *   POST   session/{id}/interrupt                   → { interrupted: boolean }          停止当前这次执行
 *   POST   session/{id}/model     { model: ModelRef }                                   换模型或推理档位
 *   POST   session/{id}/revert/stage   { messageID }                                      暂存一次回退
 *   POST   session/{id}/revert/commit                                                     提交回退：这条消息之后的内容清掉
 *   GET    permission/request                      → { data: PermissionRequest[] }      等待用户确认的权限请求
 *   POST   session/{id}/permission/{requestID}/reply   { decision: once|always|reject }  回复一条权限请求
 *   GET    model                                   → { data: ModelInfo[] }              可用的模型和各自的推理档位
 *   GET    event                                   → 事件流（SSE），见 subscribe
 *
 * 助手面板（features/Assistant.tsx）和两组 hook（features/conversation.ts）是唯一的使用者。
 * 每条用户消息都带 metadata.studio（当前题包的草稿），服务里的项目级插件读它来给模型注入上下文、执行 adam_* 工具。
 */
/** 服务里一个模型的引用：providerID/id 是配置里的位置（例：baseline/solver），variant 是推理档位。 */
export type ModelRef = { providerID: string; id: string; variant?: string }
/** GET model 的一项：id 是配置里的键，modelID、name 是模型自己的名字，variants 是可选的推理档位（按声明的顺序，从低到高），limit 是声明的窗口大小。 */
export type ModelInfo = { id: string; modelID: string; providerID: string; name: string; variants: { id: string }[]; limit?: { context: number; output: number } }
/**
 * 一个会话。time 是几个时间戳（毫秒）：created、updated 总有；busy 是最近一次开始执行的时刻，idle 是最近一次空闲的时刻，
 * 所以"正在执行"就是 busy 晚于 idle。metadata.studio.task 记着它属于哪个题包（前端自己写上的）。parentID 有值表示它是子代理的会话。
 */
export type SessionInfo = {
  id: string; parentID?: string | null; agent?: string; model?: ModelRef; title?: string
  metadata?: Record<string, unknown>; outcome?: string
  /** 这段对话到目前为止的累计用量和费用（服务按每次模型调用累加）。 */
  tokens?: Tokens; cost?: number
  time: { created: number; updated: number; busy?: number; idle?: number }
}
/** 一次工具调用的状态：status 是进度；input 是参数；content 是给模型看的结果文字；metadata 里带工具自己的附加数据。 */
export type ToolState = {
  status: 'pending' | 'streaming' | 'running' | 'completed' | 'error'
  input?: Record<string, unknown>; content?: { type: string; text: string }[]; metadata?: Record<string, unknown>
  error?: string; time?: { created?: number; ran?: number; completed?: number }
}
/**
 * 助手消息里的一段内容。模型每一步（一次工具调用、一段文字）是一条独立的助手消息，一条消息的 content 里按顺序放着这些段。
 * 工具段带调用编号 id（权限请求用它指回这次调用）和工具名 name。
 * 服务还会给出别的种类（快照、步骤标记等），面板用不到它们，取用之前都先按 type 挑过，所以这里只列这三种。
 */
export type Part =
  | { type: 'text'; text: string }
  | { type: 'reasoning'; text: string }
  | { type: 'tool'; id: string; name: string; state: ToolState; time?: ToolState['time'] }
/**
 * 助手消息上服务记下的用量（tokens）：这一次模型调用带上的输入、缓存里读到的和写进的，以及生成的输出和推理。
 * 输入、缓存读写、输出、推理五项之和就是这次调用占用的上下文窗口。
 */
export type Tokens = { input: number; output: number; reasoning: number; cache: { read: number; write: number } }
/**
 * 一条消息。用户消息带 text 和 metadata（其中的 studio 是当时附上的草稿）；
 * 助手消息带 content、结束原因 finish 和出错时的 error，以及模型每一次调用记下的用量 tokens；type 为 idle 的是一次执行的收尾记录，只看它的 outcome（interrupted 表示被停止）；
 * type 为 synthetic 的是一条系统说明（前端在用户拒绝子代理的请求之后补上的），带 text，服务收到后会接着让模型处理；
 * type 为 compaction 的是一次压缩上下文的记录：status 是进行中、已完成、失败，reason 是自动还是手动，summary 是压出来的摘要（已完成时才有），
 *   最新一条记录之后的消息才是当前发给模型的上下文。
 */
export type Message = {
  id: string; type: 'user' | 'assistant' | 'idle' | 'synthetic' | 'compaction'; time?: { created: number }
  text?: string; metadata?: Record<string, unknown>
  agent?: string; model?: ModelRef; content?: Part[]; tokens?: Tokens
  finish?: string; error?: { type?: string; message?: string }; outcome?: string
  status?: 'running' | 'completed' | 'failed'; reason?: 'auto' | 'manual'; summary?: string
}
/** GET command 的一项：name 是斜杠后面的名字（例：init、review、exa:web_search_help），description 是候选列表里的说明，可以没有。 */
export type SlashCommand = { name: string; description?: string }
/**
 * 一条等待确认的权限请求：模型要做的操作（action）、涉及的对象（resources，例如要执行的命令）、"总是允许"时保存的规则（save）。
 * MCP 工具的请求对象只有一个 *，它要用的参数在 metadata.input 里（例：exa_web_search_exa 的 query）。
 */
export type PermissionRequest = {
  id: string; sessionID: string; action: string; resources: string[]; save?: string[]
  source?: { type: string; messageID?: string; id?: string }
  metadata?: { input?: Record<string, unknown> }
}
/** 后台任务的状态：running 是还在跑，其余三种是已经结束（任务列表里只会出现 running，结束后任务就从列表里消失）。 */
export type JobStatus = 'running' | 'completed' | 'error' | 'cancelled'
/**
 * 一条后台任务（GET experimental/job，只返回正在运行的）：sessionID 是启动它的会话；time 是开始（和结束）的毫秒时间戳。
 * 子代理带着子会话的编号 childSessionID、用的 agent 和描述；后台 shell 命令带着命令本身和它在服务命令表里的编号 shellID。
 */
export type Job =
  | { kind: 'subagent'; id: string; sessionID: string; status: JobStatus; title?: string; time: { started: number; completed?: number }; childSessionID: string; agent: string; description: string }
  | { kind: 'shell'; id: string; sessionID: string; status: JobStatus; title?: string; time: { started: number; completed?: number }; shellID: string; command: string }
  | { kind: 'image'; id: string; sessionID: string; status: JobStatus; title?: string; time: { started: number; completed?: number }; path: string; model: string }
/** 一条后台 shell 命令到目前为止的输出：cursor 是已读到的位置（字节数），truncated 为真表示输出太长、只给了末尾一段。 */
export type ShellOutput = { output: string; cursor: number; size: number; truncated: boolean }
/** 事件流里的一条事件：type 是种类，data 里几乎总带 sessionID；文字与推理的增量事件还带 assistantMessageID、delta。 */
export type OpencodeEvent = { type: string; data?: Record<string, unknown> & { sessionID?: string } }

const BASE = '/opencode/api/'

/** 从失败的响应里取出可显示的原因：Studio 代理的 detail，或服务自己的 message。 */
function reason(result: unknown, status: number) {
  const r = result as { detail?: unknown; message?: unknown; data?: { message?: unknown } } | null
  const detail = r?.detail ?? r?.message ?? r?.data?.message
  return typeof detail === 'string' && detail ? detail : `服务请求失败 (${status})`
}

/**
 * 发一次请求。path 是 /opencode/api/ 之后的路径；body 省略时 POST 也带一个空的 JSON（Studio 要求写请求声明 JSON 类型）。
 * 成功时把响应的 JSON 作为 T 返回；失败时抛 Error，消息取 reason()。
 * 成功但没有内容的响应（例如删除之后回的 204）也算成功，返回 null。
 */
export class RequestError extends Error {
  /** HTTP 状态码：会话不存在时是 404，调用方据此判断要不要新建一个。 */
  status: number
  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

export async function call<T>(method: 'GET' | 'POST' | 'PATCH' | 'DELETE', path: string, body?: unknown): Promise<T> {
  const response = await fetch(BASE + path, {
    method, headers: method === 'GET' ? {} : { 'Content-Type': 'application/json' },
    ...(method === 'GET' ? {} : { body: JSON.stringify(body ?? {}) }),
  })
  const result = await response.text().then(text => JSON.parse(text)).catch(() => null)
  if (!response.ok || (result === null && response.status !== 204)) throw new RequestError(reason(result, response.status), response.status)
  return result as T
}

/**
 * 订阅事件流。整个页面共用一条 EventSource 连接：第一个订阅者把它打开，最后一个退订时关掉。
 * 每条事件原样交给所有订阅者，由它们自己按 sessionID 过滤。连接断开时浏览器会自动重连。
 * 例：模型输出一段文字时订阅者依次收到 session.text.started、若干 session.text.delta、session.text.ended。
 */
type Listener = (event: OpencodeEvent) => void
const listeners = new Set<Listener>()
let source: EventSource | null = null
export function subscribe(listener: Listener) {
  listeners.add(listener)
  if (!source) {
    source = new EventSource(BASE + 'event')
    source.onmessage = e => {
      try {
        const event = JSON.parse(e.data) as OpencodeEvent
        listeners.forEach(item => item(event))
      } catch { /* 不是 JSON 的行忽略。 */ }
    }
  }
  return () => {
    listeners.delete(listener)
    if (!listeners.size) { source?.close(); source = null }
  }
}
