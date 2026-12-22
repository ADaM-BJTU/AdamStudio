/**
 * 左侧目录的背景装饰，没有业务功能，对读屏软件隐藏：
 * - SidebarScene：一张静态的 SVG 雪景（远山、树林、小屋），上面叠一块 canvas 画飘雪；
 * - SidebarCompanion：目录标题旁的"像素伙伴"，一个纯 SVG 的小按钮，点一下在睁眼和打盹两种样子之间切换，状态只在本地。
 * 两者都只在目录里使用（Explorer.tsx）。
 */
import { useEffect, useRef, useState } from 'react'

// 冬季配色改编自 Living Sidebar 的雪景。
// 远山、树林和小屋是静态 SVG，始终停在列表后面；动的只有雪。
/**
 * 雪景。
 * active 为 false 时不启动动画（目录收起或评测中心在前台时）；卸载或 active 变为 false 时取消 requestAnimationFrame。
 * 53 片雪花的初始位置、大小和下落速度由一个固定种子的随机数列生成，每次挂载都一样。
 * 绘制最多大约每秒 30 次（两次绘制之间至少隔 33 毫秒）；雪花从上往下落并轻微左右摆动，在画面的上下边缘更清晰，中段更淡。
 */
export function SidebarScene({ active }: { active: boolean }) {
  const snow = useRef<HTMLCanvasElement>(null)
  useEffect(() => {
    const canvas = snow.current!,
      ctx = canvas.getContext('2d')
    if (!ctx || !active) return
    // 固定种子的线性同余随机数：用来生成 53 片雪花的初始位置（x 在 320、y 在 940 的范围内）、半径和下落速度。
    let seed = 9844
    const random = () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296
    const flakes = Array.from({ length: 53 }, () => ({
      x: random() * 320,
      y: random() * 940,
      r: 0.55 + random() * 1.65,
      speed: 9 + random() * 27,
    }))
    let frame = 0,
      last = 0
    // 画一帧：先清空，再逐片画一个白色的圆。
    // y 随时间增大，超过 940 后从顶部（-20）重新落下。
    function paint(now: number) {
      frame = requestAnimationFrame(paint)
      // 节流：与上一次绘制间隔不到 33 毫秒就跳过这一帧。
      if (now - last < 33) return
      last = now
      const t = now / 1000
      ctx!.clearRect(0, 0, 320, 900)
      ctx!.fillStyle = '#fff'
      for (const f of flakes) {
        const y = ((f.y + t * f.speed) % 940) - 20
        ctx!.globalAlpha = 0.33 + 0.5 * Math.pow(Math.cos((y * Math.PI) / 900), 4)
        ctx!.beginPath()
        ctx!.arc(f.x + Math.sin(t * 0.74 + f.y) * 9, y, f.r, 0, 2 * Math.PI)
        ctx!.fill()
      }
    }
    frame = requestAnimationFrame(paint)
    return () => cancelAnimationFrame(frame)
  }, [active])
  return (
    <div className="sidebar-scene" aria-hidden="true">
      <svg viewBox="0 0 320 94" preserveAspectRatio="none">
        <path fill="#b1c0d4" d="M0 58 40 23l17 10L89 5l54 45 19-10 26 14 51-34 35 28 19-12 27 13v45H0z" />
        <path
          fill="#f9fbff"
          d="M0 58 40 23l17 10L89 5l54 45-36-19 7 9-19-12-6 5-7-9-21 18 3-7-12 5-12-9zM188 54l51-34 35 28-33-14-9 6-2-4z"
        />
        <path fill="#cad5e5" d="M0 43q66-5 123 20t197-24v55H0z" />
        {Array.from({ length: 37 }, (_, i) => (
          <path
            fill="#91a7bf"
            key={i}
            transform={`translate(${i * 9} ${60 + 8 * Math.sin(i / 7)}) scale(${0.44 + ((i * 7) % 11) / 16})`}
            d="M0-18-5-5h3l-5 8h3l-5 8H9L4 3h3L2-5h3z"
          />
        ))}
        <path fill="#f6f9ff" d="M0 61Q76 54 184 72T320 51v43H0z" />
        <path fill="#d3e1f0" d="M0 78Q108 93 234 64q49-9 86-1v31H0z" />
        <g transform="translate(230 41)">
          <path fill="#778897" d="M23 2h4v11h-4z" />
          <g className="chimney">
            <circle cx="25" cy="-2" r="2.6" fill="white" />
            <circle cx="28" cy="-8" r="3.2" fill="white" />
          </g>
          <path fill="#fffdf8" d="M3 12 11 3l9 9v12H3z" />
          <path fill="#9babc2" d="M20 12h13v12H20z" />
          <path fill="#e8714b" d="M0 12 10 1h15l11 12H19l-8-9-8 9z" />
          <path fill="#fff" d="M0 10 10 0h15l9 9H19l-8-7-9 9z" />
          <path fill="#ffc879" d="M7 14h8v8H7z" />
          <path fill="#ffdc98" d="M23 15h6v6h-6z" />
        </g>
        <path fill="#e8f0fa" d="M0 92Q54 71 150 78t170-9v25H0z" />
      </svg>
      <canvas ref={snow} width={320} height={900} />
    </div>
  )
}

/**
 * 像素伙伴。
 * awake 为 false 是打盹的样子（闭着的眼睛，旁边三条 z 表示睡着）；点一下睁开眼睛并出现一颗心，再点一下回去。
 * 只是装饰，不读写任何数据。
 */
export function SidebarCompanion() {
  const [awake, toggle] = useState(false)
  return (
    <button
      className="pixel-pet"
      title={awake ? '让像素伙伴打个盹' : '叫醒像素伙伴'}
      aria-pressed={awake}
      onClick={() => toggle(!awake)}
    >
      <svg viewBox="0 0 34 34" aria-hidden="true" shapeRendering="crispEdges">
        <path fill="#f593a3" d="M9 11h14v3h4v4h3v10h-4v3h-4v-3h-9v3H9v-3H5v-4H2v-4h3v-5h4z" />
        <path fill="#ce657c" d="M9 9h5v5H9zm10 0h5v5h-5zM7 24h19v3H7z" />
        <path fill="#ffb6c1" d="M8 14h16v9H8z" />
        {awake ? (
          <path d="M11 16h3v4h-3zm8 0h3v4h-3z" fill="#593548" />
        ) : (
          <path d="M10 17v3h3v-3m6 0v3h3v-3" fill="none" stroke="#774258" strokeWidth="1.5" />
        )}
        <path fill="#d97491" d="M14 21h5v3h-5z" />
      </svg>
      <svg className="pet-mark" viewBox="0 0 24 24" aria-hidden="true">
        {awake ? (
          <path fill="#f45535" d="M12 21 3 12C-3 4 7-1 12 6c5-7 15-2 9 6z" />
        ) : (
          <path fill="none" stroke="currentColor" strokeWidth="1.7" d="M2 16h5l-5 5h5m1-11h6l-6 6h6m0-14h8l-8 8h8" />
        )}
      </svg>
    </button>
  )
}
