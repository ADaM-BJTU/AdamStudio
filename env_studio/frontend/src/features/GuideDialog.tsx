import { useEffect, useRef } from 'react'
import { createPortal } from 'react-dom'
import { X } from 'lucide-react'

/** 独立的展示页也能单独打开。嵌在工作台时只接受来自当前窗口的示例问法，交给用户编辑后发送。 */
export function GuideDialog({ close, choose }: { close: () => void; choose: (text: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const page = useRef<HTMLIFrameElement>(null)
  useEffect(() => {
    const el = dialog.current!
    el.showModal()
    return () => el.close()
  }, [])
  useEffect(() => {
    function receive(e: MessageEvent) {
      if (e.origin !== location.origin || e.source !== page.current?.contentWindow) return
      if (e.data?.type === 'guide-close') close()
      if (e.data?.type === 'guide-example' && typeof e.data.text === 'string' && e.data.text.length <= 500) choose(e.data.text)
    }
    window.addEventListener('message', receive)
    return () => window.removeEventListener('message', receive)
  }, [close, choose])
  return createPortal(<dialog className="guide-dialog" aria-label="助手能力一览" ref={dialog} onCancel={close}
    onClick={e => { if (e.target === dialog.current) close() }}>
    <button className="icon" title="关闭能力展示" onClick={close}><X /></button>
    <iframe title="助手能力和执行效果" ref={page} src="/assistant-guide/index.html" />
  </dialog>, document.body)
}
