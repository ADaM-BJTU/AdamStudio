import { asset } from '../../lib/asset'
import { ArrowUpRight } from 'lucide-react'
import { Link } from 'react-router-dom'
import { news } from '../../data/site'
import { Reveal } from '../ui/Reveal'

// 三幅图共用一套墨线与朱红。曲面、分叉和等高线分别对应环境变化、分支设计和 Studio 发布。
const lines = Array.from({ length: 25 }, (_, i) => i - 12)
function terrain(row: number, column: number) {
  const z = 49 * Math.exp(-((column - 4) ** 2 + (row + 2) ** 2) / 42) - 29 * Math.exp(-((column + 5) ** 2 + (row - 1) ** 2) / 46)
  return `${180 + (column - row) * 5.6},${91 + (column + row) * 2.8 - z}`
}
function Illustration({ kind }: { kind: (typeof news)[number]['cover'] }) {
  return (
    <svg viewBox="0 0 360 182" className="journal-art" fill="none" stroke="currentColor" strokeWidth=".75" aria-hidden>
      {kind === 'report' &&
        lines.map((i) => (
          <g key={i}>
            <polyline points={lines.map((j) => terrain(j, i)).join(' ')} />
            <polyline className={i === -2 ? 'red-line' : ''} points={lines.map((j) => terrain(i, j)).join(' ')} />
          </g>
        ))}
      {kind === 'design' && (
        <>
          {lines.map((i) => (
            <path
              key={i}
              className={i === -5 ? 'red-line' : ''}
              d={`M35 ${91 + i * 2.2} C115 ${91 + i * 2.2},112 ${91 - i * 1.4},161 ${91 - i * 1.4} S221 ${91 + Math.sign(i) * 51 + i * 1.6},321 ${91 + Math.sign(i) * 51 + i * 1.6}`}
            />
          ))}
          <circle cx="161" cy="98" r="4" fill="var(--color-brand)" stroke="none" />
        </>
      )}
      {kind === 'release' && (
        <>
          {lines.map((i) => (
            <ellipse
              key={i}
              cx="180"
              cy="91"
              rx="116"
              ry="52"
              transform={`rotate(${i * 2.25} 180 91)`}
              className={i === -6 ? 'red-line' : ''}
            />
          ))}
          <image href={asset('adam-assistant.svg')} x="152" y="63" width="56" height="56" />
        </>
      )}
    </svg>
  )
}
export function News() {
  return (
    <section className="wrap publication" id="news">
      <Reveal className="journal">
        <h2>最新动态</h2>
        <div className="journal-grid">
          {news.map((item) => (
            <Link to={item.to} key={item.date}>
              <Illustration kind={item.cover} />
              <div className="journal-meta">
                <time dateTime={item.date}>{item.date}</time>
                {item.tag}
              </div>
              <h3>
                {item.title}
                <ArrowUpRight />
              </h3>
              <p>{item.desc}</p>
            </Link>
          ))}
        </div>
      </Reveal>
    </section>
  )
}
