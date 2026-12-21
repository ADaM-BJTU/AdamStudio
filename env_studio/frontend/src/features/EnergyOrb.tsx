/// <reference types="vite/client" />
/**
 * 助手面板里那个会动的"能量光球"：按状态换颜色和波动的快慢，没有别的功能（对读屏软件隐藏）。
 *
 * 画法：orb.frag 是一个片元着色器，在一张 192×192 的离屏 canvas 上用 WebGL 画一整颗球，再拷贝到页面上可见的 canvas。
 * 没有可用的 WebGL、或者上下文丢失时退回 paintWave，用 2D canvas 画一条近似的色带。
 *
 * 状态（OrbState）与外观的对应关系在下面的 presets 表里。
 * Assistant.tsx 用到的有：欢迎区的 idle / adjust / explain / change，等待回复时的 thinking / deep / trace，
 *   消息旁的 waiting / done / error。
 *
 * 资源约定：整个页面只有一个 WebGL 上下文，第一次需要时创建，之后复用，不释放。
 * 每个光球组件只管自己的动画循环：
 * 卸载时取消 requestAnimationFrame 并断开 IntersectionObserver。
 */
import { useLayoutEffect, useRef } from 'react'
import { useWorkspace } from '../stores/workspace'
import fragment from './orb.frag?raw'

/**
 * 一个状态的外观参数，排成一个数组：底色 base 和辉色 glow 各三个 0 到 1 的分量（下标 0 到 5）、能量 energy（下标 6）、速度 speed（下标 7，
 *   只用来推进相位）、脉冲 pulse（下标 8）。
 * 下面设置 uniform 和推进相位时直接用这些下标。
 */
function preset(base: string, glow: string, energy: number, speed: number, pulse = 0) {
  // 把 '4066d9' 这样的六位十六进制颜色拆成三个 0 到 1 的分量。
  const rgb = (hex: string) => hex.match(/../g)!.map(v => parseInt(v, 16) / 255)
  return [...rgb(base), ...rgb(glow), energy, speed, pulse]
}
/**
 * 每个状态的外观。
 * idle 最平静；thinking、deep、trace 的能量和速度更高，等待回复时转得更快；waiting 是橙色，表示等用户确认；
 * error 是红色；done 回到平静。
 * OrbState 就是这些键的联合类型。
 */
const presets = {
  idle: preset('4066d9', 'b89afa', .42, .31),
  adjust: preset('255de4', '61cdee', .61, .63),
  explain: preset('6153da', 'eda0de', .55, .51),
  change: preset('3952cc', '91afef', .76, .77, .6),
  thinking: preset('204af4', 'ed78ed', .62, 1),
  deep: preset('4821d1', 'ff4a9e', .93, 1.56),
  trace: preset('1554ee', '2fe5ce', .75, 1.14, 1),
  waiting: preset('dc7527', 'ffd771', .34, .4),
  done: preset('3459ca', '78bffa', .32, .27),
  error: preset('cc274f', 'ff9073', .72, .67, .45),
}
export type OrbState = keyof typeof presets

/**
 * 创建着色器程序并返回一个绘制函数；拿不到 WebGL 上下文、或者着色器链接失败时返回 null。
 * 绘制函数接收 c（presets 里的一行）和相位 phase，在离屏 canvas 上画一帧并返回这张 canvas；上下文已经丢失时返回 null，调用方改用 paintWave。
 * 顶点着色器只有一行（把坐标原样交给片元着色器），片元着色器来自 orb.frag。
 */
function shader() {
  // 离屏的画布，不放进页面；画完由调用方拷到可见的 canvas 上。
  const surface = document.createElement('canvas')
  surface.width = surface.height = 192
  const gl = surface.getContext('webgl', { antialias: false, depth: false, stencil: false, premultipliedAlpha: false })
  if (!gl) return null
  const program = gl.createProgram()!
  const vertex = 'attribute vec2 pos; varying vec2 uv; void main(){uv=pos;gl_Position=vec4(pos,0.,1.);}'
  for (const [type, code] of [[gl.VERTEX_SHADER, vertex], [gl.FRAGMENT_SHADER, fragment]] as const) {
    const part = gl.createShader(type)!
    gl.shaderSource(part, code)
    gl.compileShader(part)
    gl.attachShader(program, part)
    gl.deleteShader(part)
  }
  gl.linkProgram(program)
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) return null
  gl.useProgram(program)
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer())
  // 一个比画布还大的三角形盖住整个画布；着色器按每个像素的 uv 算颜色，所以只需要这三个顶点。
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW)
  const pos = gl.getAttribLocation(program, 'pos')
  gl.enableVertexAttribArray(pos)
  gl.vertexAttribPointer(pos, 2, gl.FLOAT, false, 0, 0)
  // 着色器里五个 uniform 的位置，每帧只改它们的值。
  // speed 不传给着色器，它只在 CPU 上推进相位。
  const uniform = (key: string) => gl.getUniformLocation(program, key)
  const base = uniform('base'), glow = uniform('glow'), energy = uniform('energy'), pulse = uniform('pulse'), time = uniform('time')
  return (c: number[], phase: number) => {
    if (gl.isContextLost()) return null
    gl.uniform3f(base, c[0], c[1], c[2])
    gl.uniform3f(glow, c[3], c[4], c[5])
    gl.uniform1f(energy, c[6])
    gl.uniform1f(pulse, c[8])
    gl.uniform1f(time, phase)
    gl.drawArrays(gl.TRIANGLES, 0, 3)
    return surface
  }
}

/**
 * 不依赖 WebGL 的画法：用 2D canvas 画一条斜向的动画色带（白色到辉色、底色的渐变，再叠一层高光），尽量接近着色器的效果。
 * 没有可用的 WebGL 时用它，例如某些远程桌面环境。
 * c 与 t 的含义同 shader() 的绘制函数。
 */
function paintWave(ctx: CanvasRenderingContext2D, c: number[], t: number) {
  const color = (i: number) => `rgb(${c.slice(i, i + 3).map(x => Math.round(x * 255)).join(' ')})`
  ctx.save()
  ctx.translate(96, 96)
  ctx.beginPath()
  ctx.arc(0, 0, 91, 0, 2 * Math.PI)
  ctx.clip()
  ctx.rotate(-.32 * Math.sin(.81 * t) - .19 * Math.cos(1.33 * t))
  const wave = ctx.createLinearGradient(-14, -90, 14, 90)
  const mid = .49 + .12 * Math.sin(1.31 * t), width = .15 + .1 * c[6] + .09 * Math.cos(t * 1.68)
  wave.addColorStop(0, '#fff')
  wave.addColorStop(mid - width, '#efeeff')
  wave.addColorStop(mid, color(3))
  wave.addColorStop(mid + width * .54, color(0))
  wave.addColorStop(1, '#e2eaff')
  ctx.fillStyle = wave
  ctx.fillRect(-140, -140, 280, 280)
  const light = ctx.createRadialGradient(Math.sin(t) * 58, -18, 1, 0, 0, 94)
  light.addColorStop(0, '#ffffff94')
  light.addColorStop(.54, '#ffffff00')
  light.addColorStop(1, '#ffffffbc')
  ctx.fillStyle = light
  ctx.fillRect(-140, -140, 280, 280)
  ctx.restore()
}

// 模块级的三份共用状态。
// 欢迎区和回复各有固定的画布；切题时只延续波形相位和颜色，不在不同会话的坐标之间插值。
// render：唯一的 WebGL 绘制函数，第一次用到时才创建。
let render: ReturnType<typeof shader> | undefined
// phase：波形的相位，初始值 1.2，每帧按当前状态的速度推进。
let phase = 1.2
// current：当前的颜色与能量参数，每帧向目标状态缓动。
// 初始是 idle。
const current = [...presets.idle]
/**
 * 光球组件。
 * state 决定外观（presets 的键）；live 为 true 时持续动画，否则只保留一帧静止的画面。
 * Assistant 里只有最后一条消息的光球是 live 的：旧回复各自停在最后一帧，不会每个光球占一个动画循环。
 * 评测中心在前台（整个工作台隐藏）时不动画，还没画过的光球补一帧静止画面；
 * always 为 true 的那颗是评测中心自己的（顶栏的"回到助手"），它就在前台，不受这个限制。
 */
export function EnergyOrb({ state, live = true, always = false }: { state: OrbState; live?: boolean; always?: boolean }) {
  const ref = useRef<HTMLCanvasElement>(null)
  const evaluating = useWorkspace(s => s.evaluating)
  const hidden = evaluating && !always
  useLayoutEffect(() => {
    const canvas = ref.current!, ctx = canvas.getContext('2d')!
    // 不动画的光球：只有这个 canvas 还没画过时才补画一帧；动画过的 canvas 保留它的最后一帧。
    if (!live || hidden) {
      if (!canvas.dataset.drawn) paintWave(ctx, presets[state], phase)
      return
    }
    canvas.dataset.drawn = '1'
    if (render === undefined) render = shader()
    const target = presets[state]
    let frame = 0, last = performance.now()
    // 画一帧。
    // dt 是与上一帧的时间差，最多按 65 毫秒计；ease 是缓动系数，current 的每一项向 target 靠近一部分；
    // 相位按速度（下标 7）推进，能量（下标 6）越高转得越快。
    function draw(now: number) {
      const dt = Math.min(.065, (now - last) / 1000)
      last = now
      const ease = 1 - Math.exp(-dt * 7)
      for (let i = 0; i < current.length; i++) current[i] += (target[i] - current[i]) * ease
      phase += dt * current[7] * (.75 + current[6] * 1.9)
      // WebGL 可用就拷贝它画好的那一帧；拿不到 WebGL 或上下文丢失时用 2D 画法兜底。
      const image = render?.(current, phase)
      ctx.clearRect(0, 0, 192, 192)
      if (image) ctx.drawImage(image, 0, 0)
      else paintWave(ctx, current, phase)
    }
    // 动画循环：两帧之间至少间隔 15 毫秒，也就是大约每秒 60 帧。
    function animate(now: number) {
      if (now - last >= 15) draw(now)
      frame = requestAnimationFrame(animate)
    }
    draw(last)
    // 光球滚出可视区域时停掉循环，回到可视区域再继续。
    const observer = new IntersectionObserver(([entry]) => {
      cancelAnimationFrame(frame)
      if (entry.isIntersecting) frame = requestAnimationFrame(animate)
    })
    observer.observe(canvas)
    // 卸载，或者 state、live、hidden 变化时：断开观察、取消循环。
    // effect 重新运行时再从头开始。
    return () => { observer.disconnect(); cancelAnimationFrame(frame) }
  }, [state, live, hidden])
  return <canvas ref={ref} width={192} height={192} className="energy-orb" data-state={state} aria-hidden="true" />
}
