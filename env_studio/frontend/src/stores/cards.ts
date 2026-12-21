/**
 * 两个面板共用服务器上卡片记录的界面副本（assistant/cards.py）。
 * 例：检阅后在评测中心启动，原对话里的 prt_1 立即显示「已提交评测」，刷新后从服务器读回同一批次。
 */
import { create } from 'zustand'
import { errorText, request } from '../environment'
import { endReview, useWorkspace } from './workspace'

type Run = { id: string; benchmark: string }
export type CardState = { status?: 'accepted' | 'rejected' | 'undone'; receipt?: string; batch?: Run }
export type CardChange = { [K in keyof CardState]?: CardState[K] | null }
type Cards = Record<string, CardState>
type Notify = (message: string) => void

export const useCards = create<Cards>(() => ({}))
// 例：进度通知触发重读时，提交回执可能还在写入。保留这期间改过的卡片，其余仍按服务端更新。
const writing = new Map<string, CardState>()
let version = 0
export async function loadCards(signal: AbortSignal) {
  const before = version
  const list = await request<Cards>('assistant/cards', undefined, signal)
  if (signal.aborted || before !== version) return
  for (const [part, state] of writing) list[part] = state
  useCards.setState(list, true)
  const review = useWorkspace.getState().review
  if (review && list[review.part]?.receipt) endReview(review.part)
}

/** 例：{ status: null } 重新打开参数建议；{ receipt: '已取消' } 结束操作卡片。 */
export function markCard(part: string, session: string, patch: CardChange, notify: Notify) {
  const next = { ...useCards.getState()[part] }
  for (const [name, value] of Object.entries(patch)) {
    if (value === null) delete next[name as keyof CardState]
    else if (value !== undefined) Object.assign(next, { [name]: value })
  }
  version++
  if (patch.receipt) endReview(part)
  useCards.setState({ [part]: next })
  if (!session) return
  writing.set(part, next)
  void request('assistant/cards', { part, session, ...patch }).then(() => {
    if (writing.get(part) === next) writing.delete(part)
    version++
  }).catch(e => {
    // 批次已经启动，写回执失败也不能重新露出启动按钮。
    if (!patch.batch && writing.get(part) === next) writing.delete(part)
    notify(`卡片状态未保存：${errorText(e)}`)
  })
}

/** 两个入口只在批次提交成功后调用一次。独立启动的批次只发进度通知。 */
export function submitted(run: Run, session: string, part: string | undefined, notify: Notify) {
  if (part) markCard(part, session, { receipt: '已提交评测', batch: run }, notify)
  if (session) void request('assistant/watch', { session, batch: run.id, benchmark: run.benchmark })
    .catch(e => notify(`评测已提交，进度通知登记失败：${errorText(e)}`))
}
