import { animate, useInView, useMotionValue, useTransform, motion } from 'motion/react'
import { useEffect, useRef } from 'react'

/** 进入视口后从 0 数到 value */
export function CountUp({ value, suffix = '', duration = 1.6 }: { value: number; suffix?: string; duration?: number }) {
  const ref = useRef<HTMLSpanElement>(null)
  const inView = useInView(ref, { once: true, margin: '-40px' })
  const mv = useMotionValue(0)
  const text = useTransform(mv, (v) => `${Math.round(v)}${suffix}`)
  useEffect(() => {
    if (!inView) return
    const c = animate(mv, value, { duration, ease: [0.22, 1, 0.36, 1] })
    return () => c.stop()
  }, [inView, value, duration, mv])
  return <motion.span ref={ref}>{text}</motion.span>
}

/** 数值变化时平滑过渡（图表里用） */
export function AnimatedNumber({ value, decimals = 0, prefix = '' }: { value: number; decimals?: number; prefix?: string }) {
  const mv = useMotionValue(value)
  const text = useTransform(mv, (v) => `${prefix}${v.toFixed(decimals)}`)
  useEffect(() => {
    const c = animate(mv, value, { type: 'spring', stiffness: 120, damping: 20 })
    return () => c.stop()
  }, [value, mv])
  return <motion.span>{text}</motion.span>
}
