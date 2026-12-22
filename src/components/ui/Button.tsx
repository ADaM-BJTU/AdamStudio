import clsx from 'clsx'
import { ArrowUpRight } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'

type Variant = 'dark' | 'light' | 'brand' | 'ghost'

const styles: Record<Variant, string> = {
  dark: 'bg-ink text-paper hover:bg-ink-soft shadow-[0_10px_30px_-12px_rgba(23,24,27,.6)]',
  light: 'bg-white text-ink ring-1 ring-ink/10 hover:ring-ink/25',
  brand: 'bg-brand text-white hover:bg-brand-deep shadow-[0_12px_30px_-10px_rgba(243,75,38,.7)]',
  ghost: 'text-ink hover:bg-ink/5',
}

/** 圆角胶囊按钮；to 以 http 开头时渲染为外链。 */
export function Button({
  to,
  children,
  variant = 'dark',
  arrow = true,
  className,
  size = 'md',
}: {
  to: string
  children: ReactNode
  variant?: Variant
  arrow?: boolean
  className?: string
  size?: 'md' | 'lg'
}) {
  const cls = clsx(
    'group inline-flex items-center gap-2 rounded-full font-medium transition-all duration-300 active:scale-[.97]',
    size === 'lg' ? 'h-13 px-7 text-[15px]' : 'h-10 px-5 text-sm',
    styles[variant],
    className,
  )
  const inner = (
    <>
      {children}
      {arrow && (
        <span className="relative grid h-5 w-5 place-items-center overflow-hidden">
          <ArrowUpRight className="h-4 w-4 transition-transform duration-300 group-hover:-translate-y-5 group-hover:translate-x-5" />
          <ArrowUpRight className="absolute h-4 w-4 -translate-x-5 translate-y-5 transition-transform duration-300 group-hover:translate-x-0 group-hover:translate-y-0" />
        </span>
      )}
    </>
  )
  if (/^(https?:|mailto:)/.test(to))
    return (
      <a href={to} target="_blank" rel="noreferrer" className={cls}>
        {inner}
      </a>
    )
  return (
    <Link to={to} className={cls}>
      {inner}
    </Link>
  )
}
