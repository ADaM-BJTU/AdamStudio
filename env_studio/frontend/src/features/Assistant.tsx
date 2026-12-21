/**
 * adam 助手面板（工作台右侧）：针对当前题包的草稿，用对话得到"参数调整建议"和"下一步操作"，都要用户在卡片上确认之后才会改动草稿或提交评测。
 *
 * 对话由 Studio 托管的 OpenCode 服务完成（src/api/opencode.ts）；助手也能像普通的编码助手一样读项目文件、执行命令、派出子代理。
 * 面板自己只做这些事：
 * 1. 会话：一道题可以有多个会话，都存在服务里。"会话历史"对话框列出它们，"新对话"开一个；没说上话的空会话在离开这道题时删掉。
 * 2. 发消息：send() 把当前草稿（题包、参数、锁定项、父分支、评测中心的请求、附加的轨迹）放进消息的 metadata.studio 一起发出；
 *    服务里的项目级插件据此给模型注入"当前环境"，并执行 adam_* 工具。
 *    开头是斜杠命令的消息按命令分派：/new、/compact 由面板执行，其余认得的命令交给服务展开（features/SlashCommands.tsx）。
 * 3. 显示：消息按轮渲染（features/conversation.ts 的 turns）——用户的话、过程时间线、Studio 工具的运行卡、
 *    模型的文字（边生成边显示）、以及卡片：模型调用 adam_propose_patch 留下参数提议（Suggestion.tsx），
 *    调用 adam_create_branch、adam_prepare_evaluation 等留下待确认的操作（Decision.tsx），调用 adam_get_results 留下运行链接。
 *    卡片处理过的状态（已应用、已忽略、回执）按那次工具调用的编号记在服务器上（后端 assistant/cards.py）。
 *    模型接口出错时：服务自动重试的那段时间状态条写着第几次重试（RetryWait）；重试也没成功、或者服务判断重试没用时，
 *    回复末尾显示原因和"重试"按钮，点一下把这条提问原样再发一次。
 * 4. 控制：停止（interrupt）、回到某条消息重新开始（revert）、权限确认卡、模型与思考强度（ModelMenu.tsx）、权限模式（逐项确认 / 完全访问）、
 *    上下文用量（ContextUsage.tsx，输入框下方的一行）。
 *
 * 快捷按钮只是替用户写好一句提问，和用户自己输入完全一样。
 */
import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Activity, ArrowDown, ArrowUp, ArrowUpRight, BellRing, Check, FolderSearch, GitBranch, History, Inbox, MessageSquarePlus, PanelRightClose, Paperclip, RotateCcw, Shield, ShieldAlert, ShieldCheck, SlidersHorizontal, Square, Undo2, X } from 'lucide-react'
import { motion } from 'motion/react'
import { ModelMenu, selectionOf } from './ModelMenu'
import { errorText, keyOf, request, type Branch, type Package, type Spec } from '../environment'
import { applyWidth, clampWidth, saveWidth, savedWidth } from './assistantWidth'
import { Suggestion, glide } from './Suggestion'
import { Decision, requestID, RunLink } from './Decision'
import type { Batch } from './evaluation'
import { ShellStep } from './ToolViews'
import { brief, briefOf, toolNames } from './activity'
import { TurnActivity } from './TurnActivity'
import { GuideDialog } from './GuideDialog'
import { ChatHistory } from './ChatHistory'
import { RuntimeSheet } from './Runtime'
import { FormattedText } from './FormattedText'
import { EnergyOrb } from './EnergyOrb'
import type { DraftState } from '../stores/draftStore'
import { TracePicker, type Trace } from './TracePicker'
import { loadCards, markCard, useCards, type CardChange, type CardState } from '../stores/cards'
import { showEditor, useWorkspace } from '../stores/workspace'
import { call, type Message, type ModelInfo, type ModelRef, type PermissionRequest, type SlashCommand } from '../api/opencode'
import { ContextUsage, usageOf, type CompactionSettings } from './ContextUsage'
import { ContextBoundary } from './ContextBoundary'
import { useChatScroll } from './useChatScroll'
import { PlanCard, planOf, planOpen } from './PlanCard'
import { SESSION_COMMANDS, SlashMenu, candidates, parseSlash, serverCommands, type Candidate, type Parsed } from './SlashCommands'
import { FORMER_BUILD, FULL_ACCESS, OVERVIEW, UNTITLED, cardOf, confirmRules, failureOf, loadSeen, blocksOf, runsOf, segmentsOf, shellNote, subagentNote, textOf, turns, useBackground, type Card, type Mode, type RuntimeEntry, type ToolPart, type FormAnswer, type FormField, type FormInfo, type Retry, type Turn, type Rule, markSeen, modeOf, rememberChat, runtimeOf, dropEmpty, pendingModel, useConversation, useSessions } from './conversation'

/**
 * 欢迎区的快捷按钮：label 是按钮文字，prompt 是替用户写好的一句提问。
 * 点下去就把 prompt 当作用户消息发出去，和用户自己输入完全一样：上屏、交给模型、留在会话里，模型据此回复并留下待确认的卡片。
 * 例：点"推荐一项调整"，对话里出现一条用户消息"根据当前任务的题面和参数，推荐一项有依据的参数调整……"，随后是模型的回复和参数提议卡片。
 * 没有 prompt 的按钮只是把 label 填进输入框，等用户补充或直接发送。
 */
type Prompt = { label: string; prompt?: string }
/** "接入新评测"替用户写好的那句提问：欢迎区里叫这个名字的快捷按钮发的就是它，目录窄栏的加号（stores/workspace 的 startConnect）在总览助手里发的也是它。 */
const CONNECT_PROMPT = '检查项目里有没有尚未接入的评测目录：有的话给出待确认的接入卡片，没有就告诉我。'
/**
 * 以前卡片的处理结果记在浏览器里（每个范围一份，键是 studio:cards:v1:<范围>）；现在记在服务器上，所以第一次打开时把旧记录搬过去。
 * 一个范围搬完才删它的键；中途出错（服务没起来）时剩下的留在浏览器里，下次打开再搬。
 */
async function migrateCards() {
  for (const key of Object.keys(localStorage).filter(key => key.startsWith('studio:cards:v1:'))) {
    const saved = JSON.parse(localStorage.getItem(key) || '{}') as Record<string, CardChange>
    for (const [part, change] of Object.entries(saved)) await request('assistant/cards', { part, ...change })
    localStorage.removeItem(key)
  }
}
/** 权限模式：ask 是逐项确认（改文件、执行命令都要用户点头），full 是完全访问（都不再询问，只有含密钥的 .env 仍然读不到）。 */
type Access = 'ask' | 'full'
/** 助手上次处于哪种模式（本题或总览），记在浏览器里；换一道题打开面板时沿用。 */
const MODE_KEY = 'studio:mode:v1'
// 构建模式已经并进总览，它留在浏览器里的三个键没有用了，页面加载时清掉。
// 例：上次停在构建模式的改成总览；另两个是构建模式上次打开的对话和旧的权限记录，对话本身还在服务里，归在总览的会话历史下。
try {
  if (localStorage.getItem(MODE_KEY) === FORMER_BUILD) localStorage.setItem(MODE_KEY, OVERVIEW)
  localStorage.removeItem(`studio:chat:v2:${FORMER_BUILD}`)
  localStorage.removeItem(`studio:access:v1:${FORMER_BUILD}`)
} catch { /* 浏览器禁止存储：没有要清的。 */ }

/** 权限请求里的操作在确认卡上的说法。 */
const actionNames: Record<string, string> = {
  edit: '修改文件', write: '写入文件', shell: '执行命令', read: '读取文件', webfetch: '访问网页', websearch: '联网搜索',
  exa_web_search_exa: '联网搜索', exa_web_fetch_exa: '访问网页',
  external_directory: '访问项目外的目录', subagent: '派出子代理', skill: '加载技能',
}

/**
 * 一条权限请求涉及的对象，给确认卡和拒绝时的说明用：resources 里的每一项，一行一个。
 * MCP 工具的请求只带一个 *，看不出要做什么，这时改用它的参数（例：exa_web_search_exa 显示搜索词，exa_web_fetch_exa 显示网址）。
 */
function targetOf(request: PermissionRequest): string {
  const input = request.metadata?.input
  const unnamed = request.resources.length === 1 && request.resources[0] === '*'
  return unnamed && input ? brief(input) || '*' : request.resources.join('\n')
}

const shellStates = { completed: '已结束', cancelled: '已停止', error: '失败' }

/**
 * 对话里的一条系统说明。
 * 后台命令结束时服务写的是 <shell id=… state=… command=…>输出</shell>（conversation.ts 的 shellNote）：
 *   画成和 shell 工具一样的双段轻纸面命令条（ShellStep），不把整条命令和全部输出摊开在对话里。
 * 服务投递子代理结果的说明是 <subagent …>输出</subagent> 的形式（conversation.ts 的 subagentNote），换成一句话加输出；
 * 其余说明（例如前端在用户拒绝子代理的请求之后补上的那句）照原样显示。
 */
function SystemNote({ text }: { text: string }) {
  const shell = shellNote(text), result = subagentNote(text)
  if (shell) return <div className="steps shell-note" role="status">
    <ShellStep label="后台命令" command={shell.command} state={shellStates[shell.state as keyof typeof shellStates] ?? shell.state}
      error={shell.state === 'error'} output={shell.output} />
  </div>
  if (!result) return <p className="system-note">{text}</p>
  const output = result.output.trim()
  return <div className="system-note">
    <p>子代理{result.description ? `「${result.description}」` : ''}：{result.state === 'completed' || result.state === 'succeeded' ? '已完成' : result.state === 'running' ? '运行中' : '已停止'}{output ? '，返回：' : '。'}</p>
    {output && <pre>{output.length > 2000 ? output.slice(0, 2000) + '…' : output}</pre>}
  </div>
}

/**
 * 权限确认卡：模型（或它派出的子代理）要做一件需要用户点头的事，等用户回复之前这一轮不会继续。
 * 用琥珀色标出等待授权的操作，sub 为 true 表示请求来自子代理。
 */
function PermissionCard({ request, reply, sub }: { request: PermissionRequest; reply: (decision: 'once' | 'always' | 'reject') => void; sub?: boolean }) {
  return <div className="permission" role="alert">
    <div className="permission-head">
      <ShieldAlert />
      <strong>{sub ? '子代理需要你的确认' : '操作授权'}</strong><span className="run-badge">待确认</span>
    </div>
    {!!request.save?.length && <p className="permission-hint">“总是允许”会替整个项目记住规则 {request.save.join('、')}，之后不再询问。</p>}
    <div className="permission-target"><b>{actionNames[request.action] ?? request.action}</b><code>{targetOf(request)}</code></div>
    <div className="actions">
      <button className="dismiss" onClick={() => reply('reject')}>拒绝</button>
      {request.save?.length ? <button className="btn" onClick={() => reply('always')}>总是允许</button> : null}
      <button className="btn primary" onClick={() => reply('once')}><Check />允许一次</button>
    </div>
  </div>
}

/** 正在生成的那一步到此刻为止的文字，末尾带一个闪烁的光标。这一步的思考过程在时间线里（conversation.ts 的 blocksOf），排在它引出的工具调用前面。 */
function LiveView({ text }: { text: string }) {
  return <div className="live-text"><FormattedText text={text} /></div>
}

/**
 * 状态条里"等一会儿再重试"的那句话。服务安排重试时给了时刻（at）和第几次（attempt），这里每半秒重算一次还差几秒。
 * 例：at 是 4 秒后、attempt 是 2 时是"4 秒后第 2 次重试"；过了时刻、下一步还没开始时是"正在第 2 次重试"。
 */
function RetryWait({ retry }: { retry: Retry }) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 500)
    return () => window.clearInterval(timer)
  }, [])
  const left = Math.max(0, Math.ceil((retry.at - now) / 1000))
  return <>{left ? `${left} 秒后第 ${retry.attempt} 次重试` : `正在第 ${retry.attempt} 次重试`}</>
}

/** 评测通知带的 metadata.studio.notice（后端 assistant/watch.py 的 notice）：这个批次到了哪个阶段，现在的成绩。 */
type EvaluationNotice = { kind: 'evaluation'; stage: 'started' | 'half' | 'finished'; batch: string; benchmark: string; name: string; state: string; state_label: string; total: number; scored: number; passed: number }

/** 一道题当前选中的是不是这个选项（多选题看选中的列表里有没有它）。 */
function pickedOf(picked: Record<string, string | string[]>, field: FormField, value: string): boolean {
  const current = picked[field.key]
  return Array.isArray(current) ? current.includes(value) : current === value
}

/**
 * 提问卡：助手执行中用"提问"工具请用户拿主意，回答之前这一轮停在那个工具调用上。
 * 方案 C 纸面编辑风 × Studio 朱红左竖线：
 * - 单题直接铺满卡片宽度；多题时右上角出现短横线进度条，逐题切换或点短横线直达；
 * - 带选项时按数字键 1–9 或点击选中，选中项左侧出现朱红竖线与反白键帽（多选题为圆角方框）；
 * - 允许自定义输入时输入框与"跳过 / 回答"同行融合，写字即覆盖该题选中项，按 Enter 直接提交或进入下一题。
 */
function QuestionCard({ form, reply, skip }: { form: FormInfo; reply: (id: string, value: FormAnswer) => Promise<unknown>; skip: (id: string, message: string) => Promise<unknown> }) {
  const [step, setStep] = useState(0)
  const [picked, pick] = useState<Record<string, string | string[]>>({})
  const [own, write] = useState<Record<string, string>>({})
  const [busy, wait] = useState(false), [error, fail] = useState('')
  const total = form.fields.length
  const index = Math.min(step, Math.max(0, total - 1))
  const field = form.fields[index]
  const multi = field?.type === 'multiselect'
  const allowCustom = !!field && (!field.options?.length || field.custom)

  function answered(f: FormField): boolean {
    if (own[f.key]?.trim()) return true
    const current = picked[f.key]
    return Array.isArray(current) ? current.length > 0 : current !== undefined
  }

  function choose(f: FormField, value: string) {
    // 点选预设选项时清掉这道题的自定义草稿，以明确这次选中了预设。
    write(list => (list[f.key] ? { ...list, [f.key]: '' } : list))
    pick(list => {
      const current = list[f.key]
      return { ...list, [f.key]: f.type === 'multiselect'
        ? Array.isArray(current) ? (current.includes(value) ? current.filter(v => v !== value) : [...current, value]) : [value]
        : value }
    })
  }

  // 非输入态下支持按 1–9 快捷键直接选择当前题目的对应选项。
  useEffect(() => {
    if (!field?.options?.length || busy) return
    function onKey(e: KeyboardEvent) {
      const tag = (document.activeElement as HTMLElement | null)?.tagName
      if (document.querySelector('dialog[open]') || tag === 'INPUT' || tag === 'TEXTAREA' || e.metaKey || e.ctrlKey || e.altKey) return
      const n = Number(e.key)
      if (n >= 1 && n <= (field.options?.length ?? 0)) {
        e.preventDefault()
        choose(field, field.options![n - 1].value)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [field, busy])

  async function submit() {
    if (index < total - 1) { setStep(index + 1); return }
    wait(true); fail('')
    try {
      const value: FormAnswer = {}
      for (const item of form.fields) {
        const typed = own[item.key]?.trim()
        if (typed) value[item.key] = typed
        else if (picked[item.key] !== undefined) value[item.key] = picked[item.key]
      }
      await reply(form.id, value)
    } catch (e) { fail(errorText(e)) }
    finally { wait(false) }
  }

  async function pass() {
    wait(true); fail('')
    try { await skip(form.id, '用户跳过了这个问题，请你按自己的判断继续。') }
    catch (e) { fail(errorText(e)) }
    finally { wait(false) }
  }

  if (!field) return null
  const hasAnswer = form.fields.some(answered)
  return <div className="question-card" role="alert">
    <div className="ask-top">
      <span className="ask-kicker"><i aria-hidden="true" />adam助手想先问你</span>
      {total > 1 && <div className="ask-steps" role="tablist" aria-label="问题进度">
        {form.fields.map((f, i) => <button key={f.key} type="button" className="ask-step-dash"
          data-active={i === index || undefined} data-done={i !== index && answered(f) || undefined}
          title={f.title || `第 ${i + 1} 题`} onClick={() => setStep(i)} />)}
      </div>}
    </div>
    <fieldset disabled={busy}>
      {field.title && <legend className="ask-q">{field.title}</legend>}
      {field.description && <p className="ask-desc">{field.description}</p>}
      {!!field.options?.length && <div className="ask-options">
        {field.options.map((option, i) => {
          const active = !own[field.key]?.trim() && pickedOf(picked, field, option.value)
          return <button type="button" className="ask-opt" key={option.value} aria-pressed={active} onClick={() => choose(field, option.value)}>
            <span className="ask-num" data-multi={multi || undefined}>{active && multi ? <Check /> : i + 1}</span>
            <span className="ask-opt-main">
              <span className="ask-opt-label">{option.label}</span>
              {option.description && <small className="ask-opt-desc">{option.description}</small>}
            </span>
          </button>
        })}
      </div>}
    </fieldset>
    {error && <p className="error" role="alert">{error}</p>}
    <div className="ask-foot">
      {allowCustom && <input className="ask-input" aria-label={field.title || '自定义回答'} disabled={busy}
        placeholder={field.placeholder || (field.options?.length ? '或者自己写一句' : '写下你的回答')}
        value={own[field.key] ?? ''}
        onChange={e => write(list => ({ ...list, [field.key]: e.target.value }))}
        onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing && (answered(field) || hasAnswer)) { e.preventDefault(); void submit() } }} />}
      <button type="button" className="ask-skip" disabled={busy} onClick={() => void pass()}>跳过</button>
      <button type="button" className="btn primary ask-submit" disabled={busy || (index === total - 1 && !hasAnswer)} onClick={() => void submit()}>
        {index < total - 1 ? '下一题' : <><Check />回答</>}
      </button>
    </div>
  </div>
}

type BatchIdentity = Pick<Batch, 'id' | 'benchmark' | 'plan_key' | 'request_id' | 'created'>

/**
 * 例：旧页面从评测中心启动，服务器只有通知，没有原卡回执。复用通知读到的批次，不再提交或登记监视。
 * 有卡片幂等号时按编号认领。旧版中心用随机号，要求同一会话、紧邻启动通知、完整计划唯一匹配且时间顺序正确。
 * 这里只补显示，服务端明示的回执（包括取消）始终优先。
 */
function withLaunchReceipts(rounds: Turn[], cards: Record<string, CardState>, batches: Map<string, BatchIdentity>) {
  if (!batches.size) return cards
  const result = { ...cards }
  const used = new Set(Object.values(cards).map(state => state.batch?.id))
  const plans = new Map<string, { part: string; index: number }[]>()
  for (const [index, turn] of rounds.entries()) {
    const card = cardOf(turn)
    if (card?.kind === 'evaluate') {
      const key = card.action.config?.plan_key ?? card.action.plan?.plan_key
      if (key) {
        const parts = plans.get(key) ?? []
        parts.push({ part: card.partID, index })
        plans.set(key, parts)
      }
    }
    const notice = turn.question && noticeOf(turn.question)
    if (!notice || notice.stage !== 'started' || used.has(notice.batch)) continue
    const batch = batches.get(notice.batch)
    if (!batch || batch.benchmark !== notice.benchmark || !batch.plan_key) continue
    const matches = plans.get(batch.plan_key)
    if (!matches) continue
    const byId = batch.request_id?.startsWith('card-')
    const origin = byId ? matches.find(m => requestID(m.part) === batch.request_id) : matches.length === 1 ? matches[0] : undefined
    if (!origin || result[origin.part]?.receipt || result[origin.part]?.status) continue
    const previous = rounds[origin.index], source = cardOf(previous)
    if (source?.kind !== 'evaluate' || source.action.config?.benchmark !== batch.benchmark) continue
    if (!byId) {
      if (origin.index !== index - 1) continue
      const written = previous.answers.find(a => a.content?.some(p => p.type === 'tool' && p.id === origin.part))?.time?.created
      const started = Date.parse(batch.created), notified = turn.question?.time?.created
      if (!written || !notified || !(written <= started && started <= notified)) continue
    }
    result[origin.part] = { receipt: '已提交评测', batch: { id: batch.id, benchmark: batch.benchmark } }
    used.add(batch.id)
  }
  return result
}

/** 一条用户消息是不是 Studio 发的评测通知；是时返回它的 notice。 */
function noticeOf(message: Message): EvaluationNotice | undefined {
  const studio = message.metadata?.studio as { notice?: EvaluationNotice } | undefined
  return studio?.notice?.kind === 'evaluation' ? studio.notice : undefined
}

const stageLabels = { started: '评测已启动', half: '评测已过半', finished: '评测已结束' }

/**
 * 这段对话里每个批次的那张评测通知卡：键是批次编号，值是它到此刻最新的一条通知，和第一条通知所在的那一轮。
 * 一个批次从启动到结束（已启动、已过半、已结束）是一条生命周期，对话里只画一张卡：留在第一条通知的那一轮，内容换成最新的一条，
 * 后面几条通知的那一轮只排助手的回复，不再各画一张。
 * 例：同一个批次先后来了"已启动"和"已结束"两条通知时，卡片只有一张，画在"已启动"那一轮，写着"评测已结束"。
 */
function noticeCards(turns: Turn[]): Map<string, { notice: EvaluationNotice; turn: Turn }> {
  const cards = new Map<string, { notice: EvaluationNotice; turn: Turn }>()
  for (const turn of turns) {
    const notice = turn.question && noticeOf(turn.question)
    if (!notice) continue
    const card = cards.get(notice.batch)
    if (card) card.notice = notice
    else cards.set(notice.batch, { notice, turn })
  }
  return cards
}

/**
 * 评测通知卡：评测启动后 Studio 盯着这个批次，在已启动、已过半、结束时往对话里发一条通知，助手据此回复。
 * 卡上写着阶段、是哪个题单和到此刻的成绩；下面的运行链接（RunLink）显示批次的实时状态，点一下到评测中心看这一批。
 */
function NoticeCard({ notice, onBatch }: { notice: EvaluationNotice; onBatch: (batch: Batch) => void }) {
  return <div className="notice" role="status"><BellRing />
    <div>
      <strong>{stageLabels[notice.stage]}</strong>
      <p>{notice.name} · 共 {notice.total} 次{notice.stage !== 'started' && ` · 已出成绩 ${notice.scored} 次，通过 ${notice.passed}`}{notice.stage === 'finished' && ` · ${notice.state_label}`}</p>
      <RunLink id={notice.batch} benchmark={notice.benchmark} onBatch={onBatch} />
    </div>
  </div>
}

/**
 * 助手面板左边缘的拖拽把手（视觉上是一个窄条，对读屏软件隐藏）：左右拖动改变面板宽度，双击恢复默认宽度。
 * - 挂载时套用保存的宽度（features/assistantWidth.ts）；
 * - 按下：只响应主按钮的主指针，记下起点横坐标和面板当前的宽度；
 * - 拖动：宽度 = 按下时的宽度 +（起点横坐标 − 当前横坐标），限制在允许的范围内，写进外层 .studio 元素的 --assistant-width；
 *   拖动期间给 .studio 加 data-dragging，样式据此关掉过渡动画，宽度才能跟手；
 * - 松手：保存当时的宽度；
 * - 双击：清除保存的宽度，回到样式的默认值。
 * 拖动过程中不经过 React，所以不会引起界面重渲染。
 */
function AssistantGrip() {
  const grip = useRef<HTMLDivElement>(null)
  const drag = useRef<{ x: number; width: number } | null>(null)
  const studioOf = () => grip.current!.closest<HTMLElement>('.studio')!
  useLayoutEffect(() => { applyWidth(studioOf(), savedWidth()) }, [])
  return <div ref={grip} className="assistant-grip" aria-hidden="true" title="拖动调整宽度，双击恢复默认"
    onPointerDown={e => {
      if (e.button !== 0 || !e.isPrimary) return
      const studio = studioOf()
      drag.current = { x: e.clientX, width: studio.querySelector<HTMLElement>('.assistant')!.offsetWidth }
      e.currentTarget.setPointerCapture(e.pointerId)
      studio.dataset.dragging = ''
    }}
    onPointerMove={e => {
      if (!drag.current || !e.currentTarget.hasPointerCapture(e.pointerId)) return
      applyWidth(studioOf(), clampWidth(drag.current.width + drag.current.x - e.clientX))
    }}
    onPointerUp={() => {
      if (!drag.current) return
      saveWidth(clampWidth(studioOf().querySelector<HTMLElement>('.assistant')!.offsetWidth))
    }}
    onLostPointerCapture={() => {
      drag.current = null
      delete studioOf().dataset.dragging
    }}
    onDoubleClick={() => { const studio = studioOf(); applyWidth(studio, undefined); saveWidth(undefined) }} />
}

type Props = { item: Package; spec: Spec; draft: DraftState; close: () => void; notify: (text: string) => void; applied: () => void }

/**
 * 助手面板的外壳：记着现在处于哪种模式——本题（带上当前题目的信息）或总览（不针对某道题）——并记在浏览器里。
 * 切换模式时把里面的面板整个重新挂载（key 绑定模式）：每种模式各有各的会话列表、输入框内容和滚动位置，互不串台。
 * 目录窄栏的加号发来的"接入新评测"请求在这里只把助手切到总览（接入不针对某道题）；那句提问等总览的面板挂载之后由它发出。
 */
export function Assistant(props: Props) {
  const [mode, setModeState] = useState<Mode>(() => {
    // 记着的不是总览时（第一次打开，或者更早的记录）都从本题模式开始；记着旧的构建模式时它已经并进总览，从总览开始。
    try { const saved = localStorage.getItem(MODE_KEY); return saved === OVERVIEW || saved === FORMER_BUILD ? OVERVIEW : 'task' } catch { return 'task' }
  })
  function setMode(next: Mode) {
    try { localStorage.setItem(MODE_KEY, next) } catch { /* 浏览器禁止存储：只在本次打开的页面里生效。 */ }
    setModeState(next)
  }
  // 别处发来的"接入新评测"请求（目录窄栏的加号，见 stores/workspace 的 startConnect）：把助手切到总览。
  // 请求本身不清，留给总览的面板发完那句提问再清：助手已经停在总览时这个函数什么都不做，那句提问同样由面板发出去。
  const connecting = useWorkspace(s => s.connecting)
  useEffect(() => {
    if (connecting && mode !== OVERVIEW) setMode(OVERVIEW)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [connecting])
  return <Panel key={mode} {...props} mode={mode} setMode={setMode} />
}

/**
 * 助手面板（一种模式下的全部界面）。
 * props：item、spec 是当前题包及其 manifest，draft 是草稿（App.tsx 的 Workspace 传入）；close 收起面板；
 * notify 弹提示条；applied 在一条建议被应用到草稿之后调用；mode 是当前模式，setMode 切换模式（见 Assistant）。
 * 本题模式下每条消息都带着当前题目的草稿；总览模式下只带模式的标记和评测中心当前的请求，与题目有关的界面（锁定项、附加轨迹）不显示。
 */
function Panel({ item, spec, draft, close, notify, applied, mode, setMode }: Props & { mode: Mode; setMode: (mode: Mode) => void }) {
  const overview = mode === OVERVIEW, tasked = mode === 'task'
  // 会话存在服务里；浏览器只记着这个范围上次打开的是哪个会话（useSessions）。
  // 范围在本题模式下是题包的键，在总览模式下就是模式的标记；权限模式（下面的 accessScope）也按它各记一份。
  const scope = tasked ? keyOf(item) : mode
  const chats = useSessions(scope)
  const chat = useConversation(chats.active)
  // 项目里所有对话正在运行的后台任务（子代理、后台命令）：输入区运行时按钮上的角标和"后台任务"面板用它们。
  const background = useBackground()
  const [text, setText] = useState('')
  // sending：正在把消息发出去（服务收到之后算在 chat.busy 里）；queued：已经上屏、服务还没确认的那条用户消息。
  const [sending, setSending] = useState(false)
  const [queued, setQueued] = useState<string>()
  // inbox：已经交给服务、还没送到模型面前的"引导"（助手正在执行时发出去的话，服务在下一步的边界才把它插进对话）。
  const [inbox, setInbox] = useState<{ session: string; id: string; text: string }[]>([])
  // 点了停止、界面还没确认会话空闲的这段时间：按钮显示"正在停止"，不重复发请求。
  const [stopping, setStopping] = useState(false)
  const busy = sending || chat.busy
  // focus：欢迎区里高亮的快捷按钮序号（0 表示没有），同时决定欢迎区那个光球的状态。
  const [focus, setFocus] = useState(0)
  // trace：用户附加到对话里的试次轨迹摘要（TracePicker 选出来的），之后的消息都会带上它的编号。
  const [trace, attach] = useState<Trace>()
  const [picker, setPicker] = useState(false)
  const [guide, showGuide] = useState(false)
  // 会话历史里的选择、编辑与确认只在弹窗打开时保留。
  const [history, showHistory] = useState(false)
  // 运行时面板是否打开；seenTick 在"已看过"的记录变化后加一，让下面的对话列表重新算一遍。
  const [runtime, showRuntime] = useState(false)
  const [seenTick, setSeenTick] = useState(0)
  // "已看过"的记录记在服务器上（conversation.ts 的 loadSeen）：面板挂载时取一次，取到后重算一遍。
  useEffect(() => { void loadSeen().then(() => setSeenTick(tick => tick + 1)) }, [])
  // 正在看的这段对话只要空闲就算看过：记下它最近一次执行结束的时刻。
  const watched = background.sessions[chats.active]
  const watchedIdle = !!watched && !watched.parentID && (watched.time.busy ?? 0) <= (watched.time.idle ?? 0)
  useEffect(() => {
    if (watched && watchedIdle) { markSeen(watched.id, watched.time.idle ?? 0); setSeenTick(tick => tick + 1) }
  }, [watched, watchedIdle])
  // 运行中和有新回复的对话（跨全部题目助手和总览助手），运行时面板用它们，输入区运行时按钮上的角标是它们的数量。
  // 正在看的空闲对话直接排除，不等上面的记录写完，角标不会闪一下。
  const activity = useMemo(() => runtimeOf(Object.values(background.sessions)).filter(entry => !(watchedIdle && entry.id === watched.id)),
    [background.sessions, seenTick, watchedIdle, watched?.id])
  // rewind：点了"回到这里"、等待确认的那一轮。
  const [rewind, setRewind] = useState('')
  // 模型列表来自服务；当前会话用的是哪一个记录在会话里（chat.info.model）。
  const [models, setModels] = useState<ModelInfo[]>([])
  const current = selectionOf(models, chat.model)
  // 斜杠命令：服务里的命令清单读一次；输入框开头正在敲命令名时列出候选（SlashCommands.tsx），slashIndex 是高亮的那一项，slashHidden 是按 Esc 收起过。
  const [commands, setCommands] = useState<SlashCommand[]>([])
  const [slashIndex, setSlashIndex] = useState(0)
  const [slashHidden, setSlashHidden] = useState(false)
  // 自动压缩的设置（开关、余量、保留量）：上下文浮窗里显示，也能改了保存。
  const [compaction, setCompaction] = useState<CompactionSettings>()
  const options = !slashHidden && text.startsWith('/') && !/\s/.test(text) ? candidates(commands, text.slice(1)) : []
  // 敲出的正好是一个完整的命令名：这时按 Enter 直接执行，不用先在候选里确认一次。
  const exact = options.length === 1 && options[0].name.toLowerCase() === text.slice(1).toLowerCase()
  // 权限模式记在服务器上（后端 assistant/panel.py，每个范围一份：一道题，或总览），面板挂载或换了范围时取回来，之后套用到会话上。
  // 取回来之前按逐项确认处理：宁可多问一次，也不先放开。
  const accessScope = scope
  const [permission, setPermission] = useState<{ scope: string; value: Access }>()
  const access = permission?.scope === scope ? permission.value : 'ask'
  const setAccess = (value: Access) => setPermission({ scope, value })
  useEffect(() => {
    const ctl = new AbortController(), legacyKey = `studio:access:v1:${accessScope}`
    void request<{ access: Access | null }>(`assistant/access?scope=${encodeURIComponent(accessScope)}`, undefined, ctl.signal).then(({ access }) => {
      // 以前权限模式记在浏览器里（studio:access:v1:<范围>）：服务器上还没记过时把那份搬过去，搬完删掉。
      let legacy: Access | null = null
      try { legacy = localStorage.getItem(legacyKey) === 'full' ? 'full' : null } catch { /* 读不出来就当没有。 */ }
      if (!ctl.signal.aborted) setAccess(access ?? legacy ?? 'ask')
      if (access === null && legacy) void request('assistant/access', { scope: accessScope, access: legacy }).then(() => localStorage.removeItem(legacyKey)).catch(() => { /* 没搬过去就留着，下次再搬。 */ })
      else { try { localStorage.removeItem(legacyKey) } catch { /* 删不掉也不影响。 */ } }
    }).catch(() => { /* 读不到就按逐项确认。 */ })
    return () => ctl.abort()
  }, [accessScope])
  // 当前权限模式下会话要带的规则：完全访问是一切放行，逐项确认是 studio agent 声明的要问和禁止的规则（见 conversation.ts）。
  const rulesFor = (): Promise<Rule[]> => access === 'full' ? Promise.resolve(FULL_ACCESS) : confirmRules()
  // 卡片的处理结果记在服务器上（assistant/cards.py），键是那次工具调用的编号；这里只是它的一份副本。
  const savedCards = useCards()
  const [batches, setBatches] = useState(() => new Map<string, BatchIdentity>())
  // 进度每四秒刷新，但批次身份不变。只留匹配需要的字段，不保留逐题结果。
  function rememberBatch({ id, benchmark, plan_key, request_id, created }: Batch) {
    if (!plan_key || batches.has(id)) return
    setBatches(prev => new Map(prev).set(id, { id, benchmark, plan_key, request_id, created }))
  }
  // 以前记在浏览器里的处理结果搬到服务器；搬完再取一次，搬过去的记录才会出现在手里这份副本里。
  const [migrated, setMigrated] = useState(false)
  useEffect(() => { void migrateCards().catch(() => {}).finally(() => setMigrated(true)) }, [])
  // send 是异步的：真正发请求时要从 draftRef 读最新的草稿，而不是渲染这次组件时闭包里的那一份。
  const draftRef = useRef(draft)
  draftRef.current = draft
  const [sessionError, failSession] = useState('')
  // 总览的 scope 不随题包改变；本题切换时在浏览器绘制前清掉旧题的输入、附件和权限。
  useLayoutEffect(() => {
    setText(''); attach(undefined); setFocus(0); failSession('')
    setQueued(undefined); setInbox([]); setSending(false); setStopping(false)
    setPicker(false); showHistory(false); showRuntime(false); setRewind('')
    setSlashIndex(0); setSlashHidden(false)
  }, [scope])
  // 例：从有历史的 A 切到 B，B 的记录到齐前保留上一帧的只读画面，不经过空列表、欢迎页或占位模型名。
  const loading = chat.info ? chat.info.id !== chats.active : !sessionError && !chat.error && !sending && !chat.live
  const previous = useRef<{ content: React.ReactNode; model: typeof current; messages: Message[]; id: string }>(undefined)
  const held = loading ? previous.current : undefined
  const scroll = useChatScroll(held?.id ?? chats.active, held?.messages ?? chat.messages)
  const textarea = useRef<HTMLTextAreaElement>(null)
  // 等待回复时光球的状态：带着轨迹时是 trace，思考强度在最高档时是 deep，其余是 thinking。
  const thinking = trace ? 'trace' : current && current.ref.variant === current.info.variants.at(-1)?.id ? 'deep' : 'thinking'
  const rounds = useMemo(() => turns(chat.messages), [chat.messages])
  const cards = useMemo(() => withLaunchReceipts(rounds, savedCards, batches), [rounds, savedCards, batches])
  // 从服务器取卡片处理结果的副本：换了对话、多了一轮、一轮执行结束、旧记录搬迁完时各取一次。
  const turnCount = rounds.length
  useEffect(() => {
    const ctl = new AbortController()
    void loadCards(ctl.signal).catch(() => { /* 读不到就先用手里这份，下一次再取。 */ })
    return () => ctl.abort()
  }, [chats.active, turnCount, busy, migrated])
  // 每个批次的评测通知卡画在哪一轮、写什么（一个批次只有一张卡，见 noticeCards）。
  const notices = noticeCards(rounds)
  // 对话末尾的一条压缩记录（后面还没有新一轮，也许只跟着一条执行收尾记录）：单独画一条上下文起点的分隔线。
  // 判断方法是看最后一条压缩记录有没有归到某一轮上（turns 把它归给后面的第一轮）。
  const lastCompaction = [...chat.messages].reverse().find(message => message.type === 'compaction')
  const trailing = lastCompaction && !rounds.some(turn => turn.compaction === lastCompaction) ? lastCompaction : undefined
  const last = rounds.at(-1)
  // 压缩、评测通知和后台命令都可能跨过多轮，只有助手更新或清空计划才改变它的进度。
  const plan = planOf(rounds)
  const planning = !!plan && planOpen(plan)
  const branchLabel = (part: ToolPart) => [toolNames[part.name] ?? part.name, briefOf(part)].filter(Boolean).join(' · ')
  // 等待回复的提示条是否显示：助手在执行、还没有文字在输出、也没有停在权限确认卡上。它显示时，面板里正在动的那颗光球就在它这里（见下面提示条处的说明）。
  const waiting = busy && !chat.live?.text && !chat.permissions.length && !chat.forms.length &&
    (sending || !!chat.live || (!last?.outcome && !last?.answers.at(-1)?.content?.some(p => p.type === 'text' && p.text)))
  // 引导的话出现在对话里（送到了模型面前）就从待发送的列表里去掉；会话空闲了，"正在停止"的状态也就结束。
  useEffect(() => { setInbox(list => list.filter(item => !chat.messages.some(message => message.id === item.id))) }, [chat.messages])
  useEffect(() => { if (!busy) setStopping(false) }, [busy])
  const lastCard = last && cardOf(last)
  const lastHandled = lastCard && (lastCard.kind === 'patch' ? cards[lastCard.partID]?.status : cards[lastCard.partID]?.receipt)
  // 打开面板时还没有会话，或者记着的那个会话已经不存在：新建一个（ensure 在 missing 时一定新建）。
  useEffect(() => {
    if (!chats.active || chat.missing) void rulesFor().then(rules => {
      if (chats.here()) return chats.ensure(rules, chat.missing)
    }).catch(e => { if (chats.here()) { failSession(errorText(e)); notify(errorText(e)) } })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chats.active, chat.missing, chats.here])
  // 读模型列表；失败时菜单只显示占位，不影响对话。保存了模型的上下文窗口之后要再读一次（saveWindow），所以单独成一个函数。
  const loadModels = useCallback(() => call<{ data: ModelInfo[] }>('GET', 'model').then(r => setModels(r.data)), [])
  useEffect(() => { void loadModels().catch(() => {}) }, [loadModels])
  // 读服务里的命令清单；读不到时斜杠候选里只有会话操作，不影响对话。
  useEffect(() => { void serverCommands().then(setCommands).catch(() => {}) }, [])
  // 读自动压缩的设置；读不到时浮窗里只有手动压缩，不影响对话。
  useEffect(() => { void request<CompactionSettings>('assistant/compaction').then(setCompaction).catch(() => {}) }, [])
  // 把权限模式套用到当前会话：换会话或换模式都重新套用一次。
  useEffect(() => {
    let cancelled = false
    if (chats.active) void rulesFor().then(permissions => {
      if (!cancelled) return call('PATCH', `session/${chats.active}`, { permissions })
    }).catch(() => {})
    return () => { cancelled = true }
  }, [chats.active, access])
  // 切换权限模式：完全访问和逐项确认来回切，选择写回服务器；写不进去时只在本次打开的页面里生效。
  function toggleAccess() {
    const next: Access = access === 'full' ? 'ask' : 'full'
    setAccess(next)
    void request('assistant/access', { scope: accessScope, access: next }).catch(e => notify(errorText(e)))
  }
  // 停止：让服务中断当前这次执行。已经上屏的用户消息留在会话里，后面跟一条"已停止"。
  function stop() {
    if (!chats.active) return
    setStopping(true)
    void call<{ interrupted: boolean }>('POST', `session/${chats.active}/interrupt`)
      .then(reply => {
        // 服务回 interrupted=false：这个会话其实没在执行，界面上的"执行中"是漏掉事件留下的旧状态，重读一次对话就恢复。
        if (!reply.interrupted) void chat.reload()
        // 回 true 时服务还会发出"执行被打断"的事件，对话随之重读；这里隔一会儿再补一次重读，事件漏了界面也不会一直停在"正在停止"。
        else window.setTimeout(() => void chat.reload(), 800)
      }, e => { notify(errorText(e)); setStopping(false) })
  }
  /** 撤销一句还没送到模型面前的引导（DELETE session/<编号>/inbox/<消息编号>）。 */
  async function unsteer(item: { session: string; id: string }) {
    setInbox(list => list.filter(other => other.id !== item.id))
    try { await call('DELETE', `session/${item.session}/inbox/${item.id}`) } catch (e) { notify(errorText(e)) }
  }
  // 切换会话（id 为空表示新建一个）。换到别的会话时顺带清空输入框和附加的轨迹。
  function switchChat(id?: string) {
    if (id !== chats.active) { setText(''); attach(undefined); setFocus(0) }
    if (id) chats.activate(id)
    else {
      // 当前这段还是没说上话的空会话时先删掉它，不给会话历史和运行时面板留下一个空的。
      void dropEmpty(chats.active)
      void rulesFor().then(rules => chats.create(rules)).catch(e => notify(errorText(e)))
    }
    showHistory(false)
  }
  /** 从运行时面板跳到一段对话：属于当前题目、当前模式的就地切换；属于别的题目或另一种模式的，先把它记成那边的当前会话，再切过去。 */
  function jumpTo(entry: RuntimeEntry) {
    if (entry.scope === scope) chats.activate(entry.id)
    else {
      rememberChat(entry.scope, entry.id)
      if (entry.mode === 'task' && entry.scope !== keyOf(item)) showEditor(entry.scope)
      setMode(entry.mode)
    }
  }
  // 把助手停在的那段对话告诉工作区：评测中心顶栏的光球靠它回到这里（stores/workspace.ts 的 assistantAt、returnToAssistant）。
  useEffect(() => { useWorkspace.setState({ assistantAt: { scope, session: chats.active } }) }, [scope, chats.active])
  // 回到助手的请求（评测中心的光球）：这段对话属于当前题目和当前模式时就切到它并打开面板；属于别的题目或另一种模式时先切过去，
  // 那一侧的助手挂载后看到同一个请求再接着做完。
  const returning = useWorkspace(s => s.returning)
  useEffect(() => {
    if (!returning) return
    if (returning.scope !== scope) {
      if (returning.session) rememberChat(returning.scope, returning.session)
      if (modeOf(returning.scope) === 'task' && returning.scope !== keyOf(item)) showEditor(returning.scope)
      setMode(modeOf(returning.scope))
      return
    }
    if (returning.session) chats.activate(returning.session)
    useWorkspace.setState({ returning: undefined, openAssistant: true })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [returning, scope])
  // 目录窄栏的加号发来的"接入新评测"请求（stores/workspace 的 startConnect）：外壳已经把助手切到总览，这里把那句提问发出去。
  // 发在一段新的对话里：当前这段还没说上话（例：面板刚挂载时自动建的那个空会话）就直接在它里面发，已经有内容就换一段新的，接入的来龙去脉不和别的对话混在一起。
  // 换新对话走的是"把当前会话清空，由上面保证有会话的那段代码新建"：不能在这里直接发，发消息用的是这一帧里的当前会话，新建的那个要到下一帧才轮得到。
  // 等当前会话读完（chat.info）再判断它是不是空的；读失败时放弃这次请求，面板上显示的是读取失败的原因。
  // 请求在发出之前清掉，只处理一次：面板刚挂载、空会话还没建好的那一串渲染里这个函数会反复运行，不清的话提问会发两遍。
  const connecting = useWorkspace(s => s.connecting)
  useEffect(() => {
    if (!connecting || !overview || !chats.active) return
    if (chat.error) { useWorkspace.setState({ connecting: undefined }); return }
    if (!chat.info) return
    // 当前这段正在执行时也要换一段新的：接入的提问不能作为"引导"插进另一件事里。
    if (rounds.length) { chats.activate(''); return }
    if (busy || sending) return
    const wanted = useWorkspace.getState().connecting
    useWorkspace.setState({ connecting: undefined })
    if (wanted) void send(CONNECT_PROMPT, undefined, true)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [connecting, overview, chats.active, chat.info, chat.error, busy, sending, rounds.length])
  /**
   * 发出一条消息。
   * - input 是用户文字：用户自己输入的，或者快捷按钮替他写好的提问；
   * - branch 存在表示"刚刚按助手的建议创建了一个分支"：以它的参数和编号为准，并且不带锁定项；
   * - keep 为 true 时不清空输入框（点快捷按钮时用户可能正在写别的问题）；
   * - 助手正在执行时发出去的话是"引导"：服务在下一步的边界把它插进对话，模型带着它继续做，这一轮不会被打断。
   * 消息的 metadata.studio 是助手的上下文：本题模式是当前题包的草稿（benchmark、task_id、params、parent_branch_id、locked、selection、trace_id）和草稿版本 revision；
   * 总览模式只有模式的标记、评测中心当前的请求和草稿版本。
   * 服务里的项目级插件读它：给模型注入"当前环境"（本题是这道题，总览是全部评测、执行框架和还没接入的目录），卡片上也记下这个 revision，用来判断卡片是否已经过期。
   */
  async function send(input: string, branch?: Branch, keep = false) {
    const content = input.trim()
    if (!content) return
    // 斜杠命令：会话操作由面板自己执行，服务里的命令请服务展开；都不是时照普通消息发出去。助手正在执行时不执行命令，发出去的话一律是引导。
    const slash = busy ? undefined : parseSlash(content)
    if (slash) {
      const local = SESSION_COMMANDS.find(item => item.name === slash.name)
      if (local) { if (!keep) setText(''); if (local.name === 'new') switchChat(); else void compact(); return }
      if (commands.some(item => item.name === slash.name)) { await run(slash, content); return }
    }
    const current = draftRef.current
    const selection = useWorkspace.getState().configured ?? null
    setSending(true)
    try {
      // 还没有当前会话时（例如面板刚打开就发消息），或者记着的那个已经不存在，先确保有一个，并把消息发进去的那个会话当作当前会话。
      const id = await chats.ensure(await rulesFor(), chat.missing)
      await pendingModel(id)
      if (!chats.here()) return
      if (id !== chats.active) chats.activate(id)
      scroll.latest()
      setQueued(content)
      if (!keep) setText('')
      // 助手正在执行时这句话是"引导"（delivery 为 steer）；空闲时它就是普通的一条消息。
      const reply = await call<{ data: { id?: string } }>('POST', `session/${id}/prompt`, { text: content, ...(busy ? { delivery: 'steer' } : {}), metadata: { studio: !tasked
        // 总览模式：不针对某道题，只带模式的标记、评测中心当前的请求和草稿版本。
        ? { mode, selection, revision: current.revision }
        : { benchmark: item.benchmark, task_id: item.task_id, params: branch?.params || current.params,
            parent_branch_id: branch?.branch_id || current.parent, selection,
            locked: branch ? [] : current.locked, trace_id: trace?.id ?? null, revision: branch ? current.revision + 1 : current.revision } } })
      // 新会话的标题换成第一条消息的开头，会话历史里才认得出来。
      if (!chat.info?.title || chat.info.title === UNTITLED) void chats.rename(id, content.slice(0, 40), true).catch(() => {})
      // 引导的话要等到下一步的边界才出现在对话里：先记着，画成一条待发送的消息，可以撤销。
      const steered = reply.data?.id
      if (chats.here() && busy && steered) setInbox(list => [...list, { session: id, id: steered, text: content }])
    } catch (e) {
      if (!chats.here()) return
      // 会话在别处被删掉了（例如另一个标签页里删除了它，或者服务重启后换了会话库）：服务回 404。
      // 清掉记着的编号，面板随之新建一个会话；这条消息没有发出去，请用户重发。
      if ((e as { status?: number }).status === 404) { chats.activate(''); notify('这个会话已经不存在，已新建一个，请重新发送。') }
      else notify(errorText(e))
    }
    finally { if (chats.here()) { setQueued(undefined); setSending(false); void chat.reload() } }
  }
  /** 压缩上下文：请服务把这段对话前面的内容压成摘要（POST session/<编号>/compact），之后模型调用带上的用量随之回落。 */
  async function compact() {
    if (!chats.active) return
    try { await call('POST', `session/${chats.active}/compact`, {}); notify('已请求压缩上下文：完成后对话里会标出新的起点'); await chat.reload() }
    catch (e) { notify(errorText(e)) }
  }
  /**
   * 执行服务里的一个斜杠命令：模板和参数由服务展开成一条消息交给模型（POST session/<编号>/command），这里不拼提示词。
   * 命令的请求带不了题包草稿：服务里的插件沿用这个会话上一次普通消息带上的草稿，助手照常知道当前环境；
   * 新对话里第一条就是命令时它拿不到当前环境，发过一句普通消息之后就正常。
   */
  async function run(slash: Parsed, content: string) {
    setSending(true)
    try {
      const id = await chats.ensure(await rulesFor(), chat.missing)
      await pendingModel(id)
      if (!chats.here()) return
      if (id !== chats.active) chats.activate(id)
      scroll.latest()
      setQueued(content)
      setText('')
      await call('POST', `session/${id}/command`, { name: slash.name, text: slash.args })
      // 新会话的标题换成这条命令的开头，会话历史里才认得出来。
      if (!chat.info?.title || chat.info.title === UNTITLED) void chats.rename(id, content.slice(0, 40), true).catch(() => {})
    } catch (e) { notify(errorText(e)) }
    finally { if (chats.here()) { setQueued(undefined); setSending(false); void chat.reload() } }
  }
  /**
   * 回复一条权限请求；服务收到后这一轮继续（或按拒绝收尾）。
   * 拒绝的是子代理的请求时，服务只会中断那个子代理，不会告诉当前会话：它的上下文里还留着"子代理在后台运行"，之后会一直等一个不会有结果的子代理。
   * 所以往当前会话里补一条系统说明（conversation.ts 的 Message 里 type 为 synthetic 的那种）：服务收到后接着让模型处理，它会据此收尾。
   */
  async function reply(request: PermissionRequest, decision: 'once' | 'always' | 'reject') {
    await call('POST', `session/${request.sessionID}/permission/${request.id}/reply`, { decision }).catch(e => notify(errorText(e)))
    // 先拒绝，再补说明：顺序反过来的话，当前会话恢复时那个子代理还挂着，像是还在运行。
    if (decision === 'reject' && request.sessionID !== chats.active) {
      const operation = `${actionNames[request.action] ?? request.action}：${targetOf(request).split('\n').join('、')}`
      await call('POST', `session/${chats.active}/synthetic`, { text: `子代理（会话 ${request.sessionID}）在${operation}之前请求确认，用户拒绝了。它已经停止，不会再返回结果。` })
        .then(() => chat.reload()).catch(e => notify(errorText(e)))
    }
  }
  // 换模型或思考强度：写回当前会话，之后的请求都用它。
  const saving = useRef<Promise<void>>(undefined)
  function choose(model: ModelRef) {
    const saved = chat.choose(model)
    if (!saved || saving.current === saved) return
    saving.current = saved
    void saved.catch(e => { if (chats.here()) notify(errorText(e)) }).finally(() => { void chat.reload() })
  }
  // 回到某一轮重新开始：这一轮之后的消息清掉，服务同时把项目文件恢复到那时的工作副本（两步：先暂存，再提交）。
  async function rewindTo(turn: Turn) {
    setRewind('')
    if (!chats.active) return
    try {
      await call('POST', `session/${chats.active}/revert/stage`, { messageID: turn.id })
      await call('POST', `session/${chats.active}/revert/commit`)
      await chat.reload()
    } catch (e) { notify(errorText(e)) }
  }
  /**
   * 用户对一张参数提议卡片做出处理，action 是结果：
   * - accepted：把提议的 patch 应用到草稿，来源记为 ai。revision 对不上（草稿已经被改过）时草稿会拒绝，只在提示条里说明；
   * - undone：撤销这次应用。只有接受提议是草稿的最后一次改动时才撤销得了（草稿版本正好比提议大一）；
   * - rejected / reopen：只改卡片的状态，不动草稿。
   */
  function resolve(card: Card, action: NonNullable<CardState['status']> | 'reopen') {
    if (card.kind !== 'patch') return
    const status = action === 'reopen' ? undefined : action
    if (status === 'accepted') {
      try { draft.applyPatch(card.patch, 'ai', card.revision) } catch (e) { notify(errorText(e)); return }
      applied()
    } else if (status === 'undone' && draft.revision === card.revision + 1) draft.undo()
    // 重新打开是把处理结果清掉，所以这里写 null。
    markCard(card.partID, chats.active, { status: status ?? null }, notify)
  }
  // 题包里有名字或标签含 threshold、tolerance、阈值、容差的参数时（例如 sam-cell-seg 的 mask_iou_threshold），第一个快捷按钮是"收紧阈值"，否则是"推荐一项调整"。
  const threshold = spec.parameters.some(d => /threshold|tolerance|阈值|容差/.test(d.name + d.label))
  // 欢迎区的快捷按钮：每个按钮替用户写好一句提问（prompt），点下去原样发出去，由模型查询、留卡片。
  // 总览模式的三个按钮问的是跨评测的事（接入新评测也在这个模式里做）；本题模式附带轨迹时换成两条针对这次试次的提问（没有 prompt，只是填进输入框，等用户补充）。
  const suggestions: Prompt[] = overview ? [
    { label: '有哪些评测和框架', prompt: '列出项目里已接入的评测和执行框架：每个评测有多少道题、能不能提交评测、用到了哪些执行框架和模型。' },
    { label: '最近的评测成绩', prompt: '查询工作区最近一次评测批次的成绩，按题目说明通过和失败的情况。' },
    { label: '接入新评测', prompt: CONNECT_PROMPT },
  ] : trace ? [{ label: '分析这次试验的工具调用' }, { label: '根据轨迹推荐一项调整' }] : [
    threshold
      ? { label: '收紧阈值', prompt: '把当前任务里与阈值或容差相关的参数收紧一档，直接给出建议卡片，并说明对评分的影响。' }
      : { label: '推荐一项调整', prompt: '根据当前任务的题面和参数，推荐一项有依据的参数调整：只改一项，直接给出建议卡片，并用一两句话说明理由。' },
    { label: '评测当前分支', prompt: '准备评测当前的草稿，给出待确认的评测卡片；需要新建分支时按工具返回的步骤走。' },
    { label: '接入新评测', prompt: CONNECT_PROMPT },
  ]
  // 点快捷按钮：有 prompt 的直接发出去；否则把文字填进输入框并聚焦，等用户补充或直接发送。
  function prompt({ label, prompt }: Prompt) {
    if (prompt) send(prompt, undefined, true)
    else { setText(label); textarea.current?.focus() }
  }
  /**
   * 保存自动压缩的设置：Studio 写回 env_studio/opencode.json 的 compaction，并让助手服务按新配置重启。
   * 有对话在执行或等待确认时 Studio 会拒绝（409），浮窗保留修改并显示原因。
   */
  function saveCompaction(changes: CompactionSettings) {
    return request<CompactionSettings>('assistant/compaction', changes)
      .then(saved => { setCompaction(saved); notify('自动压缩的设置已保存，已对助手生效') })
  }
  /**
   * 保存当前模型的上下文窗口：Studio 写回 env_studio/opencode.json 里这个模型的声明（limit.context），并让助手服务按新配置重启。
   * 窗口在模型列表里，所以保存之后再读一次列表。服务忙时 Studio 会拒绝（409），原因显示在浮窗里。
   */
  function saveWindow(context: number) {
    if (!current) return Promise.resolve()
    return request<{ model: string; context: number }>('assistant/context', { model: `${current.info.providerID}/${current.info.id}`, context })
      .then(() => loadModels().then(() => notify('上下文窗口已保存，已对助手生效')))
  }
  // 把选中的斜杠命令补全进输入框：后面可以接着写参数，按 Enter 时由 send 分派。
  function complete(item: Candidate) {
    setText(`/${item.name} `)
    textarea.current?.focus()
  }
  const content = <>{/* 消息列表，按轮渲染。
        还没有任何消息时是欢迎区：光球、一句引导和快捷按钮；目录窄栏的加号正要发来接入的提问时不画，免得先闪一下欢迎区。
        光球的状态跟着高亮的按钮走：没有高亮（focus 为 0）是 idle，三个按钮从上到下依次对应 adjust、explain、change。 */}
      {!rounds.length && !queued && !connecting && (!chats.active || chat.info || chat.error || sessionError) && <div className="welcome">
        <div className="signature">
          <EnergyOrb state={(['idle', 'adjust', 'explain', 'change'] as const)[focus]} />
        </div>
        <h3>{overview ? '想了解整个项目？' : trace ? '从这次试验开始' : '有什么可以帮你？'}</h3>
        <p>{overview ? '跨评测、跨执行框架的问题都可以问，也可以准备评测、接入新评测或从零搭一套题。' : '可以自由提问，也可以一起编辑和评测。'}</p>
        <div className="commands" onMouseLeave={() => setFocus(0)} onBlur={() => setFocus(0)}>
          {suggestions.map((suggestion, i) => {
            const { label } = suggestion
            const Icon = (overview ? [FolderSearch, Activity, GitBranch] : [SlidersHorizontal, Activity, GitBranch])[i]
            return <button className="quick" key={label} onClick={() => prompt(suggestion)} onMouseEnter={() => setFocus(i+1)} onFocus={() => setFocus(i+1)} onBlur={() => setFocus(0)}>
              {focus === i+1 && <motion.span className="command-light" layoutId="command-light" transition={{ type: 'spring', stiffness: 560, damping: 41 }} />}
              <Icon />{label}<ArrowUpRight />
            </button>
          })}
        </div>
        <button className="guide-welcome" onClick={() => showGuide(true)}>看看我能做什么 <ArrowUpRight /></button>
      </div>}
      {rounds.map((turn, i) => {
        const card = cardOf(turn), state = card ? cards[card.partID] : undefined
        // 这一轮的提问是 Studio 发的评测通知时，用户气泡换成通知卡（NoticeCard），也不给"回到这里重新开始"。
        // 一个批次只有一张卡，画在它第一条通知的那一轮、内容是最新的一条；这个批次后面几条通知的那一轮不再画卡。
        const notice = turn.question && noticeOf(turn.question)
        const tracked = notice ? notices.get(notice.batch) : undefined
        const shown = tracked?.turn === turn ? tracked.notice : undefined
        // 增量已按消息编号合入本轮。正文与历史使用同一分段方式，流式输出不替换前面步骤的内容。
        const live = chat.live && turn === last && turn.answers.some(a => a.id === chat.live?.messageID) ? chat.live : undefined
        const blocks = blocksOf(turn, live)
        const text = textOf(turn)
        const failure = failureOf(turn)
        // 操作卡片处理完之后不再显示卡片，只剩模型的回复、回执和运行链接（下面的 settled）。
        const settled = card && card.kind !== 'patch' && state?.receipt
        // 这一轮前面没有用户气泡、通知卡或压缩分隔线（例：同一批次后续通知折叠到第一张通知卡里，只剩助手续接回复），
        // 就接着上一轮的"adam助手"往下排，不再重复画一个头像和标题。
        const continues = i > 0 && !turn.compaction && !shown && (!turn.question || !!notice) && rounds[i - 1].answers.length > 0
        // 助手消息开头的小光球只有正在进行的那一轮是动的（最后一条，且没有还在排队的提问）；出错是 error，有未处理的卡片是 waiting，其余是 done。
        // 提示条（底部的"adam助手正在分析"）显示时，最后一条回复开头不放光球：同一时刻只留一颗，留在底部看得见的那个位置。
        const pending = !!card && !settled && !state?.status && (card.kind === 'connect' || card.kind === 'stop' || card.revision === draft.revision)
        const orb = failure ? 'error' : pending ? 'waiting' : 'done'
        const yields = turn === last && waiting
        // 这一轮在最近一次压缩之前时标成 out（样式变淡）：还照常显示，但不再发给模型。
        return <div className="turn" key={turn.id} data-context={turn.inContext ? undefined : 'out'} data-continues={continues || undefined}>
          {/* 上下文的起点：这一轮前面紧挨着一条压缩记录时，在这里画出分隔线（ContextBoundary.tsx）。 */}
          {turn.compaction && <ContextBoundary record={turn.compaction} before={i} />}
          {/* 这一轮的提问是 Studio 发的评测通知时，用户气泡换成通知卡（NoticeCard），也不给"回到这里重新开始"。 */}
          {shown ? <NoticeCard notice={shown} onBatch={rememberBatch} /> : notice ? null : turn.question && <motion.div className="user-wrap" initial={previous.current?.id === chats.active ? { opacity: 0, y: 9 } : false} animate={{ opacity: 1, y: 0 }} transition={glide}>
            <div className="message user">{(turn.question.metadata?.studio as { trace_id?: string } | undefined)?.trace_id && <small className="trace-note">附轨迹</small>}<p>{turn.question.text}</p></div>
            {/* 回到这一轮重新开始：悬停时出现；点了先确认，因为之后的对话会清空、文件改动会撤销。 */}
            {turn.id !== last?.id && <button className="icon rewind" title="回到这里重新开始" disabled={busy} onClick={() => setRewind(turn.id)}><Undo2 /></button>}
            {rewind === turn.id && <span className="rewind-confirm">之后的对话会清空，期间的项目文件改动会撤销。
              <button className="btn" onClick={() => rewindTo(turn)}>确认回退</button><button className="btn" onClick={() => setRewind('')}>取消</button></span>}
          </motion.div>}
          {turn.answers.length > 0 && <div className="message reply">
            {!continues && <strong><span>
              {!yields && <EnergyOrb live={turn === last && busy && !queued} state={orb} />}
            </span>adam助手</strong>}
            <TurnActivity blocks={blocks} childStates={chat.children} active={turn === last && chat.busy && !turn.outcome}
              stopped={turn.outcome === 'interrupted'} failed={!!failure} showGuide={() => showGuide(true)}
              pending={pending} actionID={card?.partID} runs={runsOf(turn)}>
              {card?.kind === 'patch' && <Suggestion spec={spec} revision={draft.revision} reply={text}
                proposal={{ patch: card.patch, before: card.before, revision: card.revision, status: state?.status }} resolve={action => resolve(card, action)} />}
              {card && card.kind !== 'patch' && (settled ? <small>{settled}</small>
                : <Decision part={card.partID} session={chats.active} notify={notify} action={card.action} revision={card.revision} draft={draft} item={item} text={text}
                  finish={(receipt, batch) => markCard(card.partID, chats.active, { receipt, batch }, notify)} follow={branch => {
                    // 用户在卡片上确认"创建独立分支"之后会走到这里（Decision.tsx 已经 POST branches 并拿到新分支）：
                    // 草稿在这期间被改过（版本对不上）就不往下走；否则以新分支为基线，卡片还带着后续动作时再发一轮请求。
                    if (!chats.here() || draftRef.current.revision !== card.revision) return
                    draft.fromBranch(branch)
                    if (card.action.follow) send(card.action.follow.kind === 'suite'
                      ? '分支已创建。把当前分支加入题集，给出待确认的卡片。'
                      : '分支已创建。按之前的要求准备评测这个新分支，给出待确认的评测卡片。', branch, true)
                  }} />)}
            </TurnActivity>
            {(!card || settled) && segmentsOf(turn).map((segment, j, all) => <Fragment key={j}>
              {segment.text && (j === all.length - 1 && live?.text
                ? <LiveView text={segment.text} /> : <FormattedText text={segment.text} />)}
              {segment.note && <SystemNote text={segment.note} />}
            </Fragment>)}
            {/* 这张卡片启动的批次在操作回执下方保留直达链接。 */}
            {state?.batch && <RunLink id={state.batch.id} benchmark={state.batch.benchmark} />}
            {/* 这一份计划已经做完（或对话聊开去了）：计划卡收在这一轮，一行"计划 N 步"，点开才展开。 */}
            {plan?.turn === turn && !planning && <PlanCard todos={plan.todos} tools={plan.tools} waiting={false} label={branchLabel} />}
            {/* 这一轮失败了：原因，和最后一轮才有的"重试"按钮——把这条提问原样再发一次（用户可以先换个模型）。之前的轮次不动，也不撤销这一轮里已经做过的改动。 */}
            {failure && <div className="failure" role="alert">
              <p className="error">{failure}</p>
              {turn === last && !busy && turn.question?.text && <button className="btn" title="把这条提问原样再发一次" onClick={() => void send(turn.question?.text ?? '', undefined, true)}><RotateCcw />重试</button>}
            </div>}
            {turn.outcome === 'interrupted' && <small>已停止</small>}
          </div>}
        </div>
      })}
      {trailing && <ContextBoundary record={trailing} before={rounds.length} />}
      {/* 引导：已经交给服务、等下一步的边界才送进去的话。画成一条淡一些的用户消息，可以撤销。 */}
      {inbox.filter(item => item.session === chats.active).map(item => <div className="steer" key={item.id}>
        <p>{item.text}</p><small>下一步就带上这句话</small>
        <button className="icon" title="撤销这句话" aria-label="撤销这句话" onClick={() => { void unsteer(item) }}><X /></button>
      </div>)}
      {queued && <div className="user-wrap"><div className="message user">{trace && <small className="trace-note">附轨迹</small>}<p>{queued}</p></div></div>}{/* 权限确认卡：模型在等用户点头，这一轮停在它的工具调用上。 */}
      {chat.permissions.map(request => <PermissionCard key={request.id} request={request} sub={request.sessionID !== chats.active} reply={decision => reply(request, decision)} />)}
      {/* 提问卡：助手（或它的子代理）用"提问"工具在等用户拿主意。 */}
      {chat.forms.map(form => <QuestionCard key={form.id} form={form} reply={chat.answerForm} skip={chat.skipForm} />)}
      {/* 等待回复时的提示条：光球加一句状态文字（已经有文字在流式输出、或停在权限确认卡上时不显示）。
          服务排着重试时这句话换成"几秒后第几次重试"：否则这段时间看起来只是卡住了。
          长回复时回复开头早被滚出视野，所以正在动的那颗光球放在这里：提示条显示期间，回复开头的那颗不画（Assistant.tsx 里的 yields），同一时刻面板里只有一颗。 */}
      {waiting && <div className="thinking" role="status">
        <span className="signal"><EnergyOrb state={thinking} /></span>
        <span>{chat.retry ? <>模型接口这次没成功，<RetryWait retry={chat.retry} /></> : chat.live?.reasoning ? 'adam助手正在思考' : 'adam助手正在分析'}</span></div>}
      {chat.error && <p className="error">{chat.error}</p>}{/* 最后一条消息是已经处理过的卡片时，给出两个后续的快捷按钮：同样是替用户写好的提问。它们问的是当前草稿，所以只在本题模式显示。 */}
      {!busy && tasked && lastHandled && <motion.div className="follow-up" initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: .19 }}>
        <button onClick={() => send('换一个与当前草稿不同的预设，直接给出建议卡片。', undefined, true)}>换一个预设</button>
        <button onClick={() => send('解释当前草稿相对基线改了什么，以及每项改动的影响。', undefined, true)}>解释当前改动</button>
      </motion.div>}
  </>
  useLayoutEffect(() => {
    if (!loading && (chat.info || chat.error || sessionError)) previous.current = { content, model: current, messages: chat.messages, id: chats.active }
  })
  const display = held?.model ?? current
  return <aside className="assistant">{/* 左边缘的拖拽把手：改变面板宽度。 */}
    <AssistantGrip />{/* 面板头：标题、模式切换、权限、会话历史、新对话和收起。 */}
    <div className="panel-head"><h2><button className="guide-trigger" title="查看助手能力" aria-label="查看助手能力" onClick={() => showGuide(true)}><img src="/adam-assistant.svg" width="23" height="23" alt="" /><span>adam助手</span></button></h2>
      {/* 助手模式：本题（带上当前题目的信息）和总览（不针对某道题，带全部评测和执行框架的概览，接入和搭建评测也在这里做）；选中的那个高亮，选择记在浏览器里。 */}
      <div className="mode" role="group" aria-label="助手模式">
        <button aria-pressed={tasked} title="本题：带上当前题目的信息" onClick={() => setMode('task')}>本题</button>
        <button aria-pressed={overview} title="总览：跨全部评测和执行框架，不针对某道题" onClick={() => setMode(OVERVIEW)}>总览</button>
      </div>
      {/* 权限模式：逐项确认时是带感叹号的盾牌，完全访问时是带对勾的盾牌并高亮；点一下切换。 */}
      <button className="icon access" aria-pressed={access === 'full'} title={access === 'full' ? '完全访问：改文件、执行命令不再逐项确认（点一下改回逐项确认）' : '逐项确认：改文件、执行命令前都会先问你（点一下改为完全访问）'}
        onClick={toggleAccess}>{access === 'full' ? <ShieldCheck /> : <ShieldAlert />}</button>
      <button className="icon" title="会话历史" onClick={() => { showHistory(true); void chats.reload().catch(() => {}) }}><History /></button>
      <button className="icon" title="新对话" disabled={busy} onClick={() => switchChat()}><MessageSquarePlus /></button>
      <button className="icon" title="收起助手" onClick={close}><PanelRightClose /></button>
    </div>
    {/* 进行中的计划钉在对话区上方（不随消息滚动）：对话再长进度也看得见。 */}
    {planning && plan && <div className="plan-dock"><PlanCard key={chats.active} pinned todos={plan.todos} tools={plan.tools} waiting={!!chat.permissions.length} label={branchLabel} /></div>}
    <div ref={scroll.list} className="conversation scroll" inert={!!held} aria-busy={!!held}>
    <div ref={scroll.content} className="conversation-content" aria-live="polite">{held?.content ?? content}
    </div>
    {scroll.away && <div className="jump-anchor">
      <button className="jump-latest" type="button" onClick={scroll.latest} aria-label="回到最新消息" title="回到最新消息"><ArrowDown /></button>
    </div>}
    </div>
    <div className="chat-foot">{/* 输入区上方：锁定了几项参数、已附加的轨迹（试次名和工具调用次数，可移除），这两样只在本题模式显示。
        点过"总是允许"后服务替项目记住的放行规则不在这里列出：常驻一行标签太吵，要撤销时走接口 DELETE /api/permission/saved/<id>。 */}
      {tasked && !!draft.locked.length && <div className="context"><Shield />已锁定 {draft.locked.length} 项参数</div>}
      {tasked && trace && <div className="attached"><button disabled={busy} onClick={()=>setPicker(true)}><Activity />{trace.trial} · {trace.call_count} 次调用</button><button className="icon" title="移除轨迹" disabled={busy} onClick={() => attach(undefined)}><X /></button></div>}      <div className="composer">{/* 输入框：Enter 发送，Shift+Enter 换行；输入法正在组词时按 Enter 不发送。
          开头敲 "/" 时上方列出斜杠命令：↑↓ 移动高亮，Tab 或点选把命令名补全进输入框；Enter 在敲出的正好是完整命令名时直接执行，否则也是补全；Esc 先收起列表。
          候选列表按侧栏定位、贴在输入框上方，见 SlashCommands.tsx 的 SlashMenu。 */}
        {options.length > 0 && <SlashMenu items={options} index={slashIndex} choose={complete} anchor={textarea} />}
        <textarea ref={textarea} aria-label="输入调整需求" value={text} onChange={e => { setText(e.target.value); setSlashIndex(0); setSlashHidden(false) }} placeholder={overview ? '问评测、执行框架或最近的评测成绩，也可以接入新评测…' : '提问、调整参数或准备评测…'} onKeyDown={e => {
          const enter = e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing
          if (options.length && (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Tab' || (enter && !exact) || e.key === 'Escape')) {
            e.preventDefault()
            if (e.key === 'Escape') setSlashHidden(true)
            else if (e.key === 'Tab' || enter) complete(options[slashIndex])
            else setSlashIndex((slashIndex + (e.key === 'ArrowDown' ? 1 : options.length - 1)) % options.length)
            return
          }
          if (enter) { e.preventDefault(); if (!held) send(text) }
        }} />
        {/* 助手正在执行、输入框里又有字：说明这时发出去的是引导（回车，或点右边的按钮），不会打断这一轮。 */}
        {busy && !!text.trim() && <div className="steer-note">正在回复：现在发出去的话，下一步就带上它
          <button className="btn" onClick={() => { void send(text) }}>发送</button></div>}
        {/* 下面一行：模型与思考强度菜单、上下文用量、运行时、附加轨迹的按钮（只在本题模式显示），以及发送按钮（等待回复时变成停止按钮）。 */}
        <div className="row" inert={!!held}>
          <ModelMenu disabled={busy} models={models} current={display} choose={choose} />
          <ContextUsage tokens={usageOf(held?.messages ?? chat.messages)} limit={display?.info.limit?.context} model={current && `${current.info.providerID}/${current.info.id}`}
            total={chat.info?.tokens} cost={chat.info?.cost} disabled={busy} canCompact={rounds.some(turn => turn.answers.length > 0)}
            onCompact={() => { void compact() }}
            settings={compaction} onSave={saveCompaction} onWindow={saveWindow} />
          {/* 运行时：运行中和有新回复的对话数显示为角标；点一下打开面板，里面还能看到后台任务。 */}
          <button className="icon tasks" title="运行时" aria-label="运行时" onClick={() => showRuntime(true)}><Inbox />{!!activity.length && <small className="count">{activity.length}</small>}</button>
          <div className="spacer" />
          {tasked && <button className="icon attach" title="选择轨迹摘要" disabled={busy} onClick={() => setPicker(true)}><Paperclip /></button>}
          {busy ? <button className="send" title={stopping ? '正在停止…' : '停止本次回复'} aria-label="停止本次回复" disabled={stopping} onClick={stop}><Square /></button> : <button className="send" title="发送" disabled={!text.trim()} onClick={() => send(text)}><ArrowUp /></button>}
        </div>
      </div>
    </div>
    {/* 后台任务面板：项目里所有对话正在运行的后台任务，可以停止；来自当前题包的对话可以跳过去。 */}
    {/* 运行时面板：跳转见 jumpTo；"忽略"只是把这段对话记成已看过，它仍留在所属助手的会话历史里。 */}
    {guide && <GuideDialog close={() => showGuide(false)} choose={example => {
      showGuide(false)
      setText(value => [value, example].filter(Boolean).join('\n'))
      requestAnimationFrame(() => textarea.current?.focus())
    }} />}
    {runtime && <RuntimeSheet entries={activity} scope={scope} current={chats.active}
      jobs={background.jobs} sessions={background.sessions} task={keyOf(item)} stop={background.stop} activate={chats.activate}
      jump={jumpTo} ignore={entry => { markSeen(entry.id, entry.settled); setSeenTick(tick => tick + 1) }}
      close={() => showRuntime(false)} notify={notify} />}
    {history && <ChatHistory mode={mode} chats={chats} open={switchChat} busy={busy} close={() => showHistory(false)}
      changed={() => { void background.reload() }} cleared={() => {
        setText(''); attach(undefined); setFocus(0); setRewind(''); setInbox([])
      }} />}
    {picker && <TracePicker item={item} current={trace} select={attach} close={()=>setPicker(false)} />}
  </aside>
}
