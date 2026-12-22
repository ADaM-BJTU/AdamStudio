import clsx from 'clsx'
import { motion } from 'motion/react'

const blobs = [
  { c: 'bg-coral/45', pos: '-top-40 -left-32 h-[520px] w-[520px]', a: { x: [0, 70, -10, 0], y: [0, 50, 90, 0] }, d: 20 },
  { c: 'bg-grape/30', pos: '-top-24 right-[-10%] h-[480px] w-[480px]', a: { x: [0, -60, 20, 0], y: [0, 80, 30, 0] }, d: 24 },
  { c: 'bg-lime/45', pos: 'top-[40%] left-[30%] h-[380px] w-[380px]', a: { x: [0, 80, -40, 0], y: [0, -40, 30, 0] }, d: 26 },
  { c: 'bg-sky/30', pos: 'bottom-[-10%] right-[15%] h-[420px] w-[420px]', a: { x: [0, -40, 50, 0], y: [0, -60, -10, 0] }, d: 22 },
]

/** 缓慢漂移的彩色光斑背景，父元素需要 relative + isolate。 */
export function Blobs({ className, dim = false }: { className?: string; dim?: boolean }) {
  return (
    <div aria-hidden className={clsx('pointer-events-none absolute inset-0 -z-10 overflow-hidden', dim && 'opacity-60', className)}>
      {blobs.map((b, i) => (
        <motion.div
          key={i}
          className={clsx('absolute rounded-full blur-[100px]', b.c, b.pos)}
          animate={{ ...b.a, scale: [1, 1.12, 0.94, 1] }}
          transition={{ duration: b.d, repeat: Infinity, ease: 'easeInOut' }}
        />
      ))}
    </div>
  )
}
