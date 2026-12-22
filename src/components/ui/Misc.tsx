import clsx from 'clsx'
import { Check, Copy } from 'lucide-react'
import { useState } from 'react'

export function GithubIcon({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" className={className} aria-hidden>
      <path d="M12 .5a11.5 11.5 0 0 0-3.64 22.41c.58.1.79-.25.79-.56v-2c-3.2.7-3.88-1.37-3.88-1.37-.53-1.33-1.28-1.69-1.28-1.69-1.05-.71.08-.7.08-.7 1.16.08 1.77 1.19 1.77 1.19 1.03 1.77 2.7 1.26 3.36.96.1-.75.4-1.26.73-1.55-2.55-.29-5.24-1.28-5.24-5.68 0-1.26.45-2.28 1.19-3.09-.12-.29-.52-1.46.11-3.05 0 0 .97-.31 3.17 1.18a10.9 10.9 0 0 1 5.77 0c2.2-1.49 3.17-1.18 3.17-1.18.63 1.59.23 2.76.11 3.05.74.81 1.19 1.83 1.19 3.09 0 4.41-2.69 5.38-5.26 5.67.41.36.78 1.06.78 2.14v3.17c0 .31.21.67.8.56A11.5 11.5 0 0 0 12 .5Z" />
    </svg>
  )
}

export function CopyButton({ text, className, dark = false }: { text: string; className?: string; dark?: boolean }) {
  const [done, setDone] = useState(false)
  return (
    <button
      type="button"
      onClick={() => {
        navigator.clipboard?.writeText(text)
        setDone(true)
        window.setTimeout(() => setDone(false), 1600)
      }}
      className={clsx(
        'inline-flex h-8 items-center gap-1.5 rounded-full px-3 text-xs font-medium transition-colors',
        dark ? 'bg-white/10 text-white/80 hover:bg-white/20' : 'bg-ink/5 text-ink/70 hover:bg-ink/10',
        className,
      )}
    >
      {done ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
      {done ? '已复制' : '复制'}
    </button>
  )
}

/** 图表角落的「示例数据」提醒，report.ts 里 SAMPLE_DATA=false 后自动隐藏 */
export function SampleBadge({ show }: { show: boolean }) {
  if (!show) return null
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-sun/30 px-2.5 py-0.5 text-[11px] font-semibold text-ink/70 ring-1 ring-sun/60">
      示例数据
    </span>
  )
}

/** 正文里的「待补充」高亮，方便全局搜索 <Todo */
export function Todo({ children }: { children: React.ReactNode }) {
  return (
    <mark className="rounded-md bg-sun/35 px-1.5 py-0.5 text-[0.92em] text-ink/80 decoration-clone">待补充：{children}</mark>
  )
}
