import clsx from 'clsx'
import { motion } from 'motion/react'
import { useEffect, useRef, useState } from 'react'
import { useInView } from 'motion/react'
import { methods, overall, SAMPLE_DATA } from '../../data/report'
import { AnimatedNumber } from '../ui/Count'
import { SampleBadge } from '../ui/Misc'

type Mode = 'original' | 'edited'
const Y_MAX = 80

/**
 * 核心图：各方法在「原题」与「环境编辑后」的通过率。
 * 切换时柱子弹性变化，虚线是 Baseline，柱子下方的徽章是相对 Baseline 的提升。
 */
export function RsiCollapseChart({ compact = false, autoplay = false, dark = false }: { compact?: boolean; autoplay?: boolean; dark?: boolean }) {
  const [mode, setMode] = useState<Mode>('original')
  const [auto, setAuto] = useState(autoplay)
  useEffect(() => {
    if (!auto) return
    const id = window.setInterval(() => setMode((m) => (m === 'original' ? 'edited' : 'original')), 3200)
    return () => window.clearInterval(id)
  }, [auto])

  const data = overall[mode]
  const base = data.base
  const h = compact ? 210 : 320
  const ref = useRef<HTMLDivElement>(null)
  const inView = useInView(ref, { once: true, margin: '-40px' })

  return (
    <div className={clsx(dark ? 'text-white' : 'text-ink')}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className={clsx('relative flex rounded-full p-1 text-sm font-medium', dark ? 'bg-white/10' : 'bg-ink/[.06]')}>
          {(
            [
              ['original', '原题'],
              ['edited', '环境编辑后'],
            ] as [Mode, string][]
          ).map(([k, l]) => (
            <button
              key={k}
              onClick={() => {
                setAuto(false)
                setMode(k)
              }}
              className={clsx('relative rounded-full px-4 py-1.5 transition-colors', mode === k ? 'text-white' : dark ? 'text-white/60' : 'text-ink/60')}
            >
              {mode === k && (
                <motion.span
                  layoutId={`rsi-mode-${compact ? 'c' : 'f'}`}
                  className={clsx('absolute inset-0 rounded-full', k === 'original' ? 'bg-ink' : 'bg-brand', dark && k === 'original' && 'bg-white/20')}
                  transition={{ type: 'spring', stiffness: 400, damping: 30 }}
                />
              )}
              <span className="relative">{l}</span>
            </button>
          ))}
        </div>
        <div className="flex items-center gap-2 text-xs">
          <SampleBadge show={SAMPLE_DATA} />
          <span className={dark ? 'text-white/50' : 'text-ink/45'}>pass rate (%)</span>
        </div>
      </div>

      <div ref={ref} className="relative mt-6" style={{ height: h }}>
        {/* gridlines */}
        {[0, 20, 40, 60, 80].map((g) => (
          <div key={g} className={clsx('absolute inset-x-0 border-t', dark ? 'border-white/[.07]' : 'border-ink/[.06]')} style={{ bottom: `${(g / Y_MAX) * 100}%` }}>
            {!compact && <span className={clsx('absolute -top-2.5 -left-1 -translate-x-full font-mono text-[10px]', dark ? 'text-white/35' : 'text-ink/35')}>{g}</span>}
          </div>
        ))}

        {/* baseline */}
        <motion.div
          className="absolute inset-x-0 z-0 border-t-2 border-dashed border-current opacity-40"
          animate={{ bottom: `${(base / Y_MAX) * 100}%` }}
          transition={{ type: 'spring', stiffness: 120, damping: 18 }}
        >
          <span className={clsx('absolute -top-2.5 right-0 rounded-full px-2 py-0.5 font-mono text-[10px] font-semibold leading-4', dark ? 'bg-ink text-white ring-1 ring-white/20' : 'bg-paper text-ink ring-1 ring-ink/15')}>
            baseline <AnimatedNumber value={base} />
          </span>
        </motion.div>

        <div className={clsx('absolute inset-y-0 left-0 z-10 flex items-end justify-around gap-2 pl-2', compact ? 'right-16' : 'right-24')}>
          {methods.map((m, i) => {
            const v = data[m.id]
            return (
              <div key={m.id} className="relative flex h-full flex-1 flex-col items-center justify-end">
                <motion.div
                  initial={{ height: 0 }}
                  animate={{ height: inView ? `${(v / Y_MAX) * 100}%` : 0 }}
                  transition={{ type: 'spring', stiffness: 110, damping: 16, delay: i * 0.05 }}
                  className="relative w-full rounded-t-[14px]"
                  style={{ maxWidth: compact ? 38 : 64, background: m.color }}
                >
                  <span className={clsx('absolute -top-8 left-1/2 -translate-x-1/2 rounded-md px-1.5 font-display font-bold leading-6', compact ? 'text-sm' : 'text-lg', dark ? 'bg-[#1d1e22]' : 'bg-white')}>
                    <AnimatedNumber value={v} />
                  </span>
                  {!m.baseline && <div className="absolute inset-x-0 top-0 h-1/3 rounded-t-[14px] bg-white/25" />}
                </motion.div>
              </div>
            )
          })}
        </div>
      </div>

      {/* labels + delta */}
      <div className={clsx('mt-3 flex justify-around gap-2 pl-2', compact ? 'pr-16' : 'pr-24')}>
        {methods.map((m) => {
          const d = data[m.id] - base
          return (
            <div key={m.id} className="flex flex-1 flex-col items-center gap-1.5 text-center">
              <span className={clsx('font-medium leading-tight', compact ? 'text-[11px]' : 'text-sm', dark ? 'text-white/80' : 'text-ink/80')}>{m.name}</span>
              {!m.baseline && (
                <motion.span
                  layout
                  className={clsx(
                    'rounded-full px-2 py-0.5 font-mono text-[11px] font-semibold transition-colors duration-500',
                    d >= 1 ? 'bg-mint/20 text-[#0f8a63]' : d <= -1 ? 'bg-brand/15 text-brand' : 'bg-ink/10 text-ink/60',
                    dark && d >= 1 && 'text-mint',
                    dark && d <= -1 && 'text-coral',
                  )}
                >
                  <AnimatedNumber value={d} prefix={d > 0 ? '+' : ''} />
                </motion.span>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
