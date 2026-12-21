import { useCallback, useLayoutEffect, useRef, useState } from 'react'

/** 只在贴底时跟随内容和视口的变化。上翻、展开旧步骤之后由用户控制位置。 */
export function useChatScroll(session: string, messages: readonly unknown[]) {
  const list = useRef<HTMLDivElement>(null)
  const content = useRef<HTMLDivElement>(null)
  const following = useRef(true)
  const lastTop = useRef(0)
  const [away, setAway] = useState(false)

  const latest = useCallback(() => {
    following.current = true
    setAway(false)
    const el = list.current
    if (el) {
      el.scrollTop = el.scrollHeight
      lastTop.current = el.scrollTop
    }
  }, [])

  // 出字当帧就贴底；ResizeObserver 另管宽度、卡片和输入框高度的变化。
  useLayoutEffect(() => {
    if (following.current) latest()
  }, [messages, latest])

  useLayoutEffect(() => {
    const el = list.current!, body = content.current!
    const remaining = () => el.scrollHeight - el.clientHeight - el.scrollTop
    function onScroll() {
      // 程序滚到底部产生的 scroll 可能晚于下一段文字，内容增高不等于用户上翻。
      if (el.scrollTop === lastTop.current) return
      if (remaining() <= 4) following.current = true
      else if (el.scrollTop < lastTop.current) following.current = false
      lastTop.current = el.scrollTop
      setAway(!following.current)
    }
    function onWheel(e: WheelEvent) {
      // 滚轮事件比 scroll 早一帧，避免同帧到达的新字抵消这次上翻。内层输出框能滚动时让它先滚。
      if (e.deltaY >= 0 || el.scrollTop <= 0) return
      for (let node = e.target as HTMLElement; node && node !== el; node = node.parentElement!) {
        if (node.scrollTop > 0 && node.scrollHeight > node.clientHeight) return
      }
      following.current = false
    }
    function onDisclosure(e: MouseEvent) {
      const toggle = (e.target as Element).closest('summary, button[aria-expanded]')
      if (!toggle) return
      const opening = toggle.matches('summary') ? !toggle.parentElement?.hasAttribute('open') : toggle.getAttribute('aria-expanded') === 'false'
      // 例如点击刚滚入视口的命令，点击前的 scroll 可能稍后才到，不能让它重新开启跟随。
      lastTop.current = el.scrollTop
      if (opening) following.current = false
    }
    let previousBottom = el.scrollHeight - el.clientHeight
    const observer = new ResizeObserver(() => {
      // 收起后恰好回到底部时，scrollTop 可能没变。只在可滚动范围缩小时恢复跟随，避免抢走展开的第一帧。
      const bottom = el.scrollHeight - el.clientHeight
      if (following.current || (bottom < previousBottom && remaining() <= 1)) latest()
      else setAway(remaining() > 4)
      previousBottom = bottom
    })
    latest()
    observer.observe(body)
    observer.observe(el)
    el.addEventListener('scroll', onScroll, { passive: true })
    el.addEventListener('wheel', onWheel, { passive: true })
    body.addEventListener('click', onDisclosure, true)
    return () => {
      observer.disconnect()
      el.removeEventListener('scroll', onScroll)
      el.removeEventListener('wheel', onWheel)
      body.removeEventListener('click', onDisclosure, true)
    }
  }, [session, latest])
  return { list, content, away, latest }
}
