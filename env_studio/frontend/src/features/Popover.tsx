/**
 * 输入框上方浮窗共用的定位和关闭逻辑："模型与思考强度"（ModelMenu.tsx）、"上下文用量"（ContextUsage.tsx）和斜杠命令的候选列表（SlashCommands.tsx）都用。
 * 浮窗是 position: absolute，坐标按侧栏（<aside>）算，不能以输入框容器（.composer）为基准：那样会被容器的裁剪挡住。
 * - 位置（usePopoverPlace）：浮窗底边贴在输入框顶部上方 8px；输入框离侧栏顶部不足 235px 时，改贴在锚点顶部上方。侧栏或输入区尺寸变化时重新定位。
 * - 关闭（usePopoverDismiss）：点在浮窗和触发按钮之外、焦点移出这两个之外、按 Esc 都会关闭，关闭后焦点回到触发按钮。
 */
import { useEffect, useLayoutEffect, type RefObject } from 'react'

/** 把浮窗放到输入框上方：panel 是浮窗，anchor 是触发它的元素（在输入框容器里），用它找到输入框容器。只在浮窗挂载之后调用。 */
export function usePopoverPlace(panel: RefObject<HTMLElement | null>, anchor: RefObject<HTMLElement | null>) {
  useLayoutEffect(() => {
    const surface = panel.current!, anchorNode = anchor.current!, sidebar = surface.closest('aside')!
    function position() {
      const bounds = sidebar.getBoundingClientRect()
      const composerTop = anchorNode.closest('.composer')!.getBoundingClientRect().top
      const top = composerTop - bounds.top > 235 ? composerTop : anchorNode.getBoundingClientRect().top
      surface.style.bottom = `${bounds.bottom - top + 8}px`
      surface.style.maxHeight = `${Math.max(100, top - bounds.top - 20)}px`
    }
    position()
    const observer = new ResizeObserver(position)
    observer.observe(sidebar); observer.observe(anchorNode.closest('.chat-foot')!)
    return () => observer.disconnect()
  }, [panel, anchor])
}

/** 点在外面、焦点移出去、按 Esc 时关闭浮窗，关闭后焦点回到触发按钮。 */
export function usePopoverDismiss(panel: RefObject<HTMLElement | null>, trigger: RefObject<HTMLElement | null>, close: () => void) {
  useEffect(() => {
    function outside(e: Event) {
      const target = e.target as Node
      if (!panel.current?.contains(target) && !trigger.current?.contains(target)) close()
    }
    function escape(e: KeyboardEvent) {
      if (e.key === 'Escape') { e.stopPropagation(); close(); trigger.current?.focus({ preventScroll: true }) }
    }
    document.addEventListener('pointerdown', outside); document.addEventListener('focusin', outside)
    document.addEventListener('keydown', escape, true)
    return () => {
      document.removeEventListener('pointerdown', outside); document.removeEventListener('focusin', outside)
      document.removeEventListener('keydown', escape, true)
    }
  }, [panel, trigger, close])
}

/** 定位和关闭都用的浮窗：panel 是浮窗，trigger 是点开它的按钮。只在浮窗挂载之后调用。 */
export function usePopover(panel: RefObject<HTMLDivElement | null>, trigger: RefObject<HTMLButtonElement | null>, close: () => void) {
  usePopoverPlace(panel, trigger)
  usePopoverDismiss(panel, trigger, close)
}
