import clsx from 'clsx'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { ArrowRight, Sparkles } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Blobs } from '../ui/Blobs'
import { Button } from '../ui/Button'

const words = [
  { t: '环境', c: 'bg-brand text-white' },
  { t: '条件', c: 'bg-lime text-ink' },
  { t: '规则', c: 'bg-grape text-white' },
  { t: '数据', c: 'bg-sky text-ink' },
]

/** 彩色词块在同一格内弹入、翻出，标题的其余部分保持原位。 */
function RotatingWord() {
  const [i, setI] = useState(0)
  const reduced = useReducedMotion()
  useEffect(() => {
    if (reduced) return
    const id = window.setInterval(() => setI((v) => (v + 1) % words.length), 2300)
    return () => window.clearInterval(id)
  }, [reduced])
  return (
    <span className="relative inline-grid overflow-visible align-baseline">
      <AnimatePresence mode="popLayout" initial={false}>
        <motion.span
          key={i}
          initial={{ y: '70%', opacity: 0, rotate: -8, scale: 0.9 }}
          animate={{ y: 0, opacity: 1, rotate: -3, scale: 1 }}
          exit={{ y: '-70%', opacity: 0, rotate: 6, scale: 0.9 }}
          transition={{ type: 'spring', stiffness: 260, damping: 20 }}
          className={clsx('col-start-1 row-start-1 inline-block rounded-[0.22em] px-[0.16em] pb-[0.04em]', words[i].c)}
        >
          {words[i].t}
        </motion.span>
      </AnimatePresence>
    </span>
  )
}

const ease = [0.22, 1, 0.36, 1] as const

export function Hero() {
  return (
    <section className="relative isolate overflow-hidden pt-32 pb-16 sm:pt-40">
      <Blobs className="[mask-image:linear-gradient(black_72%,transparent)]" />
      <div className="dot-grid fade-mask absolute inset-0 -z-10" />
      <div className="wrap text-center">
        <motion.div initial={{ opacity: 0, y: 16 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.7, ease }}>
          <Link
            to="/report"
            className="group inline-flex items-center gap-2 rounded-full border border-ink/10 bg-white/70 py-1 pl-1 pr-3 text-sm shadow-sm backdrop-blur transition hover:border-ink/25"
          >
            <span className="inline-flex items-center gap-1.5 rounded-full bg-ink px-2.5 py-1 text-xs font-semibold text-white">
              <Sparkles className="h-3.5 w-3.5 text-lime" /> NEW
            </span>
            <span className="text-ink/80">技术报告：环境一改，RSI 就失效了</span>
            <ArrowRight className="h-3.5 w-3.5 transition-transform group-hover:translate-x-0.5" />
          </Link>
        </motion.div>
        <motion.h1
          initial={{ opacity: 0, y: 30 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.9, delay: 0.1, ease }}
          className="mx-auto mt-8 max-w-5xl font-display text-[clamp(36px,12.5vw,48px)] leading-[1.02] font-extrabold tracking-[-0.035em] sm:text-[clamp(48px,9vw,124px)]"
        >
          编辑
          <RotatingWord />，
          <br />
          看见
          <span className="relative inline-block">
            真实
            <svg
              viewBox="0 0 300 30"
              preserveAspectRatio="none"
              className="absolute -bottom-[0.06em] left-0 h-[0.22em] w-full text-brand"
              aria-hidden
            >
              <motion.path
                d="M4 20 C 60 6, 120 28, 180 14 S 270 8, 296 18"
                fill="none"
                stroke="currentColor"
                strokeWidth="9"
                strokeLinecap="round"
                initial={{ pathLength: 0 }}
                animate={{ pathLength: 1 }}
                transition={{ duration: 1.1, delay: 0.8, ease }}
              />
            </svg>
          </span>
          能力。
        </motion.h1>
        <motion.p
          initial={{ opacity: 0, y: 20 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.8, delay: 0.25, ease }}
          className="mx-auto mt-8 max-w-3xl text-lg leading-relaxed text-muted text-balance sm:text-xl"
        >
          <b className="font-semibold text-ink">Adam Studio</b> 是面向智能体评测的一站式工作台：接入任意
          Benchmark、编辑环境分支、提交原生评测，并在 Trace 中心追踪每一条轨迹。
        </motion.p>
        <motion.div
          initial={{ opacity: 0, y: 20 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.8, delay: 0.4, ease }}
          className="mt-10 flex flex-wrap items-center justify-center gap-3"
        >
          <Button to="/docs/zh/start" size="lg" variant="dark">
            开始使用
          </Button>
          <Button to="/report" size="lg" variant="light">
            阅读技术报告
          </Button>
        </motion.div>
      </div>
    </section>
  )
}
