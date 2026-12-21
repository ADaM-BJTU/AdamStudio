/**
 * 对话里"上下文的起点"：画在一次压缩记录所在的位置（features/conversation.ts 的 turns 把记录归到它后面的第一轮上，
 * 对话末尾的记录由 Assistant.tsx 直接画在最后）。
 * 上下两条线中间写明这次压缩是手动还是自动、之前有多少轮从此不再发给模型；摘要可以展开看。
 * 压缩进行中写"正在压缩上下文"；失败写"上下文压缩失败"和原因，这时上下文没有变化。
 * 例：用户执行 /compact 之后，对话里出现"上下文从这里开始 · 手动压缩 · 15:42 · 之前的 3 轮已压成摘要，不再发给模型"，
 *   上面 3 轮变淡，点"查看摘要"展开摘要正文。
 */
import { useState } from 'react'
import { LoaderCircle } from 'lucide-react'
import type { Message } from '../api/opencode'
import { FormattedText } from './FormattedText'
import { when } from './evaluation'

/** record 是那条压缩记录，before 是它之前有几轮对话。 */
export function ContextBoundary({ record, before }: { record: Message; before: number }) {
  const [open, setOpen] = useState(false)
  const time = record.time?.created ? when(new Date(record.time.created).toISOString()) : ''
  const reason = record.reason === 'auto' ? '占用接近上限，服务自动压缩' : '手动压缩'
  const failure = record.error?.message || record.error?.type
  return <div className="context-boundary" role="separator" aria-label="上下文起点" data-status={record.status}>
    <span className="rule" />
    <b>{record.status === 'running' ? <><LoaderCircle className="spin" />正在压缩上下文</>
      : record.status === 'failed' ? '上下文压缩失败' : '上下文从这里开始'}</b>
    <span className="rule" />
    {record.status === 'completed' && <p>{reason}{time && ` · ${time}`}
      {before > 0 ? ` · 之前的 ${before} 轮已压成摘要，不再发给模型` : ' · 这之前的对话已压成摘要，不再发给模型'}</p>}
    {record.status === 'completed' && record.summary && <>
      <button className="link" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? '收起摘要' : '查看摘要'}</button>
      {open && <div className="summary"><FormattedText text={record.summary} /></div>}
    </>}
    {record.status === 'failed' && <p className="error">这次没有压缩，上下文没有变化。{failure ? `原因：${failure}` : ''}</p>}
  </div>
}
