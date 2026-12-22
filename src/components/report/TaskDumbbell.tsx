import clsx from 'clsx'
import { motion } from 'motion/react'
import { useState } from 'react'
import { SAMPLE_DATA, tasks } from '../../data/report'
import { SampleBadge } from '../ui/Misc'

type Filter = 'all' | 'difference' | 'control'

/** 每道题两条轨道：原题 / 编辑后；灰点 = Baseline，彩点 = 最好的 RSI 方法 */
export function TaskDumbbell() {
  const [f, setF] = useState<Filter>('all')
  const rows = tasks.filter((t) => f === 'all' || t.group === f)

  return (
    <div className="rounded-[28px] bg-white p-5 ring-1 ring-ink/[.07] sm:p-7">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex gap-1.5">
          {(
            [
              ['all', '全部'],
              ['difference', '差异组'],
              ['control', '对照组'],
            ] as [Filter, string][]
          ).map(([k, l]) => (
            <button key={k} onClick={() => setF(k)} className={clsx('relative rounded-full px-3.5 py-1.5 text-sm font-medium', f === k ? 'text-white' : 'text-ink/60 hover:text-ink')}>
              {f === k && <motion.span layoutId="dumbbell-f" className="absolute inset-0 rounded-full bg-ink" />}
              <span className="relative">{l}</span>
            </button>
          ))}
        </div>
        <div className="flex items-center gap-4 text-xs text-ink/55">
          <span className="flex items-center gap-1.5">
            <span className="h-3 w-3 rounded-full bg-[#b9b3aa]" /> Baseline
          </span>
          <span className="flex items-center gap-1.5">
            <span className="h-3 w-3 rounded-full bg-grape" /> Best RSI
          </span>
          <SampleBadge show={SAMPLE_DATA} />
        </div>
      </div>

      <div className="mt-6 divide-y divide-ink/[.06]">
        {rows.map((t) => (
          <motion.div layout key={t.id} initial={{ opacity: 0 }} animate={{ opacity: 1 }} className="grid gap-3 py-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1.6fr)] md:items-center md:gap-6">
            <div>
              <div className="flex items-center gap-2">
                <span className="truncate font-mono text-[13px] font-semibold">{t.id}</span>
                <span className={clsx('shrink-0 rounded-full px-2 py-0.5 text-[10px] font-semibold', t.group === 'difference' ? 'bg-brand/10 text-brand' : 'bg-sky/20 text-[#1a7fc2]')}>
                  {t.group === 'difference' ? '差异组' : '对照组'}
                </span>
              </div>
              <div className="mt-0.5 text-[13px] text-ink/55">{t.title}</div>
            </div>
            <div className="space-y-2">
              <Track label="原题" base={t.original.base} rsi={t.original.rsi} />
              <Track label="编辑后" base={t.edited.base} rsi={t.edited.rsi} />
            </div>
          </motion.div>
        ))}
      </div>
    </div>
  )
}

function Track({ label, base, rsi }: { label: string; base: number; rsi: number }) {
  const d = rsi - base
  const lo = Math.min(base, rsi)
  const hi = Math.max(base, rsi)
  const good = d > 0
  return (
    <div className="flex items-center gap-3">
      <span className="w-12 shrink-0 text-xs text-ink/45">{label}</span>
      <div className="relative h-6 flex-1">
        <div className="absolute inset-x-0 top-1/2 h-px -translate-y-1/2 bg-ink/10" />
        <motion.div
          className={clsx('absolute top-1/2 h-1.5 -translate-y-1/2 rounded-full', good ? 'bg-mint' : 'bg-brand')}
          initial={{ left: '0%', width: '0%' }}
          whileInView={{ left: `${lo}%`, width: `${hi - lo}%` }}
          viewport={{ once: true }}
          transition={{ type: 'spring', stiffness: 90, damping: 18 }}
        />
        <Dot v={base} className="bg-[#b9b3aa]" />
        <Dot v={rsi} className="bg-grape" />
      </div>
      <span className={clsx('w-12 shrink-0 text-right font-mono text-xs font-semibold', good ? 'text-[#0f8a63]' : d < 0 ? 'text-brand' : 'text-ink/50')}>
        {d > 0 ? '+' : ''}
        {d}
      </span>
    </div>
  )
}

function Dot({ v, className }: { v: number; className: string }) {
  return (
    <motion.span
      className={clsx('absolute top-1/2 h-3.5 w-3.5 -translate-x-1/2 -translate-y-1/2 rounded-full ring-2 ring-white', className)}
      initial={{ left: '0%' }}
      whileInView={{ left: `${v}%` }}
      viewport={{ once: true }}
      transition={{ type: 'spring', stiffness: 90, damping: 16 }}
    />
  )
}
