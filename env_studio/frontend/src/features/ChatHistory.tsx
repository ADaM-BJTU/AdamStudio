import { useState } from 'react'
import { Check, ListChecks, LoaderCircle, MessageCircle, Pencil, Trash2, X } from 'lucide-react'
import { errorText } from '../environment'
import { UNTITLED, type Mode, type useSessions } from './conversation'
import { Sheet } from './EvaluationSheet'
import { when } from './evaluation'

/** 选中的是会话编号，不是列表位置。例：收到新回复后会话移到第一行，原来勾选的仍是同一条。 */
export function ChatHistory({ mode, chats, open, close, busy, changed, cleared }: {
  mode: Mode; chats: ReturnType<typeof useSessions>; open: (id: string) => void; close: () => void
  busy: boolean; changed: () => void; cleared: () => void
}) {
  const [editing, edit] = useState('')
  const [name, setName] = useState('')
  const [multi, setMulti] = useState(false)
  const [selected, select] = useState<string[]>([])
  const [confirm, ask] = useState<string[]>([])
  const [saving, setSaving] = useState(false)
  const [error, fail] = useState('')
  const { rows, active } = chats
  const available = rows.filter(row => !(busy && row.id === active) && (row.time.busy ?? 0) <= (row.time.idle ?? 0)).map(row => row.id)
  const picked = selected.filter(id => available.includes(id))
  const all = picked.length > 0 && picked.length === available.length
  const locked = confirm.length > 0 || saving
  const target = confirm.length === 1 ? rows.find(row => row.id === confirm[0]) : undefined
  const scope = mode === 'task' ? '本题' : '总览'

  function reset() {
    edit(''); setMulti(false); select([]); ask([]); fail('')
  }
  async function save() {
    const title = name.trim()
    if (saving || !title) return
    setSaving(true); fail('')
    try {
      await chats.rename(editing, title)
      edit(''); changed()
    } catch (e) { fail(errorText(e)) }
    finally { setSaving(false) }
  }
  async function remove() {
    if (saving || !confirm.length) return
    if (confirm.some(id => !available.includes(id))) {
      ask([]); fail('会话状态已变化，请重新选择。'); return
    }
    setSaving(true); fail('')
    try {
      const failed = await chats.remove(confirm)
      if (!chats.here()) return
      if (confirm.includes(active) && !failed.includes(active)) cleared()
      changed(); reset()
      if (failed.length) {
        select(failed); setMulti(true)
        fail(`${failed.length} 条会话未能删除，已保留选中，可以重试。`)
      }
    } finally { setSaving(false) }
  }
  function cancel() {
    if (saving) return
    if (confirm.length) ask([])
    else if (editing || multi) reset()
    else close()
  }
  return <Sheet title="会话历史" close={cancel} className="history-sheet">
    <div className="history-bar">
      {confirm.length ? <>
        <div role="alert"><strong>{target ? `删除「${target.title || UNTITLED}」？` : `删除 ${confirm.length} 条会话？`}</strong>
          <small>{confirm.includes(active) ? '包含当前会话，删除后将开启新对话。' : ''}删除后无法恢复。</small></div>
        <button className="btn" disabled={saving} onClick={cancel}>取消</button>
        <button className="btn history-delete" disabled={saving} onClick={remove}>{saving ? <LoaderCircle className="spin" /> : <Trash2 />}确认删除</button>
      </> : multi ? <>
        <label><input type="checkbox" checked={all} disabled={!available.length} onChange={() => select(all ? [] : available)} />全选</label>
        <small>已选 {picked.length} 条</small><div className="spacer" />
        <button className="btn" onClick={reset}>取消</button>
        <button className="btn history-delete" disabled={!picked.length} onClick={() => { fail(''); ask(picked) }}><Trash2 />删除所选</button>
      </> : <>
        <span>{scope} · {rows.length} 条会话</span><div className="spacer" />
        <button className="btn" disabled={!available.length || !!editing} onClick={() => { reset(); setMulti(true) }}><ListChecks />批量删除</button>
      </>}
    </div>
    {error && <p role="alert" className="history-error">{error}</p>}
    <div className="dialog-content scroll chat-history">
      {!rows.length && <p className="empty">还没有历史对话</p>}
      {rows.map(row => {
        const id = row.id, title = row.title || UNTITLED
        const running = !available.includes(id)
        const checked = (confirm.length ? confirm : picked).includes(id)
        const label = <span className="history-label"><b title={title}>{title}</b><small>{when(new Date(row.time.updated).toISOString())}{id === active && ' · 当前'}{running && ' · 执行中'}</small></span>
        return <div className="chat-entry" key={id} data-selected={checked || undefined}>
          {editing === id ? <form onSubmit={e => { e.preventDefault(); void save() }}>
            <input aria-label="会话名称" autoFocus onFocus={e => e.target.select()} value={name} disabled={saving} placeholder="输入会话名称"
              onChange={e => { setName(e.target.value); fail('') }} onKeyDown={e => { if (e.key === 'Enter' && e.nativeEvent.isComposing) e.preventDefault() }} />
            <button className="icon" title="保存名称" disabled={!name.trim() || saving}>{saving ? <LoaderCircle className="spin" /> : <Check />}</button>
            <button type="button" className="icon" title="取消重命名" disabled={saving} onClick={cancel}><X /></button>
          </form> : multi ? <label><input type="checkbox" aria-label={`选择 ${title}`} disabled={locked || running} checked={checked}
            onChange={() => select(checked ? picked.filter(key => key !== id) : [...picked, id])} />{label}</label> : <>
            <button disabled={locked || !!editing} onClick={() => open(id)}><MessageCircle />{label}</button>
            <button className="icon" title="重命名会话" disabled={locked || !!editing} onClick={() => { edit(id); setName(title); fail('') }}><Pencil /></button>
            <button className="icon" title={running ? '执行中的会话不能删除' : '删除会话'} disabled={running || locked || !!editing} onClick={() => { fail(''); ask([id]) }}><Trash2 /></button>
          </>}
        </div>
      })}
    </div>
  </Sheet>
}
