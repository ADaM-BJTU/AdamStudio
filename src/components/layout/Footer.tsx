import { Link } from 'react-router-dom'
import { site } from '../../data/site'
import { ArrowDownToLine } from 'lucide-react'
import { asset } from '../../lib/asset'

const cols = [
  {
    title: '产品',
    links: [
      { label: '环境编辑器', to: '/#editor' },
      { label: 'Benchmark 接入', to: '/#benchmarks' },
      { label: 'Trace 管理中心', to: '/#traces' },
      { label: '评测中心', to: '/#evaluations' },
      { label: '快速开始', to: '/#quickstart' },
    ],
  },
  {
    title: '研究',
    links: [
      { label: '技术报告', to: '/report' },
      { label: '困难分支设计', to: '/report#design' },
      { label: '实验结果', to: '/report#results' },
      { label: '引用', to: '/report#cite' },
    ],
  },
  {
    title: '动手体验',
    links: [
      { label: '使用说明', to: '/docs/zh/start' },
      { label: '接入 Inbox', to: '/docs/zh/inbox' },
      { label: '编辑 TodoList', to: '/#editor' },
      { label: '回放 Trace', to: '/#traces' },
    ],
  },
]

export function Footer() {
  return (
    <footer className="relative mt-10 overflow-hidden bg-ink text-white">
      <div className="wrap relative z-10 grid gap-12 pt-20 pb-10 md:grid-cols-[1.4fr_repeat(3,1fr)]">
        <div>
          <div className="flex items-center gap-3">
            <span className="grid h-11 w-11 place-items-center rounded-2xl bg-paper">
              <img src={asset('adam-assistant.svg')} alt="" className="h-8 w-8" />
            </span>
            <span className="font-display text-2xl font-bold">Adam Studio</span>
          </div>
          <p className="mt-4 max-w-xs text-sm leading-relaxed text-white/55">{site.tagline}。面向智能体评测的环境编辑器与评测中心。</p>
          <a
            href={asset('Inbox.zip')}
            download
            className="mt-6 inline-flex items-center gap-2 rounded-full bg-white/10 px-4 py-2 text-sm text-white/80 transition hover:bg-white/20"
          >
            <ArrowDownToLine size={16} /> 下载 Inbox 题包
          </a>
        </div>
        {cols.map((c) => (
          <div key={c.title}>
            <div className="text-xs font-semibold uppercase tracking-[.18em] text-white/40">{c.title}</div>
            <ul className="mt-4 space-y-2.5">
              {c.links.map((l) => (
                <li key={l.label}>
                  <Link to={l.to} className="text-sm text-white/75 transition hover:text-lime">
                    {l.label}
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>

      <div className="wrap relative z-10 flex flex-col justify-between gap-2 border-t border-white/10 py-6 text-xs text-white/40 sm:flex-row">
        <span>© 2026 Adam Team. All rights reserved.</span>
        <span>Made with ♥ and a lot of trajectories.</span>
      </div>

      {/* 底部超大描边字 */}
      <div
        aria-hidden
        className="pointer-events-none select-none px-4 pb-10 pt-2 text-center font-display text-[clamp(80px,19vw,300px)] font-extrabold leading-[0.8] tracking-[-0.04em] text-transparent [-webkit-text-stroke:1px_rgba(255,255,255,.14)]"
      >
        Adam
      </div>
      <div aria-hidden className="absolute -bottom-40 left-1/2 h-80 w-[60%] -translate-x-1/2 rounded-full bg-brand/30 blur-[120px]" />
    </footer>
  )
}
