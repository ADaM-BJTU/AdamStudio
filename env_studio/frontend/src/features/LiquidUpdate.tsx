/** 液态更新按钮。蓝色从左端铺开，更新完成由服务端确认。 */
import { useEffect, useId } from 'react'
import { animate, motion, useMotionValue, useSpring, useTransform } from 'motion/react'

/** 用一对相切圆弧连接胶囊与取消键，取消时弹簧从当前轮廓返回。 */
function contour(left: number, end: number, radius: number, cx: number, r: number) {
  const a = left + radius, b = end - radius
  const arc = (size: number, sweep: number, x: number, y: number, large = 0) => `A${size} ${size} 0 ${large} ${sweep} ${x} ${y}`
  const start = `M${a + 36} ${-radius}H${b - 36}`
  const finish = `H${a + 36}C${a - 10} ${radius} ${a - 29} ${radius} ${a - 49} ${radius - 17}`
    + arc(radius, 1, a - 49, 17 - radius)
    + `C${a - 29} ${-radius} ${a - 10} ${-radius} ${a + 36} ${-radius}Z`
  const side = `C${b + 10} ${-radius} ${b + 29} ${-radius} ${b + 49} ${17 - radius}`
  const bottom = `C${b + 29} ${radius} ${b + 10} ${radius} ${b - 36} ${radius}`
  if (cx + r <= end) return start + side + arc(radius, 1, b + 49, radius - 17) + bottom + finish
  const f = 10
  const d = cx - b
  const x = ((radius + f) ** 2 - (r + f) ** 2 + d ** 2) / (2 * d)
  const y = Math.sqrt(Math.max(0, (radius + f) ** 2 - x * x))
  const ax = b + x * radius / (radius + f), ay = y * radius / (radius + f)
  const bx = cx + (x - d) * r / (r + f), by = y * r / (r + f)
  const upper = ax > b + 49 ? side + arc(radius, 1, ax, -ay) : `H${b}` + arc(radius, 1, ax, -ay)
  const lower = ax > b + 49 ? arc(radius, 1, b + 49, radius - 17) + bottom : arc(radius, 1, b, radius)
  return start + upper + arc(f, 0, bx, -by) + arc(r, 1, bx, by, +(bx < cx)) + arc(f, 0, ax, ay) + lower + finish
}

export function LiquidUpdate({ state, start, cancel }: {
  state: 'ready' | 'fetching' | 'applying' | 'done'; start: () => void; cancel: () => void
}) {
  const id = useId()
  const busy = state === 'fetching' || state === 'applying'
  const done = state === 'done'
  const open = useSpring(0, { stiffness: 150, damping: 15 })
  const completed = useSpring(done ? 1 : 0, { stiffness: 170, damping: 21 })
  useEffect(() => {
    open.set(state === 'fetching' ? 1 : 0)
    completed.set(done || state === 'applying' ? 1 : 0)
  }, [state, open, completed, done])
  // 例：下载用了六秒，蓝色铺到文字末端后停住，切换代码时也不从头再跑一遍。
  const width = useMotionValue(0)
  useEffect(() => {
    if (!busy) return
    width.set(0)
    const fill = animate(width, 415, { duration: 4.25, ease: 'linear' })
    return () => fill.stop()
  }, [busy, width])
  const front = useTransform(() => 80 + width.get() * .966)
  const inkStart = useTransform(() => width.get() - 88)
  const inkEnd = useTransform(() => width.get() + 40)
  const left = useTransform(() => 308.5 - 97 * open.get() - 12 * completed.get())
  const cx = useTransform(() => 571 + 96.5 * open.get())
  const shell = useTransform(() => contour(left.get(), 652.5 - 38.5 * open.get() + 12 * completed.get(),
    80.3, cx.get(), 14 + 66.5 * open.get()))
  return <div className="liquid-update" data-state={state}>
    <svg viewBox="180 380 600 200" aria-hidden="true">
      <defs>
        <motion.path id={id + '-shell'} d={shell} />
        <clipPath id={id + '-inside'}><use href={'#' + id + '-shell'}/></clipPath>
        <linearGradient id={id + '-edge'} gradientUnits="userSpaceOnUse" x1="0" y1="-80" x2="0" y2="80">
          <stop stopColor="#dadada"/>
          <stop offset=".5" stopColor="#a5a5a5"/>
          <stop offset="1" stopColor="#d0d0d0"/>
        </linearGradient>
        <linearGradient id={id + '-shine'} gradientUnits="userSpaceOnUse" x1="0" y1="-80" x2="0" y2="80">
          <stop stopColor="white"/>
          <stop offset=".45" stopColor="white" stopOpacity="0"/>
          <stop offset="1" stopColor="white" stopOpacity=".92"/>
        </linearGradient>
        <filter id={id + '-shadow'} x="-20%" y="-40%" width="140%" height="200%" colorInterpolationFilters="sRGB">
          <feGaussianBlur stdDeviation="13"/>
        </filter>
        <filter id={id + '-inset'} x="-20%" y="-45%" width="140%" height="190%" colorInterpolationFilters="sRGB">
          <feOffset dy="20" in="SourceAlpha"/>
          <feGaussianBlur stdDeviation="15"/>
          <feComposite in="SourceAlpha" operator="out"/>
        </filter>
        <filter id={id + '-wash'} filterUnits="userSpaceOnUse" x="-120" y="-200" width="700" height="400" colorInterpolationFilters="sRGB">
          <feGaussianBlur stdDeviation="36"/>
        </filter>
        <mask id={id + '-front'} maskUnits="userSpaceOnUse" x="-120" y="-200" width="700" height="400">
          <rect x="-120" y="-200" width="700" height="400" fill="#555"/>
          <motion.rect x="-80" y="-139" width={front} height="278" rx="120" fill="white" filter={`url(#${id}-soft)`}/>
        </mask>
        <filter id={id + '-soft'} x="-65%" y="-65%" width="230%" height="230%" colorInterpolationFilters="sRGB">
          <feGaussianBlur stdDeviation="5"/>
        </filter>
        <motion.linearGradient id={id + '-ink'} gradientUnits="userSpaceOnUse" x1={inkStart} x2={inkEnd}>
          <motion.stop animate={{ stopColor: busy ? '#0856cd' : '#096eee' }} transition={{ duration: busy ? .87 : .18 }}/>
          <stop stopColor="#096eee" offset=".5"/>
          <stop stopColor="#096eee" offset="1"/>
        </motion.linearGradient>
        <mask id={id + '-cut'} maskUnits="userSpaceOnUse" x="38" y="-40" width="82" height="80">
          <rect x="38" y="-40" width="82" height="80" fill="white"/>
          <path d={done ? "M65 1L74 10L93 -10" : "M79 -13 V13 M68 3.6 L79 13.6 90 3.6"} fill="none" stroke="black" strokeWidth="6.4" strokeLinecap="round" strokeLinejoin="round"/>
        </mask>
        <path id={id + '-letter-d'} strokeWidth="6.1" d="M219 15.2V-14 M218.9 5.2C218.9 -.8 215.6 -5.1 210.2 -5.1S201.2 -.8 201.2 5.2 204.7 15.5 210.2 15.5 218.9 11.2 218.9 5.2Z"/>
      </defs>

      <g transform="translate(0 480)">
        <use href={'#' + id + '-shell'} transform="translate(0 10)" filter={`url(#${id}-shadow)`} opacity=".04"/>
        <use href={'#' + id + '-shell'} fill="#f8f8f8"/>
        <use href={'#' + id + '-shell'} filter={`url(#${id}-inset)`} opacity=".036"/>
        <g clip-path={`url(#${id}-inside)`}>
          <use href={'#' + id + '-shell'} fill="none" stroke={`url(#${id}-shine)`} strokeWidth="10" filter={`url(#${id}-soft)`}/>
          <motion.g style={{ x: left }} mask={`url(#${id}-front)`} initial={false}
            animate={{ opacity: busy ? 1 : 0 }} transition={{ duration: busy ? .87 : .18, ease: 'easeInOut' }}>
            <motion.rect className="liquid-wave" y="-82" width={width} height="164" rx="80" fill="#6cd0fd" filter={`url(#${id}-wash)`}/>
          </motion.g>
          <use href={'#' + id + '-shell'} fill="none" stroke={`url(#${id}-shine)`} strokeWidth="3.5"/>
        </g>
        <use href={'#' + id + '-shell'} fill="none" stroke={`url(#${id}-edge)`} strokeWidth="1.05"/>

        <motion.g style={{ x: left }} fill={`url(#${id}-ink)`}>
          <circle cx="79" cy=".5" r="32.6" mask={`url(#${id}-cut)`}/>
          <g className="liquid-letters" fill="none" stroke={`url(#${id}-ink)`} strokeLinejoin="round" strokeLinecap="round" strokeWidth="6.5">
            <path d="M140.3 -13.7V4.6C140.3 11.6 144.6 15.5 151.3 15.5S162.3 11.6 162.3 4.6V-13.7"/>
            <path strokeWidth="6.1" d="M174.1 -4.7V23.7 M174.1 5.2C174.1 -.9 177.5 -5.1 182.9 -5.1S191.9 -.8 191.9 5.2 188.4 15.5 182.9 15.5 174.1 11.2 174.1 5.2Z"/>
            <use href={'#' + id + '-letter-d'}/>
            <path strokeWidth="5.8" d="M232 -1.8C233.5 -4.2 235.9 -5.2 239.3 -5.2 244.1 -5.2 246.2 -2.9 246.2 1.1V15.3 M246.2 4.6L238 4.9C232.6 5.2 229.9 7.1 229.9 10.5 229.9 13.9 232.1 15.8 236.3 15.8 241.4 15.8 246.2 12.6 246.2 8.6"/>
            <path d="M258.5 -10.6V10.1Q258.5 15.6 264.3 15.2"/>
            <path strokeWidth="5.2" d="M253.8 -4.9H264.2"/>
            <g className="suffix-e"><path strokeWidth="5.5" d="M289.2 12.3C287.7 14.6 285.3 15.7 281 15.7 275.2 15.7 271.8 11.9 271.8 5.4 271.8 -1.1 275.2 -5.4 280.9 -5.4 286.3 -5.4 289.8 -1.7 289.8 4.8H272"/></g>
            <g className="suffix-i"><path d="M273.9 -4.4V15.1 M273.9 -14V-13.7"/></g>
            <g className="suffix-n"><path d="M286 -4.4V15.1 M286 3.8C286 -1.5 289.5 -5.2 294.3 -5.2 299.2 -5.2 302.3 -2.3 302.3 3V15.1"/></g>
            <g className="suffix-g"><path strokeWidth="6.1" d="M330.2 -4.4V15.5C330.2 21.4 327.1 24.3 320.8 24.3 317 24.3 314.4 23.1 312.7 21.1 M330.2 4.7C330.2 -1.4 326.4 -5.3 321.1 -5.3S312.2 -1.5 312.2 4.7 315.8 14.6 321.1 14.6 330.2 10.9 330.2 4.7Z"/></g>
            <g className="suffix-done"><use href={'#' + id + '-letter-d'} x="98"/></g>
          </g>
        </motion.g>
        <motion.path style={{ x: cx, opacity: open, scale: open }} className="liquid-cross" d="M-16 -16L16 16 M-16 16L16 -16" fill="none" strokeLinecap="round" strokeWidth="10.3"/>
      </g>
    </svg>
    {state === 'fetching' && <button className="liquid-cancel" aria-label="取消更新" title="取消更新" onClick={cancel} />}
    {state === 'ready' && <button aria-label="确认更新" title="确认更新" onClick={start} />}
  </div>
}
