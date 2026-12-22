import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from 'react'
import { ArrowDown, Pause, Play, RotateCcw } from 'lucide-react'
import { useReducedMotion } from 'motion/react'
import { EnergyOrb, type OrbState } from '../../studio/EnergyOrb'

import type { BatchRecord } from '../../studio/Batch'
const Stage = lazy(() => import('../../studio/Stage'))
const chapters = [
  {
    id: 'editor',
    name: '环境编辑器',
    title: '同一道题，换个',
    accent: '条件。',
    copy: '让 Adam 改两条规则，保存分支。它会带上原题，准备一场同模型、同配置的对照评测。',
    color: '#f34b26',
    steps: ['选择原题', '提出调整', '核对建议', '应用参数', '命名分支', '保存分支', '查找题库', '匹配分支', '核对配置', '确认计划'],
  },
  {
    id: 'benchmarks',
    name: 'Benchmark 接入',
    title: '接入一次，',
    accent: '交给 Adam。',
    copy: '从上游仓库到首轮评测，Adam 查文档、配环境、接入评分器，再把成绩和 Trace 一起归档。',
    color: '#d84a20',
    steps: ['加载 Skill', '联网查阅', '询问范围', '授权安装', '准备环境', '接入适配器', '基线验收', '生成计划', '加入评测'],
  },
  {
    id: 'evaluations',
    name: '评测中心',
    title: '十套评测，',
    accent: '一键开跑。',
    copy: '十套 Benchmark 放在一起，勾选后一次启动。也可以告诉 Adam 跑哪些、何时跑，完成后直接查 Trace。',
    color: '#246dca',
    steps: ['集中管理', '多选题库', '交给 Adam', '批量启动', '查看成绩', '打开轨迹'],
  },
  {
    id: 'traces',
    name: 'Trace 管理中心',
    title: '少执行一步，',
    accent: '为什么零分？',
    copy: '同一份回答，调用上限从 3 次改为 4 次。让 Adam 读评分、用量和轨迹，找出是哪一步改变了结果。',
    color: '#13826b',
    steps: ['查看记录', '筛出零分', '读取指标', '通读轨迹', '定位原因', '放开第 4 步', '复盘结论'],
  },
]
// 操作切换快一些，参数确认和成绩卡仍留出阅读时间。
const stepDuration = [1850, 2250, 2750, 2500, 2800, 2550, 2850, 2750]
const states: OrbState[] = ['idle', 'thinking', 'deep', 'change', 'waiting', 'done', 'change', 'thinking', 'done']
const clamp = (v: number) => Math.min(1, Math.max(0, v))
const ease = (v: number) => clamp(v) ** 2 * (3 - 2 * clamp(v))
const mix = (a: number, b: number, t: number) => a + (b - a) * t

export function RealStudio() {
  const story = useRef<HTMLDivElement>(null),
    stage = useRef<HTMLDivElement>(null),
    host = useRef<HTMLDivElement>(null),
    orb = useRef<HTMLDivElement>(null)
  const reduced = useReducedMotion()
  const [index, select] = useState(0)
  const [ready, settle] = useState(false)
  const [visible, setVisible] = useState(!document.hidden)
  const [progress, record] = useState(chapters.map(() => ({ step: 0, paused: !!reduced, version: 0 })))
  const { step, paused, version } = progress[index]
  const [selectedRun, setRun] = useState<BatchRecord>()
  const dispatch = index === 3 && selectedRun && selectedRun.name !== 'TodoList'
  const chapter = dispatch
    ? {
        ...chapters[index],
        title: selectedRun.name,
        accent: ' · 调度轨迹',
        copy: '核对这次运行的范围、分发方式与返回记录。',
        steps: ['创建计划', '分发任务', '回收结果'],
      }
    : chapters[index]
  function inspect(row?: BatchRecord) {
    setRun(row)
    jump(3, 0, !!reduced)
  }
  const ended = step === chapter.steps.length - 1
  const playing = ready && visible && !paused && !ended
  function change(n: number, manual = true, restart = false) {
    record((prev) => prev.map((p, i) => (i === index ? { step: n, paused: manual, version: p.version + Number(restart) } : p)))
  }
  function jump(i: number, targetStep?: number, pause = true) {
    if (targetStep !== undefined)
      record((prev) => prev.map((p, j) => (j === i ? { paused: pause, step: targetStep, version: p.version + 1 } : p)))
    document.getElementById(chapters[i]?.id ?? 'quickstart')?.scrollIntoView({ behavior: reduced ? 'instant' : 'smooth' })
  }
  useEffect(() => {
    const update = () => setVisible(!document.hidden)
    document.addEventListener('visibilitychange', update)
    return () => document.removeEventListener('visibilitychange', update)
  }, [])
  useEffect(() => {
    if (!playing) return
    const timer = window.setTimeout(() => change(step + 1, false), index === 1 || index === 3 ? 3300 : (stepDuration[step] ?? 2700))
    return () => clearTimeout(timer)
  }, [playing, index, step, version])

  // 一条连续的滚动轴。每屏前半段留给操作，后半段把两幕折向同一个球心。
  useLayoutEffect(() => {
    const rail = story.current!,
      frame = stage.current!,
      signal = orb.current!
    let raf = 0,
      root: ShadowRoot | null = null
    let phase = 0,
      previous = 0,
      moved = 0,
      lastPos = NaN
    // 直接移动导航里的整组品牌。停靠位独立参与排版，品牌本身不复制、不换节点。
    const brand = document.querySelector<HTMLElement>('[data-adam-origin]')!
    const dock = brand.parentElement!
    const nav = dock.parentElement!
    const hero = rail.previousElementSibling as HTMLElement
    let travel = clamp(window.scrollY / rail.offsetTop)
    let exit = 0
    function dockBrand() {
      brand.style.removeProperty('transform')
      brand.style.removeProperty('--veil')
      brand.style.removeProperty('opacity')
      brand.style.removeProperty('filter')
      brand.style.removeProperty('visibility')
      nav.style.removeProperty('--dock')
      delete nav.dataset.lifted
      hero.style.removeProperty('--brand-focus')
    }
    let anchor: HTMLElement | undefined
    const schedule = () => {
      if (!raf) raf = requestAnimationFrame(draw)
    }
    const resize = new ResizeObserver(schedule)
    const observe = new MutationObserver(schedule)
    function draw() {
      raf = 0
      const { height: h, width: w, top } = frame.getBoundingClientRect()
      const railBox = rail.getBoundingClientRect()
      const pos = -railBox.top / h
      // 只抚平视觉进度，不接管滚轮。若停在两幕之间，让最近的一幕完整展开。
      const now = performance.now()
      if (lastPos !== pos) {
        moved = now
        lastPos = pos
      }
      const whole = Math.floor(pos)
      const segment = whole + clamp((pos - whole - 0.52) / 0.48)
      const scrolling = now - moved < 175
      const target = pos < 0 ? 0 : Math.min(chapters.length - 1, scrolling ? segment : Math.round(segment))
      const delta = target - phase
      const dt = Math.min(now - previous, 50)
      const velocity = 1 - Math.exp(-dt / (scrolling ? 53 : 82))
      phase = reduced || !previous || Math.abs(delta) < 0.001 ? target : phase + delta * velocity
      previous = now
      if (phase !== target || (scrolling && target % 1 !== 0)) schedule()
      const current = Math.round(phase)
      select(current)
      // 对离散滚轮输入做短暂平滑；快速划过首屏时也给出发和回程留出可见的运动时间。
      const destination = clamp(window.scrollY / rail.offsetTop)
      const remaining = destination - travel
      if (reduced || pos > 0.65 || Math.abs(remaining) < 0.0005) travel = destination
      else {
        const distance = Math.min(Math.abs(remaining) * (1 - Math.exp(-dt / 83)), dt / 1800)
        travel += Math.sign(remaining) * distance
        schedule()
      }
      // 只有 Trace 工作台滑出、评测框架列表开始上移，才反向展开标志。
      const exitTarget = clamp((1 - railBox.bottom / h) / 0.79)
      if (reduced || pos < chapters.length - 1 || railBox.bottom < -0.25 * h || Math.abs(exitTarget - exit) < 0.001) exit = exitTarget
      else {
        exit += Math.sign(exitTarget - exit) * Math.min(Math.abs(exitTarget - exit) * velocity, dt / 1220)
        schedule()
      }
      const out = ease(travel / 0.47)
      const back = ease((exit - 0.4) / 0.6)
      const lift = reduced ? Number(pos >= -0.07 && exit < 0.4) : out * (1 - back)
      const opening = travel < 1 || pos < 0
      const fold = reduced ? 0 : opening ? ease((1 - travel) / 0.27) : ease(Math.abs(phase - current) * 2)
      const logo = reduced ? 0 : Math.max(1 - ease((travel - 0.54) / 0.19), ease((exit - 0.15) / 0.25))
      const release = reduced ? 0 : ease(exit / 0.24)
      const brandY = h * (exit > 0 ? 0.32 : mix(0.505, 0.56, logo))

      // 整组标志向同一个球心收束，演示期间保持收起，右侧菜单持续占满导航。
      if (lift > 0) {
        const room = 1 - ease((lift - 0.075) / 0.37)
        nav.style.setProperty('--dock', String(room))
        nav.dataset.lifted = String(room < 0.25)
        brand.style.visibility = logo === 0 ? 'hidden' : ''
        if (logo > 0) {
          const slot = dock.getBoundingClientRect()
          const sx = slot.left + brand.offsetWidth / 2
          const sy = slot.top + slot.height / 2
          const scale = 1 + Math.min(0.96, (w - 252) / 192) * lift
          const bend = Math.sin(Math.PI * lift)
          const dx = w < 700 ? (w / 2 - sx) * lift : (w / 2 - sx) * lift ** 2.25 - Math.min(w * 0.09, sx - 178) * bend
          const dy = (brandY - sy) * (1 - (1 - lift) ** 1.8)
          const tilt = bend * (back > 0 ? 3 : -4)
          brand.style.transform = `translate3d(${dx}px,${dy}px,0) rotate(${tilt}deg) scale(${scale * mix(0.14, 1, logo)}, ${scale * mix(0.65, 1, logo)})`
          brand.style.opacity = String(ease(logo / 0.75))
          brand.style.filter = `blur(${(1 - logo) ** 2 * 13}px)`
          brand.style.setProperty('--veil', String(bend))
        }
        hero.style.setProperty('--brand-focus', String(ease(lift / 0.45)))
      } else dockBrand()
      const stable = fold < 0.015 && pos > -0.07 && exit === 0
      settle(stable)
      frame.style.setProperty('--fold', String(fold))
      frame.style.setProperty('--mark', String(logo))
      frame.dataset.moving = String(!stable)
      const node = host.current
      if (node?.shadowRoot && node.shadowRoot !== root) {
        root = node.shadowRoot
        observe.observe(root, {
          childList: true,
          subtree: true,
          attributes: true,
          attributeFilter: ['class', 'data-tab', 'data-active', 'open'],
        })
        root.addEventListener('scroll', schedule, true)
      }
      const pane = root?.querySelector('.scene-pane[data-active=true]')
      const targetPanel = pane?.querySelector('.rs-shade,.edit-shade') ?? pane
      const seat = Array.from(targetPanel?.querySelectorAll<HTMLElement>('[data-orb-seat]') ?? []).find((el) => el.offsetWidth)
      const rect = seat?.getBoundingClientRect(),
        box = node?.getBoundingClientRect()
      const thread = seat?.closest('.scene-thread')
      const clip = thread?.clientHeight ? thread.getBoundingClientRect() : (seat?.closest('.scroll')?.getBoundingClientRect() ?? box)
      const hidden = !rect?.width || !box || !clip || rect.top < clip.top - 1 || rect.bottom > clip.bottom + 1
      // 座位在缩放后的窗口内，先反解回原始布局坐标；光球自身始终在窗口外。
      const scale = 1 - fold * 0.78
      let x = w / 2,
        y = h * 0.52,
        size = 0
      if (rect && box && !hidden) {
        x = (rect.x + rect.width / 2 - box.x) / scale + (w - box.width / scale) / 2
        y = (rect.y + rect.height / 2 - box.y) / scale + node!.parentElement!.offsetTop
        size = rect.width / scale
      }
      // 退场时舞台随页面上移，需要从视口坐标反算球心。球与字标全程共用同一个中心点。
      const gather = Math.max(fold, release)
      const centerY = opening || exit > 0 ? brandY - top : h * 0.505
      const diameter = mix(size, mix(Math.min(188, w * 0.39), 130, logo), gather)
      const cx = mix(x, w / 2, gather)
      const cy = mix(y, centerY, gather) - Math.sin(gather * Math.PI) * h * 0.07
      signal.style.opacity = String(hidden ? gather : 1)
      signal.style.transform = `translate3d(${cx}px,${cy}px,0) scale(${diameter / 192})`
      signal.style.setProperty('--arrival', String(gather * ease((lift - 0.55) / 0.45)))
      signal.style.setProperty('--logo', String(logo))
      if (anchor !== seat) {
        if (anchor) resize.unobserve(anchor)
        anchor = seat
        if (seat) resize.observe(seat)
      }
      if (node) resize.observe(node)
    }
    observe.observe(frame.querySelector('.story-window')!, { childList: true })
    resize.observe(frame)
    resize.observe(rail)
    draw()
    window.addEventListener('scroll', schedule, { passive: true })
    window.addEventListener('resize', schedule)
    return () => {
      dockBrand()
      window.removeEventListener('scroll', schedule)
      window.removeEventListener('resize', schedule)
      root?.removeEventListener('scroll', schedule, true)
      resize.disconnect()
      observe.disconnect()
      cancelAnimationFrame(raf)
    }
  }, [reduced])
  return (
    <div className="studio-story" ref={story} style={{ height: `${100 * chapters.length + 52}svh` }}>
      {chapters.map((c, i) => (
        <section className="chapter-anchor" aria-label={c.name} key={c.id} id={c.id} style={{ top: `${i * 100}svh` }} />
      ))}
      <div className="studio-frame" ref={stage} style={{ '--accent': chapter.color } as CSSProperties}>
        <div className="story-light" />
        <div className="story-dots dot-grid" />
        <div className="story-heading" key={chapter.id}>
          <div>
            <div className="story-kicker">
              <b>0{index + 1}</b>
              {chapter.name}
            </div>
            <h2>
              {chapter.title}
              <em>{chapter.accent}</em>
            </h2>
          </div>
          <p>{chapter.copy}</p>
        </div>
        <div className="story-window" inert={!ready} onPointerDownCapture={() => change(step)} onKeyDownCapture={() => change(step)}>
          <Suspense>
            <Stage {...{ host, index, progress, jump, selectedRun, inspect }} active={ready && visible} advance={(n) => change(n)} />
          </Suspense>
        </div>
        <div className="story-controls" inert={!ready}>
          <button
            className="story-toggle"
            aria-label={ended ? '重新演示' : paused ? '继续演示' : '暂停演示'}
            onClick={() => (ended ? change(0, false, true) : change(step, !paused))}
          >
            {ended ? <RotateCcw /> : paused ? <Play /> : <Pause />}
          </button>
          <div className="story-steps">
            {chapter.steps.map((label, i) => (
              <button
                key={label}
                aria-label={label}
                aria-current={i === step ? 'step' : undefined}
                data-past={i < step}
                onClick={() => change(i)}
              >
                <i />
                <span>{label}</span>
              </button>
            ))}
          </div>
          <button className="story-next" onClick={() => jump(index + 1)}>
            {chapters[index + 1]?.name ?? '开始使用'}
            <ArrowDown />
          </button>
        </div>
        <div ref={orb} className="story-signal">
          <EnergyOrb state={index === 3 && step < 5 ? 'trace' : (states[step] ?? 'waiting')} live={!reduced && visible} />
        </div>
      </div>
    </div>
  )
}
