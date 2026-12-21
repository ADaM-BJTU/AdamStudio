/**
 * 输入框下方的"上下文用量"按钮和它点开的浮窗。
 * 按钮显示这段对话目前占了模型上下文窗口的百分之几（一条细进度条加数字）；点开的浮窗看占用并管理上下文界限：
 * - 分格用量条：已经占了多少，竖线是自动压缩的阈值；
 * - 一行明细：输入、缓存、输出、推理各多少 tokens；
 * - 展开压缩设置后可以改当前模型的窗口大小（见 CompactionForm）；
 * - 自动压缩的设置：开关、压缩阈值、压缩时保留多少最近的对话（见 CompactionSettings）；
 * - "立即压缩"：随时手动压缩。
 * 当前占用取自最近一次模型调用，也就是对话里最后一条带 tokens 的助手消息：服务记下了那次调用实际带上的输入、缓存读写、输出和推理，
 *   五项之和就是它占用的窗口，和服务判断要不要自动压缩时用的是同一个算法；明细里把缓存读取和缓存写入合成"缓存"一项。
 * 窗口大小取自模型列表里当前模型声明的 limit.context（写在 env_studio/opencode.json 里），浮窗里改的就是它。
 * 快到压缩阈值时换成提醒色。
 * 例：最近一次调用输入 3,092、缓存读取 17,664、输出 270、推理 25，窗口 328,000 时，按钮显示 6%，浮窗里是 2.1 万 / 32.8 万 tokens。
 */
import { useEffect, useId, useRef, useState, type RefObject } from 'react'
import { AnimatePresence, motion } from 'motion/react'
import { ArrowDownLeft, ArrowUpRight, Brain, ChevronDown, Database, Layers3, Minimize2, SlidersHorizontal, X } from 'lucide-react'
import type { Message, Tokens } from '../api/opencode'
import { usePopover } from './Popover'

/**
 * 自动压缩设置（Studio 的 GET/POST /api/assistant/compaction，写在 env_studio/opencode.json 的 compaction 里）：
 * auto 是开关；buffer 是窗口里留作余量的部分，写成百分数或 tokens 数，对话涨到"窗口减余量"时开始压缩；keep_tokens 是压缩时原样保留的最近对话量。
 * 浮窗里给用户改的是"压缩阈值"（占到窗口的百分之几时压缩），它和余量相加是 100，换算见 CompactionForm。
 */
export type CompactionSettings = { auto: boolean; buffer: string | number; keep_tokens: number }

/** 这段对话目前占用的 tokens；模型还没有回复过时没有。 */
export function usageOf(messages: Message[]): Tokens | undefined {
  for (let i = messages.length - 1; i >= 0; i--) {
    const message = messages[i]
    if (message.type === 'assistant' && message.tokens) return message.tokens
  }
  return undefined
}

/** 明细的四个成分：of 从用量里取出这一项，缓存是读取和写入之和。 */
const PARTS: { label: string; icon: typeof Database; of: (tokens: Tokens) => number }[] = [
  { label: '输入', icon: ArrowDownLeft, of: tokens => tokens.input },
  { label: '缓存', icon: Database, of: tokens => tokens.cache.read + tokens.cache.write },
  { label: '输出', icon: ArrowUpRight, of: tokens => tokens.output },
  { label: '推理', icon: Brain, of: tokens => tokens.reasoning },
]
const EMPTY: Tokens = { input: 0, output: 0, reasoning: 0, cache: { read: 0, write: 0 } }
const totalOf = (tokens: Tokens) => PARTS.reduce((sum, part) => sum + part.of(tokens), 0)
/** 余量没设置、或者设置不小于窗口（服务会忽略它）时，服务用的默认余量：窗口的 15%，不少于 1.6 万 tokens。 */
const defaultReserve = (limit: number) => Math.max(Math.floor(limit * 0.15), limit >= 32000 ? 16000 : 0)
/** 服务在窗口里给回复留出的余量（tokens）：设置是百分数时按窗口算，是 tokens 数时原样用。 */
function reserveOf(limit: number, buffer?: string | number) {
  const tokens = typeof buffer === 'string' ? Math.round(limit * Number.parseFloat(buffer) / 100) : buffer
  return tokens !== undefined && Number.isFinite(tokens) && tokens >= 0 && tokens < limit ? tokens : defaultReserve(limit)
}
/** 压缩阈值：占到窗口的百分之几时自动压缩，也就是窗口里余量之外的部分，保留一位小数。
 * 例：窗口 328,000、余量 49,200（15%）时返回 85；余量是 50,000 时返回 84.8。 */
const thresholdOf = (limit: number, reserve: number) => Math.round((1 - reserve / limit) * 1000) / 10
const count = (n: number) => n >= 10000 ? `${(n / 10000).toFixed(1).replace(/\.0$/, '')} 万` : n.toLocaleString()

/**
 * 触发按钮加浮窗。
 * tokens 是最近一次模型调用的用量（没有回复过时为空，显示 0%），limit 是当前模型声明的窗口大小，缺了它整个按钮都不显示。
 * model 是当前模型在配置里的名字（<provider>/<模型>），浮窗靠它保存窗口大小；没传时浮窗里没有"上下文窗口"这一行。
 * total 和 cost 是这段对话的累计用量和费用（会话信息里带着），显示在浮窗底部。
 * canCompact 为真时浮窗里有"立即压缩"按钮（对话里已经有模型回复），onCompact 执行压缩。
 * settings 是自动压缩的设置，onSave 保存它的修改；onWindow 保存窗口大小。保存失败时在表单里提示。
 * disabled 时强制收起：助手正在执行时不打开浮窗。
 */
export function ContextUsage({ tokens, limit, model, total, cost, disabled, canCompact, onCompact, settings, onSave, onWindow }: {
  tokens?: Tokens; limit?: number; model?: string; total?: Tokens; cost?: number; disabled?: boolean
  canCompact?: boolean; onCompact?: () => void; settings?: CompactionSettings; onSave?: (changes: CompactionSettings) => Promise<void>
  onWindow?: (context: number) => Promise<void>
}) {
  const [open, setOpen] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null), id = useId()
  useEffect(() => { if (disabled) setOpen(false) }, [disabled])
  if (!limit) return null
  const usage = tokens ?? EMPTY
  const reserve = reserveOf(limit, settings?.buffer)
  const used = totalOf(usage)
  const percent = Math.min(100, Math.round(used / limit * 100))
  const level = levelOf(used, limit, settings?.auto ? reserve : 0)
  return <>
    <button className="context-usage" data-level={level} aria-expanded={open} aria-haspopup="dialog" aria-controls={open ? id : undefined}
      ref={trigger} disabled={disabled} onClick={() => setOpen(!open)} aria-label={`上下文用量 ${percent}%，查看明细`}>
      <i className="meter" aria-hidden="true"><i style={{ width: `${percent}%` }} /></i>{percent}%
    </button>
    {/* 只有换模型才重建浮窗；保存设置时保留展开状态和键盘焦点。 */}
    <AnimatePresence>{open && <ContextPanel key={model} id={id} trigger={trigger} close={() => setOpen(false)}
      {...{ usage, limit, reserve, percent, level, total, cost, compactable: !!canCompact && !disabled, onCompact, settings, onSave, model, onWindow }} />}</AnimatePresence>
  </>
}

/** 占用程度：到压缩阈值为 full，到它的七成为 high，其余不标。 */
function levelOf(used: number, limit: number, reserve: number) {
  return used >= limit - reserve ? 'full' : used >= (limit - reserve) * 0.7 ? 'high' : undefined
}

type PanelProps = {
  id: string; trigger: RefObject<HTMLButtonElement | null>; close: () => void
  usage: Tokens; limit: number; reserve: number; percent: number; level?: string
  total?: Tokens; cost?: number; compactable: boolean; onCompact?: () => void
  settings?: CompactionSettings; onSave?: (changes: CompactionSettings) => Promise<void>
  model?: string; onWindow?: (context: number) => Promise<void>
}

/** 点开的浮窗，只在打开时挂载：位置和关闭方式见 Popover.tsx 的 usePopover，所以定位的逻辑只在打开之后执行。 */
function ContextPanel({ id, trigger, close, usage, limit, reserve, percent, level, total, cost, compactable, onCompact, settings, onSave, model, onWindow }: PanelProps) {
  const panel = useRef<HTMLDivElement>(null)
  usePopover(panel, trigger, close)
  const used = totalOf(usage)
  const threshold = thresholdOf(limit, reserve)
  const [expanded, expand] = useState(false)
  const detail = useId()
  const exact = (n: number) => n.toLocaleString('zh-CN')
  const automatic = settings?.auto
  const status = automatic ? `${threshold}% 时自动压缩` : '自动压缩已关闭'
  return <motion.div ref={panel} id={id} role="dialog" aria-label="上下文用量" className="model-panel context-panel scroll"
    initial={{ opacity: 0, y: 7, scale: .98 }} animate={{ opacity: 1, y: 0, scale: 1 }} exit={{ opacity: 0, y: 3 }} transition={{ duration: .16 }}>
    <div className="context-head">
      <Layers3 /><h3>上下文用量</h3>
      <button className="icon" aria-label="关闭上下文用量" onClick={() => { close(); trigger.current?.focus({ preventScroll: true }) }}><X /></button>
    </div>
    <div className="context-overview" data-level={level}>
      <div className="context-amount">
        <strong>{percent}<span>%</span></strong>
        <span title={`${exact(used)} / ${exact(limit)} tokens`}><b>{count(used)}</b> / {count(limit)} tokens</span>
      </div>
      <div className="context-bar" aria-hidden="true">
        <div className="context-track"><i style={{ transform: `scaleX(${Math.min(1, used / limit)})` }} /></div>
        {automatic && <i className="context-limit" style={{ transform: `translateX(${threshold}%)` }} />}
      </div>
      <dl className="context-parts">{PARTS.map(({ label, icon: Icon, of }) => {
        const value = of(usage)
        return <div key={label} title={`${label} ${exact(value)} tokens`}>
          <dt><Icon aria-hidden="true" />{label}</dt><dd>{count(value)}</dd>
        </div>
      })}</dl>
    </div>
    {settings ? <>
      <button className="context-settings" aria-label="压缩设置" aria-expanded={expanded} aria-controls={detail} onClick={() => expand(!expanded)}>
        <SlidersHorizontal /><b>压缩设置</b><span>{!expanded && status}</span><ChevronDown className="chev" />
      </button>
      <div id={detail} className="context-options" inert={!expanded}><div>
        <CompactionForm {...{ limit, reserve, settings, model, onSave, onWindow }} />
      </div></div>
    </> : <p className="context-hint">暂时无法读取压缩设置</p>}
    <div className="context-foot">
      {total && <span title={`累计 ${exact(totalOf(total))} tokens`}>累计 {count(totalOf(total))} tokens{cost ? <span className="context-cost">${cost.toFixed(4)}</span> : null}</span>}
      <button className="btn" disabled={!compactable} onClick={onCompact}><Minimize2 />立即压缩</button>
    </div>
  </motion.div>
}

/**
 * 上下文窗口和自动压缩的设置，改了之后出现"保存"。
 * - 上下文窗口：当前模型的窗口（tokens），保存时由 onWindow 写回它的模型声明；model 是这个模型在配置里的名字（<provider>/<模型>），没有它时不显示这一行。
 * - 压缩阈值：界面上写的是"占到窗口的百分之几时压缩"，保存时换算成服务里的余量：阈值 70 存成 "30%"。
 *   阈值的初值由余量换算而来（reserve 是余量按当前窗口算出的 tokens）；没改阈值时余量原样保存，不因为换算而变。
 *   例：配置里的余量是 tokens 数 50,000、窗口 328,000 时，阈值显示 84.8；这时只改保留量就保存，文件里的余量还是 50,000。
 * - 保留最近：压缩时原样留下的对话量，手动压缩也用它，所以关掉自动压缩之后仍然可以改。
 * 窗口必须大于保留量（保留的最近对话比窗口还大时，压完立刻又超过窗口），Studio 保存窗口时也查这一条。
 */
function CompactionForm({ limit, reserve, settings, model, onSave, onWindow }: {
  limit: number; reserve: number; settings: CompactionSettings; model?: string; onSave?: PanelProps['onSave']; onWindow?: PanelProps['onWindow']
}) {
  const initial = thresholdOf(limit, reserve)
  const [auto, setAuto] = useState(settings.auto)
  const [threshold, setThreshold] = useState(String(initial))
  // 例：余量按固定 tokens 设置时，改完窗口大小要重新换算阈值。
  useEffect(() => setThreshold(String(initial)), [initial])
  const [keep, setKeep] = useState(String(settings.keep_tokens))
  const [size, setSize] = useState(String(limit))
  const [saving, setSaving] = useState(false)
  const [error, fail] = useState('')
  const at = Number(threshold), kept = Number(keep), room = Number(size)
  // 三项各自合不合法。阈值最多一位小数（乘 10 之后是整数），它和余量相加是 100，所以两端也只能取到 1 和 99。
  const sound = {
    keep: keep.trim() !== '' && Number.isInteger(kept) && kept >= 0,
    size: size.trim() !== '' && Number.isInteger(room) && room > kept,
    // 关着自动压缩时没有阈值这一行，之前填过的值不再计较。
    threshold: !auto || (threshold.trim() !== '' && Number.isFinite(at) && at >= 1 && at <= 99 && Math.round(at * 10) === at * 10),
  }
  const valid = sound.keep && sound.size && sound.threshold
  const tuned = auto !== settings.auto || (auto && at !== initial) || kept !== settings.keep_tokens
  const resized = !!model && !!onWindow && room !== limit
  const dirty = tuned || resized
  const hint = !sound.keep ? '保留量填 tokens 数。'
    : !sound.size ? '上下文窗口要大于压缩时保留的 tokens 数。'
    : !sound.threshold ? '阈值填 1 到 99 之间的数（最多一位小数）。'
    : !auto ? '关闭后不会自动压缩，上下文占满时需要手动压缩。' : undefined
  async function submit() {
    setSaving(true); fail('')
    try {
      // 两处写在同一个配置文件里，先后各保存一次；前一次已经确认过服务空闲。
      if (onSave && tuned) await onSave({ auto, buffer: auto && at !== initial ? `${Math.round((100 - at) * 10) / 10}%` : settings.buffer, keep_tokens: kept })
      if (onWindow && resized) await onWindow(room)
    } catch (e) { fail(e instanceof Error ? e.message : '保存失败，请重试。') }
    finally { setSaving(false) }
  }
  return <form className="context-form" noValidate onChange={() => fail('')} onSubmit={e => { e.preventDefault(); if (saving || !valid || !dirty) return; void submit() }}>
    <fieldset disabled={saving}>
      <div className="context-form-head"><b>自动压缩</b>
        <button type="button" role="switch" aria-checked={auto} aria-label="自动压缩" className="switch" onClick={() => { setAuto(!auto); fail('') }}><span /></button></div>
      <div className="context-fields">
        {model && <label><span>上下文窗口</span><span className="context-input">
          <input type="number" aria-invalid={!sound.size} min={1} step={1} value={size} onChange={e => setSize(e.target.value)} /><i aria-hidden="true">tokens</i>
        </span></label>}
        {auto && <label><span>压缩阈值</span><span className="context-input">
          <input type="number" aria-invalid={!sound.threshold} min={1} max={99} step={0.1} value={threshold} onChange={e => setThreshold(e.target.value)} /><i aria-hidden="true">%</i>
        </span></label>}
        <label><span>保留最近</span><span className="context-input">
          <input type="number" aria-invalid={!sound.keep} min={0} step={1} value={keep} onChange={e => setKeep(e.target.value)} /><i aria-hidden="true">tokens</i>
        </span></label>
      </div>
    </fieldset>
    {(error || hint) && <p className="context-hint" role="status" data-error={!!error || !valid || undefined}>{error || hint}</p>}
    {dirty && valid && <div className="context-save">
      <span>保存会重启助手服务，保留对话记录。{resized && '请确认当前模型支持该窗口大小。'}</span>
      <button className="btn primary" disabled={saving}>{saving ? '正在保存' : '保存'}</button>
    </div>}
  </form>
}
