import clsx from 'clsx'
import type { ReactNode } from 'react'
import { Reveal } from './Reveal'

/** 区块标题：小标签 + 大标题 + 说明 */
export function SectionHeading({
  eyebrow,
  title,
  desc,
  align = 'left',
  dark = false,
  dot = 'bg-brand',
}: {
  eyebrow: string
  title: ReactNode
  desc?: ReactNode
  align?: 'left' | 'center'
  dark?: boolean
  dot?: string
}) {
  return (
    <Reveal className={clsx('max-w-3xl', align === 'center' && 'mx-auto text-center')}>
      <span
        className={clsx(
          'inline-flex items-center gap-2 rounded-full px-3 py-1 text-xs font-semibold uppercase tracking-[.16em]',
          dark ? 'bg-white/10 text-white/80' : 'bg-ink/[.06] text-ink/70',
        )}
      >
        <span className={clsx('h-1.5 w-1.5 rounded-full', dot)} />
        {eyebrow}
      </span>
      <h2
        className={clsx(
          'isolate mt-5 font-display text-[clamp(32px,4.6vw,60px)] font-bold leading-[1.05] tracking-[-0.02em] text-balance',
          dark ? 'text-white' : 'text-ink',
        )}
      >
        {title}
      </h2>
      {desc && <p className={clsx('mt-5 text-lg leading-relaxed text-pretty', dark ? 'text-white/65' : 'text-muted')}>{desc}</p>}
    </Reveal>
  )
}
