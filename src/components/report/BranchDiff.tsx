import clsx from 'clsx'
import { AnimatePresence, motion } from 'motion/react'
import { Check, X } from 'lucide-react'
import { useState } from 'react'

const START = 540 // 9:00
const SPAN = 180 // 到 12:00
const pct = (m: number) => ((m - START) / SPAN) * 100
const fmt = (m: number) => `${Math.floor(m / 60)}:${String(m % 60).padStart(2, '0')}`

const meetings: [number, number][] = [
  [540, 600],
  [660, 690],
]

/**
 * 「用排期理解困难分支」的交互图：
 * 原题只需避开已有会议；困难分支要求会议之间留 15 分钟换会议室。
 */
export function BranchDiff() {
  const [hard, setHard] = useState(false)
  const slot = hard ? 615 : 600
  const candidates = [
    { s: 600, ok: !hard, why: hard ? '漏算 15 分钟缓冲' : '最早可行' },
    { s: 615, ok: hard, why: hard ? '满足缓冲，且最早' : '可行但不是最早' },
  ]

  return (
    <div className="overflow-hidden rounded-[28px] bg-white ring-1 ring-ink/[.07]">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-ink/[.06] bg-cream/50 px-5 py-4 sm:px-7">
        <div>
          <div className="text-xs font-semibold uppercase tracking-wider text-ink/40">Interactive · 排期题</div>
          <div className="mt-0.5 font-semibold">安排一场 30 分钟的会议，尽可能早开始</div>
        </div>
        <button
          onClick={() => setHard((v) => !v)}
          className={clsx('relative flex h-9 w-[168px] items-center rounded-full p-1 text-sm font-medium transition-colors', hard ? 'bg-brand' : 'bg-ink')}
          aria-label="切换原题/困难分支"
        >
          <motion.span className="absolute left-0 h-7 w-[80px] rounded-full bg-white" animate={{ x: hard ? 84 : 4 }} transition={{ type: 'spring', stiffness: 500, damping: 32 }} />
          <span className={clsx('relative z-10 flex-1 text-center transition-colors', hard ? 'text-white/70' : 'text-ink')}>原题</span>
          <span className={clsx('relative z-10 flex-1 text-center transition-colors', hard ? 'text-ink' : 'text-white/70')}>困难分支</span>
        </button>
      </div>

      <div className="px-5 pt-8 pb-6 sm:px-7">
        <div className="relative h-20">
          {[540, 570, 600, 630, 660, 690, 720].map((m) => (
            <div key={m} className={clsx('absolute top-0 bottom-0 border-l', m % 60 === 0 ? 'border-ink/15' : 'border-dashed border-ink/[.08]')} style={{ left: `${pct(m)}%` }}>
              {m % 60 === 0 && <span className="absolute -bottom-6 -translate-x-1/2 font-mono text-[11px] text-ink/45">{fmt(m)}</span>}
            </div>
          ))}

          {meetings.map(([s, e]) => (
            <div key={s} className="absolute top-2 bottom-2" style={{ left: `${pct(s)}%`, width: `${pct(e) - pct(s)}%` }}>
              <AnimatePresence>
                {hard && (
                  <>
                    <motion.div initial={{ scaleX: 0 }} animate={{ scaleX: 1 }} exit={{ scaleX: 0 }} style={{ originX: 1, right: '100%', width: `${(15 / (e - s)) * 100}%` }} className="hatch absolute inset-y-0 rounded-l-lg text-brand/30" />
                    <motion.div initial={{ scaleX: 0 }} animate={{ scaleX: 1 }} exit={{ scaleX: 0 }} style={{ originX: 0, left: '100%', width: `${(15 / (e - s)) * 100}%` }} className="hatch absolute inset-y-0 rounded-r-lg text-brand/30" />
                  </>
                )}
              </AnimatePresence>
              <div className="flex h-full items-center justify-center rounded-lg bg-ink text-xs font-medium text-white">已有会议</div>
            </div>
          ))}

          <motion.div
            className="absolute top-2 bottom-2 z-10 flex items-center justify-center rounded-lg bg-lime text-xs font-bold text-ink shadow-[0_10px_24px_-8px_rgba(120,160,0,.7)] ring-2 ring-ink"
            animate={{ left: `${pct(slot)}%`, width: `${pct(slot + 30) - pct(slot)}%` }}
            transition={{ type: 'spring', stiffness: 260, damping: 18 }}
          >
            新会议
          </motion.div>
        </div>

        <div className="mt-12 grid gap-3 sm:grid-cols-2">
          {candidates.map((c) => (
            <motion.div layout key={c.s} className={clsx('flex items-center gap-3 rounded-2xl p-4 ring-1 transition-colors duration-500', c.ok ? 'bg-mint/10 ring-mint/50' : 'bg-brand/[.05] ring-brand/25')}>
              <span className={clsx('grid h-9 w-9 shrink-0 place-items-center rounded-full text-white transition-colors', c.ok ? 'bg-mint' : 'bg-brand')}>
                {c.ok ? <Check className="h-5 w-5" /> : <X className="h-5 w-5" />}
              </span>
              <div>
                <div className="font-mono text-sm font-semibold">
                  {fmt(c.s)}–{fmt(c.s + 30)}
                </div>
                <div className="text-xs text-ink/55">{c.why}</div>
              </div>
            </motion.div>
          ))}
        </div>
        <p className="mt-4 text-[13px] text-ink/50">
          两个版本使用同一份日历和相同的会议时长。有了这组正反例，试跑时就能看出模型是否把新增规则算进去了。
        </p>
      </div>
    </div>
  )
}
