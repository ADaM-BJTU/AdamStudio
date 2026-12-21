import { useLayoutEffect, useRef, useState, type PointerEvent } from 'react'
import { Zap } from 'lucide-react'
import { thinkingSky } from './thinkingSky'

const radius = 15
const clamp = (n: number, max = 1) => Math.max(0, Math.min(n, max))
const ease = (p: number) => 1 - (1 - clamp(p)) ** 3

/** 整条轨道共用一组声波和音符，滑块只覆盖它经过的位置。 */
function music(ctx: CanvasRenderingContext2D, width: number, strength: number, beat: number, sky: number) {
  const tau = Math.PI * 2
  const pulse = (1 + Math.cos(beat * tau)) / 2
  const height = 2.5 + strength * 5 + pulse * 2.2
  const wave = (u: number, phase: number) => {
    const envelope = .35 + .65 * Math.sin(u / 39 - beat * 1.9) ** 2
    return height * envelope * Math.sin(u / 10 - beat * tau + phase)
  }
  ctx.save()
  ctx.beginPath(); ctx.roundRect(0, 8, width, 28, 14); ctx.clip()
  ctx.lineWidth = 1.4
  for (let i = 0; i < 2; i++) {
    ctx.globalAlpha = i ? .22 + strength * .2 : .7
    ctx.strokeStyle = sky > 0 ? (i ? '#fba2ff' : '#7bfaff') : '#fff'
    ctx.beginPath()
    for (let u = 0; u <= width; u += 2) ctx.lineTo(u, 22 + wave(u, i * 2.3))
    ctx.stroke()
  }
  // 音符沿波峰起伏。顶档加入成对的八分音符和随节拍亮起的星芒。
  const spacing = 96
  for (let u = (beat * 26) % spacing; u < width; u += spacing) {
    const y = 22 + wave(u, 0) * .54
    ctx.save()
    ctx.translate(u, y)
    ctx.globalAlpha = .76 + .24 * pulse
    ctx.fillStyle = '#fff'
    ctx.beginPath(); ctx.ellipse(-2, 4, 2.7, 1.9, -.4, 0, tau); ctx.fill()
    ctx.fillRect(-.8, -5, 1.5, 9)
    ctx.beginPath(); ctx.moveTo(-.8, -5); ctx.lineTo(5, -6.5); ctx.lineTo(5, -4); ctx.lineTo(-.8, -2.5); ctx.fill()
    if (strength > .6) {
      ctx.fillRect(3.5, -5, 1.5, 7.5)
      ctx.beginPath(); ctx.ellipse(2.4, 2.5, 2.7, 1.9, -.4, 0, tau); ctx.fill()
    }
    if (sky > 0) {
      const r = 1.6 + 2.8 * pulse
      ctx.translate(20, -y + 16)
      ctx.fillStyle = '#ffdaff'
      ctx.beginPath(); ctx.moveTo(0, -r * 1.4); ctx.lineTo(1, -1); ctx.lineTo(r, 0); ctx.lineTo(1, 1)
      ctx.lineTo(0, r * 1.4); ctx.lineTo(-1, 1); ctx.lineTo(-r, 0); ctx.lineTo(-1, -1); ctx.fill()
    }
    ctx.restore()
  }
  ctx.restore()
}

/** 位置用档位下标表示。例：三档时拖到 1.7，文字显示第三档，松手从 1.7 吸附到 2。 */
function track(canvas: HTMLCanvasElement, top: number, initial: number, label: (index: number) => void) {
  const ctx = canvas.getContext('2d')!
  const sky = thinkingSky(ctx)
  let width = 0, value = initial, live = initial, pressed = 0
  let age = 0, light = 0, beat = 0, last = 0, frame = 0
  let snap: { start: number; from: number; to: number } | undefined
  let press: typeof snap
  let drag: { id: number; offset: number } | undefined

  function paint() {
    if (width <= radius * 2) return
    const center = (index: number) => radius + (width - 2 * radius) * index / Math.max(1, top)
    const x = center(value)
    function dot(x: number, r: number, fill: string) {
      ctx.fillStyle = fill
      ctx.beginPath(); ctx.arc(x, 22, r, 0, Math.PI * 2); ctx.fill()
    }
    ctx.clearRect(-10, 0, width + 20, 44)
    ctx.save()
    ctx.beginPath(); ctx.roundRect(0, 8, width, 28, 14); ctx.clip()
    const fill = ctx.createLinearGradient(0, 0, width, 0)
    fill.addColorStop(0, '#44e6c6'); fill.addColorStop(1, '#197af3')
    ctx.fillStyle = fill
    ctx.fillRect(0, 8, width, 28)
    ctx.restore()
    const night = ease((light - 3) / 12)
    const strength = value / Math.max(1, top)
    // 原画像素横纵同缩放，宽面板只延长飞行路径，不拉扁小猫或滑块。
    function paintSky(foreground: boolean) {
      if (!night) return
      ctx.save()
      ctx.translate(0, 8); ctx.scale(28 / 52, 28 / 52); ctx.translate(-131, -456)
      sky(width * 52 / 28, age, night, foreground)
      ctx.restore()
    }
    paintSky(false)
    if (top) music(ctx, width, strength, beat, night)
    for (let i = 0; i <= top; i++) dot(center(i), 2.3, '#ffffffbf')
    paintSky(true)
    ctx.save()
    ctx.shadowColor = '#0c10164d'
    ctx.shadowOffsetY = canvas.height / 44
    ctx.shadowBlur = 3.5 * canvas.height / 44
    dot(x, radius + pressed * 1.5, '#fff')
    ctx.restore()
  }

  function draw() {
    const index = Math.round(value)
    if (live !== index) { live = index; label(index) }
    paint()
    if (!frame && top > 0) {
      if (!last) last = performance.now()
      frame = requestAnimationFrame(tick)
    }
  }
  function tick(now: number) {
    frame = 0
    const dt = Math.max(0, now - last) * .06
    last = now
    if (snap) {
      const p = (now - snap.start) / 142
      value = snap.from + (snap.to - snap.from) * ease(p)
      if (p >= 1) snap = undefined
    }
    if (press) {
      const p = (now - press.start) / 105
      pressed = press.from + (press.to - press.from) * ease(p)
      if (p >= 1) press = undefined
    }
    // 反向切换只改变星空亮度，完全退场之后下一次才从头起飞。
    beat += dt / 60 * (.65 + 2.35 * (value / top) ** 1.4)
    const highest = Math.round(value) === top
    light = clamp(light + (highest ? dt : -1.9 * dt), 15)
    age = light ? age + dt : 0
    draw()
  }
  const observer = new ResizeObserver(resize)
  function resize() {
    width = canvas.parentElement!.clientWidth
    const ratio = Math.max(2, window.devicePixelRatio)
    canvas.width = Math.round((width + 20) * ratio)
    canvas.height = Math.round(44 * ratio)
    ctx.setTransform(ratio, 0, 0, ratio, 10 * ratio, 0)
    draw()
  }
  resize()
  observer.observe(canvas.parentElement!)
  function moveTo(to: number) {
    if (drag || snap?.to === to) return
    snap = value === to ? undefined : { from: value, to, start: performance.now() }
    draw()
  }
  function hit(e: PointerEvent) {
    const bounds = e.currentTarget.getBoundingClientRect()
    return ((e.clientX - bounds.left) * width / bounds.width - radius) * top / (width - 2 * radius)
  }
  return {
    moveTo,
    down(e: PointerEvent) {
      if (!top || drag || !e.isPrimary || e.button !== 0) return
      const point = hit(e)
      const onThumb = Math.abs(point - value) * (width - 2 * radius) <= radius * top
      drag = { id: e.pointerId, offset: onThumb ? point - value : 0 }
      e.currentTarget.setPointerCapture(e.pointerId)
      snap = undefined
      press = { from: pressed, to: 1, start: performance.now() }
      value = clamp(point - drag.offset, top)
      draw()
    },
    move(e: PointerEvent) {
      if (drag?.id !== e.pointerId) return
      value = clamp(hit(e) - drag.offset, top)
      draw()
    },
    finish(e: PointerEvent) {
      if (drag?.id !== e.pointerId) return
      if (e.type === 'pointerup') value = clamp(hit(e) - drag.offset, top)
      drag = undefined
      press = { from: pressed, to: 0, start: performance.now() }
      const target = Math.round(value)
      moveTo(target)
      return target
    },
    dispose() { observer.disconnect(); cancelAnimationFrame(frame) },
  }
}

export function Thinking({ efforts, level, setLevel }: { efforts: string[]; level: number; setLevel: (n: number) => void }) {
  const top = efforts.length - 1
  const [live, setLive] = useState(level)
  const canvas = useRef<HTMLCanvasElement>(null)
  const rail = useRef<ReturnType<typeof track>>(undefined)
  useLayoutEffect(() => {
    const slider = track(canvas.current!, top, level, setLive)
    rail.current = slider
    return () => slider.dispose()
  }, [top])
  useLayoutEffect(() => rail.current?.moveTo(level), [level])
  function commit(next: number) {
    const target = clamp(next, top)
    rail.current?.moveTo(target)
    if (target !== level) setLevel(target)
  }
  function finish(e: PointerEvent) {
    const target = rail.current?.finish(e)
    if (target != null && target !== level) setLevel(target)
  }
  return <div className="thinking-config">
    <div className="thinking-head">思考强度<span className="intensity" data-top={top > 0 && live === top || undefined}>
      <b>{efforts[live]}</b><Zap />
    </span></div>
    <div className="charge" role="slider" aria-label="思考强度" aria-valuemin={0} aria-valuemax={top} aria-valuenow={live}
      aria-valuetext={efforts[live]} aria-disabled={!top} tabIndex={top ? 0 : -1}
      onPointerDown={e => rail.current?.down(e)} onPointerMove={e => rail.current?.move(e)}
      onPointerUp={finish} onPointerCancel={finish} onLostPointerCapture={finish}
      onKeyDown={e => {
        const keys: Record<string, number> = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1, PageDown: -1, PageUp: 1, Home: -top, End: top }
        if (Object.hasOwn(keys, e.key)) { e.preventDefault(); commit(level + keys[e.key]) }
      }}><canvas ref={canvas} aria-hidden="true" /></div>
    <div className="level-labels">{efforts.map((name, i) => <button key={name} aria-pressed={i === live} onClick={() => commit(i)}>{name}</button>)}</div>
  </div>
}
