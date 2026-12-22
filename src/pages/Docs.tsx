import { useEffect, useRef, useState } from 'react'
import { Link, Navigate, useParams, useLocation } from 'react-router-dom'
import { ArrowLeft, ArrowRight, ArrowUpRight, BookOpen, Check, ChevronRight, Copy, Menu, Search, X, ZoomIn } from 'lucide-react'
import { manual, type Block } from '../data/manual'
import { Guide } from '../components/home/Guide'
import '../styles/docs.css'
import { asset } from '../lib/asset'

const path = (slug: string) => `/docs/zh/${slug}`
const groups = [...new Set(manual.map((p) => p.group))]
function Snippet({ text, label }: { text: string; label: string }) {
  const [done, set] = useState(false)
  return (
    <div className="doc-snippet">
      <div>
        <span>{label}</span>
        <button
          onClick={async () => {
            await navigator.clipboard.writeText(text)
            set(true)
            window.setTimeout(() => set(false), 1800)
          }}
        >
          {done ? <Check /> : <Copy />}
          {done ? '已复制' : '复制'}
        </button>
      </div>
      <pre>{text}</pre>
    </div>
  )
}
// 预留截图的原始宽高比，搜索跳到图片下方时正文保持原位。
const aspect: Record<string, string> = {
  'assistant.png': '1320 / 1034',
  'channel.png': '1257 / 914',
  'models.png': '1320 / 770',
  'search.png': '1320 / 378',
}
function Figure({ file, caption }: { file: string; caption: string }) {
  const dialog = useRef<HTMLDialogElement>(null)
  return (
    <figure>
      <button title="放大查看" onClick={() => dialog.current?.showModal()}>
        <img src={asset('manual/' + file)} alt={caption} style={{ aspectRatio: aspect[file] ?? '1821 / 993' }} loading="lazy" />
        <ZoomIn />
      </button>
      <figcaption>{caption}</figcaption>
      <dialog ref={dialog} onClick={() => dialog.current?.close()} aria-label={caption}>
        <img src={asset('manual/' + file)} alt={caption} />
        <button aria-label="关闭大图">
          <X />
        </button>
      </dialog>
    </figure>
  )
}
function Content({ block }: { block: Block }) {
  if (typeof block === 'string') return <p>{block.split('`').map((s, i) => (i % 2 ? <code key={i}>{s}</code> : s))}</p>
  if ('code' in block) return <Snippet text={block.code} label={block.label} />
  if ('image' in block) return <Figure file={block.image} caption={block.caption} />
  if ('rows' in block)
    return (
      <div className="doc-table">
        <table>
          <thead>
            <tr>
              {block.rows[0].map((v) => (
                <th key={v}>{v}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {block.rows.slice(1).map((row) => (
              <tr key={row[0]}>
                {row.map((v, i) => (
                  <td key={i}>{v}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    )
  if (block.link.startsWith('http'))
    return (
      <a className="doc-jump" href={block.link} target="_blank" rel="noreferrer">
        {block.label}
        <ArrowUpRight />
      </a>
    )
  return (
    <Link className="doc-jump" to={block.link.startsWith('/') ? block.link : path(block.link)}>
      {block.label}
      <ArrowRight />
    </Link>
  )
}
// 搜索直接定位正文段落，支持命令、模型角色和错误码。
function Sidebar({ slug, close }: { slug: string; close: () => void }) {
  const [query, set] = useState('')
  const term = query.trim().toLowerCase()
  const results = term
    ? manual.flatMap((page) =>
        page.parts
          .filter((part) =>
            [page.title, ...part.map((b) => (typeof b === 'string' ? b : JSON.stringify(b)))].join(' ').toLowerCase().includes(term),
          )
          .map(([id, label]) => ({ url: path(page.slug) + '#' + id, title: page.title, label })),
      )
    : []
  return (
    <>
      <label className="doc-search">
        <Search />
        <input type="search" placeholder="搜索文档" aria-label="搜索文档" value={query} onChange={(e) => set(e.target.value)} />
      </label>
      {term ? (
        <div className="doc-results">
          {!results.length && <p>试试「模型」「联网」或「401」。</p>}
          {results.map((r) => (
            <Link
              key={r.url}
              to={r.url}
              onClick={() => {
                set('')
                close()
              }}
            >
              <small>{r.title}</small>
              {r.label}
            </Link>
          ))}
        </div>
      ) : (
        groups.map((group) => (
          <div className="doc-group" key={group}>
            <b>{group}</b>
            {manual
              .filter((p) => p.group === group)
              .map((p) => (
                <Link aria-current={p.slug === slug ? 'page' : undefined} to={path(p.slug)} key={p.slug} onClick={close}>
                  {p.title}
                </Link>
              ))}
          </div>
        ))
      )}
    </>
  )
}
export default function Docs() {
  const { slug } = useParams(),
    { hash } = useLocation()
  const index = manual.findIndex((page) => page.slug === slug)
  const page = manual[index]
  const [open, show] = useState(false),
    [active, set] = useState('')
  useEffect(() => {
    if (!page) return
    const title = document.title
    document.title = page.title + ' · Adam Studio 使用说明'
    // 文档分包加载后定位，图片预留尺寸以保持目录跳转的落点。
    if (hash) document.getElementById(decodeURIComponent(hash.slice(1)))?.scrollIntoView({ behavior: 'instant' })
    else window.scrollTo({ top: 0, behavior: 'instant' })
    const read = () => {
      const reached = page.parts.filter(([id]) => (document.getElementById(id)?.getBoundingClientRect().top ?? Infinity) < 155)
      set(
        (window.scrollY + innerHeight >= document.documentElement.scrollHeight - 3 ? page.parts.at(-1) : reached.at(-1))?.[0] ??
          page.parts[0][0],
      )
    }
    read()
    window.addEventListener('scroll', read, { passive: true })
    return () => {
      document.title = title
      window.removeEventListener('scroll', read)
    }
  }, [page, hash])

  if (!page) return <Navigate to={path('start')} replace />
  return (
    <div className="manual">
      <header className="manual-top">
        <div>
          <Link to="/" className="manual-logo">
            <img src={asset('adam-assistant.svg')} alt="" width="27" />
            <img src={asset('adam-studio.svg')} width="133" alt="Adam Studio" />
          </Link>
          <Link to={path('start')} className="manual-name">
            文档
          </Link>
          <Link to="/" className="manual-home">
            产品首页 <ArrowUpRight />
          </Link>
          <button aria-label="文档目录" aria-expanded={open} onClick={() => show(!open)}>
            {open ? <X /> : <Menu />}
          </button>
        </div>
      </header>
      <div className="manual-grid">
        <nav aria-label="文档导航" data-open={open} className="manual-side">
          <Sidebar slug={page.slug} close={() => show(false)} />
        </nav>
        <article key={page.slug}>
          <div className="manual-crumb">
            <BookOpen />
            使用说明
            <ChevronRight />
            {page.group}
          </div>
          <h1>{page.title}</h1>
          <p className="doc-intro">{page.intro}</p>
          {page.parts.map(([id, title, ...blocks]) => (
            <section id={id} key={id}>
              <h2>
                <Link to={'#' + id}>{title}</Link>
              </h2>
              {blocks.map((block, i) => (
                <Content key={i} block={block} />
              ))}
              {id === 'example' && <Guide />}
            </section>
          ))}
          <div className="doc-pages">
            {index > 0 && (
              <Link to={path(manual[index - 1].slug)}>
                <ArrowLeft />
                {manual[index - 1].title}
              </Link>
            )}
            {index < manual.length - 1 && (
              <Link to={path(manual[index + 1].slug)}>
                {manual[index + 1].title}
                <ArrowRight />
              </Link>
            )}
          </div>
        </article>
        <aside className="manual-index">
          <b>本页目录</b>
          {page.parts.map(([id, label]) => (
            <Link key={id} aria-current={active === id ? 'location' : undefined} to={'#' + id}>
              {label}
            </Link>
          ))}
        </aside>
      </div>
    </div>
  )
}
