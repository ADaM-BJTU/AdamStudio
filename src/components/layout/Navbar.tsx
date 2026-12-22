import clsx from 'clsx'
import { AnimatePresence, motion, useMotionValueEvent, useScroll } from 'motion/react'
import { Menu, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { navLinks, site } from '../../data/site'
import { asset } from '../../lib/asset'

export function Navbar() {
  const { scrollY } = useScroll()
  const [scrolled, setScrolled] = useState(false)
  const [hover, setHover] = useState<string | null>(null)
  const [open, setOpen] = useState(false)
  const { pathname } = useLocation()
  // 以页面上方的阅读线标出当前章节，深链接与手动滚动共用此状态。
  const [section, setSection] = useState('')
  useEffect(() => {
    if (pathname !== '/') return
    const blocks = [...document.querySelectorAll('main section[id]')]
    const update = () => {
      const active = blocks.find((el) => {
        const { top, bottom } = el.getBoundingClientRect()
        return top <= innerHeight * 0.24 && bottom > innerHeight * 0.24
      })
      setSection(active ? '/#' + active.id : '')
    }
    update()
    window.addEventListener('scroll', update, { passive: true })
    return () => window.removeEventListener('scroll', update)
  }, [pathname])
  useMotionValueEvent(scrollY, 'change', (v) => setScrolled(v > 24))

  return (
    <motion.header
      initial={{ y: -40, opacity: 0 }}
      animate={{ y: 0, opacity: 1 }}
      transition={{ duration: 0.7, ease: [0.22, 1, 0.36, 1] }}
      className="fixed inset-x-0 top-3 z-50 flex justify-center px-3 sm:top-4"
    >
      <nav
        className={clsx(
          'site-nav relative flex w-full whitespace-nowrap items-center gap-2 rounded-full border px-2.5 py-2 transition-all duration-500',
          scrolled
            ? 'max-w-[1032px] border-ink/10 bg-paper/75 shadow-[0_12px_40px_-18px_rgba(23,24,27,.35)] backdrop-blur-xl'
            : 'max-w-6xl border-transparent bg-transparent',
        )}
      >
        {/* 标记和字标始终共用同一个链接，外层只为导航布局保留当前位置。 */}
        <div className="brand-dock">
          <Link
            data-adam-origin
            to="/"
            onClick={(e) => {
              if (e.currentTarget.parentElement?.parentElement?.dataset.lifted === 'true') {
                e.preventDefault()
                document.getElementById('editor')?.scrollIntoView({ behavior: 'smooth' })
              }
            }}
            className="relative z-10 flex w-max items-center gap-2 pl-2 pr-3"
            aria-label={site.name}
          >
            <img src={asset('adam-assistant.svg')} alt="" width="28" height="28" />
            <img src={asset('adam-studio.svg')} alt={site.name} width="136" height="18" />
          </Link>
        </div>

        <ul className="nav-pages mx-auto hidden items-center justify-around lg:flex" onMouseLeave={() => setHover(null)}>
          {navLinks.map((l) => {
            const active = l.to === (pathname === '/' ? section : pathname)
            return (
              <li key={l.to} onMouseEnter={() => setHover(l.to)} className="relative">
                {hover === l.to && (
                  <motion.span
                    layoutId="nav-hover"
                    className="absolute inset-0 rounded-full bg-ink/[.06]"
                    transition={{ type: 'spring', stiffness: 400, damping: 32 }}
                  />
                )}
                <Link
                  to={l.to}
                  aria-current={active ? 'location' : undefined}
                  className={clsx(
                    'relative block px-3 py-2 text-sm font-medium transition-colors',
                    active ? 'text-brand' : 'text-ink/75 hover:text-ink',
                  )}
                >
                  {l.label}
                </Link>
              </li>
            )
          })}
        </ul>

        <div className="nav-actions ml-auto flex items-center justify-between gap-1.5 lg:ml-0">
          <Link className="nav-guide lg:hidden" to="/docs/zh/start" onClick={() => setOpen(false)}>
            使用说明
          </Link>
          <Link
            to="/docs/zh/start"
            className="hidden h-10 items-center rounded-full bg-ink px-5 text-sm font-medium text-paper transition hover:bg-brand sm:inline-flex"
          >
            开始使用
          </Link>
          <button
            className="grid h-10 w-10 place-items-center rounded-full hover:bg-ink/[.06] lg:hidden"
            onClick={() => setOpen((v) => !v)}
            aria-label="菜单"
          >
            {open ? <X className="h-5 w-5" /> : <Menu className="h-5 w-5" />}
          </button>
        </div>

        <AnimatePresence>
          {open && (
            <motion.div
              initial={{ opacity: 0, y: -8, scale: 0.98 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: -8, scale: 0.98 }}
              className="absolute inset-x-0 top-[calc(100%+8px)] rounded-3xl border border-ink/10 bg-paper/95 p-2 shadow-xl backdrop-blur-xl lg:hidden"
            >
              {navLinks.map((l) => (
                <Link
                  key={l.to}
                  to={l.to}
                  onClick={() => setOpen(false)}
                  className="block rounded-2xl px-4 py-3 text-base font-medium hover:bg-ink/5"
                >
                  {l.label}
                </Link>
              ))}
            </motion.div>
          )}
        </AnimatePresence>
      </nav>
    </motion.header>
  )
}
