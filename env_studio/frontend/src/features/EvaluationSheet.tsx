/**
 * 通用弹层：一个原生 <dialog> 加标题栏和关闭按钮，内容完全由 children 决定，自己不取数。
 *
 * 用它的地方：评测中心的确认评测计划、题面详情、调整题集、预算设置、批次里的试次详情和停止派发确认框，以及助手的会话历史。
 * 结构：<dialog class="eval-sheet …"> 里是一个 .dialog-body，开头是 .panel-head（标题和关闭按钮），后面是 children。
 * 调用方用条件渲染控制它的生命周期（如 {plan && <Sheet … />}），挂载时 showModal() 打开，卸载时 close()。
 * 关闭一律走 close 回调（右上角的叉、Esc、点在遮罩上），由调用方改掉状态后再卸载它。
 */
import { useEffect, useRef, type ReactNode } from 'react'
import { X } from 'lucide-react'

/** title 是标题和无障碍名称；close 是关闭回调；className 追加在 eval-sheet 后面，给各个弹层自己的样式用。 */
export function Sheet({ title, close, children, className = '' }: { title: string; close: () => void; children: ReactNode; className?: string }) {
  const ref = useRef<HTMLDialogElement>(null)
  // 挂载即打开，卸载即关闭。
  // showModal() 把 dialog 放进浏览器顶层，页面其余部分不可交互，所以弹层里的下拉菜单必须挂进 dialog 内部（见 Choice 里的 host）。
  useEffect(() => { const el = ref.current!; el.showModal(); return () => el.close() }, [])
  // Esc 触发 cancel 事件：先 preventDefault，再走 close()。
  // 不让 dialog 自己关掉，否则它的 open 状态会和调用方的状态对不上。
  // 点在 dialog 自身（遮罩区域）上也算关闭；点在内容上时 e.target 是内部元素，不算。
  return <dialog ref={ref} className={`eval-sheet ${className}`} aria-label={title} onCancel={e => { e.preventDefault(); close() }} onClick={e => { if (e.target === ref.current) close() }}>
    <div className="dialog-body"><div className="panel-head"><h2>{title}</h2><button className="icon" aria-label="关闭" onClick={close}><X /></button></div>
      {children}</div></dialog>
}
