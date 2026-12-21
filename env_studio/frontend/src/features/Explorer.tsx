/**
 * 环境编辑器左侧的目录：按评测分组列出全部环境包（题包），带搜索和收藏；目录收起后只剩一条窄栏，作为快捷入口（展开、搜索、接入新评测、只看收藏）。
 *
 * 数据只有一份：items 是 GET packages 的结果（Package[]），由 App.tsx 的 EditorWorkspace 取回并持有，这里不发请求。
 * 选中一项就调 select(key)，key 是 keyOf(item)，即 `<benchmark>/<task_id>`；current 是当前选中的键。
 * 星标记在服务器上（后端 workspace/stars.py，GET / POST stars）：一个题包键的数组，表示收藏了哪些题包；挂载时取一次，点星时写整份。
 *
 * 这个文件里没有业务规则。
 * 下面的 symbols 表只决定每个评测分组旁画哪个图标，纯展示用。
 */
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Blocks, BriefcaseBusiness, ChevronDown, Folder, PanelLeftClose, PanelLeftOpen, Plus, Search, SquareTerminal, Star, X } from 'lucide-react'
import { motion } from 'motion/react'
import { keyOf, request, taskTitle, type Package } from '../environment'
import { startConnect, useWorkspace } from '../stores/workspace'
import { SidebarCompanion, SidebarScene } from './SidebarScene'
import './sidebar.css'

// 目录分组旁的装饰图标，键是评测标识。
// 纯展示用：不参与分组、搜索或选中，没列出的评测一律用 Folder。
const symbols: Record<string, typeof Folder> = { workbuddy: BriefcaseBusiness, 'skillsbench-v1.1': Blocks, 'terminal-bench-2.1': SquareTerminal }
// 当前题包那根高亮条移动到另一个题包时用的过渡曲线。
const glide = { duration: .38, ease: [.22, .82, .26, 1] as const }

/**
 * 目录面板与窄栏。
 * props：items 是全部环境包，current 是选中的键，select 是选中回调；shown 为 true 时显示完整目录，为 false 时目录 inert（隐藏），只剩窄栏；toggle 在两者之间切换。
 * 两块始终都渲染，靠 inert 和样式切换，所以搜索框里的文字、展开的分组在收起再展开之后还在。
 */
export function Explorer({ items, current, select, shown, toggle }: {
  items: Package[]; current: string; select: (key: string) => void; shown: boolean; toggle: () => void
}) {
  const [query, search] = useState('')
  // open：手动展开或收起的分组。
  // 搜索或只看收藏时所有分组都展开（见下面 map 里的 expanded）。
  const [open, setOpen] = useState<string[]>([])
  // 收藏的题包键，记在服务器上：挂载时取一次，取到之前没有收藏。
  const [favorites, setFavorites] = useState<string[]>([])
  useEffect(() => {
    const ctl = new AbortController()
    void request<{ stars: string[] }>('stars', undefined, ctl.signal).then(({ stars }) => {
      // 以前星标记在浏览器里（studio:stars）：服务器上还没有时把那份搬过去，搬完删掉。
      let legacy: string[] = []
      try { legacy = JSON.parse(localStorage.getItem('studio:stars') || '[]') } catch { /* 读不出来就当没有。 */ }
      if (!stars.length && legacy.length) {
        void request('stars', { stars: legacy }).then(() => localStorage.removeItem('studio:stars')).catch(() => { /* 没搬过去就留着，下次再搬。 */ })
        if (!ctl.signal.aborted) setFavorites(legacy)
        return
      }
      try { localStorage.removeItem('studio:stars') } catch { /* 删不掉也不影响。 */ }
      if (!ctl.signal.aborted) setFavorites(stars)
    }).catch(() => { /* 读不到就先不显示收藏，点星时会再写一份。 */ })
    return () => ctl.abort()
  }, [])
  const [onlyStars, filter] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  const list = useRef<HTMLDivElement>(null)
  // 评测中心在前台时目录整体不响应：快捷键和自动聚焦都让开。
  const evaluating = useWorkspace(s => s.evaluating)
  const term = query.trim().toLowerCase()
  // 评测标识到展示名的对照，分组标题用展示名。
  const labels = new Map(items.map(t => [t.benchmark, t.benchmark_label]))
  // 搜索不区分大小写，匹配的是标题、题目 ID、评测标识和展示名拼起来的一段文字；开了"仅看收藏"再按收藏过滤。
  const visible = items.filter(t => (!onlyStars || favorites.includes(keyOf(t))) &&
    `${t.title} ${t.task_id} ${t.benchmark} ${t.benchmark_label}`.toLowerCase().includes(term))
  // 分组按评测标识，顺序是它们在 items 里第一次出现的顺序（列表本身按评测排好）。
  const groups = [...new Set(items.map(t => t.benchmark))]
  // 题包键是 `<benchmark>/<task_id>`，斜杠前面就是它所在的分组。
  const selectedGroup = current.split('/')[0]
  const today = new Date()
  // 目录收起时点了"搜索"：先记下来，等目录展开后由下面 useLayoutEffect 把焦点放进搜索框。
  const pendingFocus = useRef(false)
  // 有搜索词或只看收藏时列表已经变了，不把当前题包滚动到可见范围。
  const filtered = !!term || onlyStars
  // 当前题包所在的分组自动展开。
  useEffect(() => {
    if (!current) return
    setOpen(prev => prev.includes(selectedGroup) ? prev : [...prev, selectedGroup])
  }, [current, selectedGroup])
  // 当前题包变化后延迟 300 毫秒，把它滚动到列表的可见范围里（只滚动必要的距离）。
  useEffect(() => {
    if (!current || filtered) return
    const timer = setTimeout(() => list.current?.querySelector('.expanded [aria-current]')?.scrollIntoView({ block: 'nearest' }), 300)
    return () => clearTimeout(timer)
  }, [current, filtered])
  // 目录展开之后，如果之前有人要求聚焦搜索框（收起状态下点了搜索），在这里聚焦；这个标记只生效一次。
  useLayoutEffect(() => {
    if (shown && !evaluating && pendingFocus.current) input.current?.focus({ preventScroll: true })
    pendingFocus.current = false
  }, [shown, evaluating])
  // 目录已经展开时直接聚焦搜索框；收起时先展开，聚焦交给上面那段 useLayoutEffect。
  function focusSearch() {
    if (shown) return input.current?.focus({ preventScroll: true })
    pendingFocus.current = true
    toggle()
  }
  // 快捷键 /：按下的不是组合键、焦点不在输入框或文本域等可编辑的控件里、没有对话框打开、也不在评测中心时，聚焦搜索框。
  // 这个 effect 没有依赖数组，每次渲染都会重新挂载监听，所以监听里用到的 shown、evaluating 总是最新的。
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (evaluating || e.ctrlKey || e.metaKey || e.altKey || document.querySelector('dialog[open]') ||
          (e.target as HTMLElement).matches('textarea,input,select,[contenteditable=true]')) return
      if (e.key === '/') { e.preventDefault(); focusSearch() }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })
  // 收藏或取消收藏一个题包，并把整个收藏列表写回服务器；写不进去时只在本次页面内有效。
  function star(id: string) {
    const next = favorites.includes(id) ? favorites.filter(k => k !== id) : [...favorites, id]
    setFavorites(next)
    void request('stars', { stars: next }).catch(() => { /* 写不到服务器：这次收藏只在本次打开的页面里有效。 */ })
  }
  return <>
    <aside className="explorer" aria-label="环境包目录" inert={!shown}>{/* 完整目录，inert 时不响应任何交互。
        背景的雪景只在目录展开、且评测中心不在前台时才动。 */}
      <SidebarScene active={shown && !evaluating} />
      <div className="directory-head">{/* 头部：日期、标题（带通过过滤的题包数）、像素伙伴，以及"仅看收藏"和"收起目录"两个按钮。 */}
        <div className="directory-date">{today.getMonth() + 1}.{String(today.getDate()).padStart(2, '0')} · 周{'日一二三四五六'[today.getDay()]}</div>
        <div className="directory-title"><h2>环境包 <small>{visible.length}</small></h2><SidebarCompanion /></div>
        <div className="directory-actions">
          <button className={'icon ' + (onlyStars ? 'starred' : '')} title={onlyStars ? '显示全部' : '仅看收藏'} aria-pressed={onlyStars} onClick={() => filter(!onlyStars)}><Star /></button>
          <button className="icon" title="收起目录" onClick={toggle}><PanelLeftClose /></button>
        </div>
      </div>
      <div className="search">{/* 搜索框：Esc 清空；没有搜索词时右边显示快捷键提示 /，有的话显示清空按钮。 */}<Search /><input ref={input} type="text" value={query} aria-label="搜索环境包" placeholder="搜索环境包" onChange={e => search(e.target.value)} onKeyDown={e => { if (e.key === 'Escape') search('') }} />
        {query ? <button className="icon" onClick={() => { search(''); input.current?.focus() }} title="清空搜索"><X /></button> : <kbd>/</kbd>}
      </div>
      <div ref={list} className="tree scroll">{/* 分组列表。 */}
        {groups.map(group => {
          // 这个评测下通过过滤的题包；一个都没有，这一组整个不画。
          const children = visible.filter(t => t.benchmark === group)
          if (!children.length) return null
          // 搜索或只看收藏时所有分组都展开，否则看 open 里有没有它。
          // 图标查 symbols 表，查不到用 Folder。
          const expanded = filtered || open.includes(group)
          const Icon = symbols[group] || Folder
          return <section key={group} className={expanded ? 'expanded' : undefined}>
            <button className="group" aria-expanded={expanded} onClick={() => {
              // 搜索或只看收藏时点分组标题：先清掉过滤，再按点击的结果切换展开状态。
              if (term || onlyStars) { search(''); filter(false) }
              setOpen(expanded ? open.filter(k => k !== group) : [...open, group])
            }}><Icon /><span>{labels.get(group)!}</span><small>{children.length}</small><ChevronDown className="chev" /></button>
            <div className="group-list" inert={!expanded}><motion.div layoutScroll>
              {children.map(t => {
                const id = keyOf(t), active = id === current, pinned = favorites.includes(id)
                // 当前题包有一根高亮条，layoutId 让它在题包之间平滑移动。
                // 显示的名字经过 taskTitle；悬停提示里是完整标题和题目 ID。
                return <div className={'item ' + (active ? 'active' : '')} key={id}>
                  {active && <motion.div layoutId="current-task" className="rail" transition={glide} />}
                  <button title={`${t.title} · ${t.task_id}`} aria-current={active || undefined} onClick={() => select(id)}><span>{taskTitle(t.title, t.task_id)}</span></button>
                  <button className={'icon pin ' + (pinned ? 'starred' : '')} title={pinned ? '取消收藏' : '收藏'} onClick={() => star(id)}><Star /></button>
                </div>
              })}
            </motion.div></div>
          </section>
        })}
        {!visible.length && <p className="empty">{onlyStars ? '没有匹配的收藏' : '没有找到环境包'}</p>}
      </div>
    </aside>{/* 窄栏，目录收起时显示：展开目录、搜索、接入新评测（打开助手，由总览助手发出那句提问，见 stores/workspace 的 startConnect），最下面是只看收藏。 */}
    <aside className="directory-rail" aria-label="目录快捷入口" inert={shown}>
      <button title="展开目录" onClick={toggle}><PanelLeftOpen /></button>
      <button title="搜索环境包" onClick={focusSearch}><Search /></button>
      <button title="接入新评测" onClick={startConnect}><Plus /></button>
      <button title="查看收藏" onClick={() => { search(''); filter(true); toggle() }}><Star /></button>
    </aside>
    <DirectoryGrip shown={shown} toggle={toggle} />
  </>
}

/**
 * 目录右边缘的拖拽把手（视觉上只是一个窄条，对读屏软件隐藏）。
 * - 按下：只响应主按钮的主指针。
 *   记下起点、可拖动的距离 range 和当前的展开进度 progress；
 * - 拖动：把进度（0 到 1）写进 studio 元素的 CSS 变量 --directory-open，由样式换算成目录的宽度。
 *   data-dragging 让样式在拖动期间关掉过渡动画，宽度才能跟手；
 * - 松手：进度不小于一半算"展开"，与当前状态不同才调 toggle；
 * - 失去指针捕获（松手或被打断）：清掉临时写入的变量和标记，宽度交回给样式按 left 类决定。
 */
function DirectoryGrip({ shown, toggle }: { shown: boolean; toggle: () => void }) {
  const drag = useRef<{ start: number; range: number; progress: number } | null>(null)
  return <div className="directory-grip" aria-hidden="true"
    onPointerDown={e => {
      if (e.button !== 0 || !e.isPrimary) return
      const studio = e.currentTarget.parentElement!
      const range = studio.querySelector<HTMLElement>('.explorer')!.offsetWidth - studio.querySelector<HTMLElement>('.directory-rail')!.offsetWidth
      const progress = Number(getComputedStyle(studio).getPropertyValue('--directory-open'))
      drag.current = { start: e.clientX - progress * range, range, progress }
      e.currentTarget.setPointerCapture(e.pointerId)
      studio.style.setProperty('--directory-open', String(progress))
      studio.dataset.dragging = ''
    }}
    onPointerMove={e => {
      if (!drag.current || !e.currentTarget.hasPointerCapture(e.pointerId)) return
      const { start, range } = drag.current
      drag.current.progress = Math.min(1, Math.max(0, (e.clientX - start) / range))
      e.currentTarget.parentElement!.style.setProperty('--directory-open', String(drag.current.progress))
    }}
    onPointerUp={() => {
      if (drag.current && (drag.current.progress >= .5) !== shown) toggle()
    }}
    onLostPointerCapture={e => {
      const studio = e.currentTarget.parentElement!
      drag.current = null
      delete studio.dataset.dragging
      studio.style.removeProperty('--directory-open')
    }} />
}
