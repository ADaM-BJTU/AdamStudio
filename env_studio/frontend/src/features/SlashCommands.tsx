/**
 * 输入框里的斜杠命令：在输入框开头敲 "/" 时弹出的候选列表，以及发送时分派命令要用的两个判断。
 * 命令分两类：
 * - 服务里的命令（GET command）：/init、/review、/goal 这样的提示模板，以及 MCP 服务带来的提示（例：/exa:web_search_help），
 *   以后在 .opencode/commands/ 里加的 markdown 也算。模板和参数由服务展开，前端只负责列出和转交（POST session/<编号>/command）。
 * - 会话操作（SESSION_COMMANDS）：不经过模型、由面板自己执行：/new 新对话，/compact 压缩上下文。
 *
 * 发送时的规则和 OpenCode 自己的界面一致：开头是认得的命令名就按命令执行，不认识的照普通消息发出去。
 * 例：输入 "/review src/auth.ts" 后发送，面板请服务执行命令 review、参数是 "src/auth.ts"，服务把模板展开成一条消息交给模型；
 *   输入 "/compact" 后发送，面板直接请服务压缩这段对话。
 */
import { useRef, type RefObject } from 'react'
import { call, type SlashCommand } from '../api/opencode'
import { usePopoverPlace } from './Popover'

/** 会话操作：name 是斜杠后面的名字，label 是它在候选列表里的中文名。 */
export type SessionCommand = { name: string; label: string; description: string }
export const SESSION_COMMANDS: SessionCommand[] = [
  { name: 'new', label: '新对话', description: '开始一段新的对话' },
  { name: 'compact', label: '压缩上下文', description: '把前面的对话压成摘要，腾出上下文' },
]

/** 候选列表里的一项：local 为真的是会话操作，否则是服务里的命令（label 就是名字）。 */
export type Candidate = { name: string; label: string; description?: string; local?: boolean }

let listed: Promise<SlashCommand[]> | undefined
/** 服务里的命令清单：只在第一次用到时读一次；读不到时下次再试。 */
export function serverCommands(): Promise<SlashCommand[]> {
  return listed ??= call<{ data: SlashCommand[] }>('GET', 'command').then(r => r.data)
    .catch(e => { listed = undefined; throw e })
}

/** 一条斜杠命令拆开后的样子：name 是斜杠后面到第一个空白为止的名字，args 是它后面的参数。 */
export type Parsed = { name: string; args: string }

/** 输入的内容是不是一条斜杠命令：以 "/" 开头、后面跟着名字时返回名字和参数，否则返回 undefined。 */
export function parseSlash(text: string): Parsed | undefined {
  const match = /^\/([^\s]+)(?:\s+([\s\S]*))?$/.exec(text)
  return match ? { name: match[1], args: (match[2] ?? '').trim() } : undefined
}

/** 按斜杠后面已经敲出的部分过滤候选：会话操作在前，服务里的命令在后。 */
export function candidates(commands: SlashCommand[], typed: string): Candidate[] {
  const wanted = typed.toLowerCase()
  const local = SESSION_COMMANDS.filter(item => item.name.startsWith(wanted))
    .map(item => ({ name: item.name, label: item.label, description: item.description, local: true }))
  const server = commands.filter(item => item.name.toLowerCase().startsWith(wanted))
    .map(item => ({ name: item.name, label: item.name, description: item.description }))
  return [...local, ...server]
}

/**
 * 候选列表：贴在输入框上方，位置按侧栏算（Popover.tsx 的 usePopoverPlace，以输入框为锚点），外壳样式和"模型与思考强度"浮窗共用。
 * index 是高亮的那一项，choose 在点选或按键确认时收到那一项。
 */
export function SlashMenu({ items, index, choose, anchor }: {
  items: Candidate[]; index: number; choose: (item: Candidate) => void; anchor: RefObject<HTMLTextAreaElement | null>
}) {
  const menu = useRef<HTMLDivElement>(null)
  usePopoverPlace(menu, anchor)
  return <div ref={menu} className="slash-menu scroll" role="listbox" aria-label="斜杠命令">
    {items.map((item, i) => <button key={item.name} role="option" aria-selected={i === index} onClick={() => choose(item)}>
      <b>/{item.name}</b>{item.local && <span>{item.label}</span>}{item.description && <small>{item.description}</small>}
    </button>)}
  </div>
}
