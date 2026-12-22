import { useState } from 'react'
import { ArrowUpRight, Terminal } from 'lucide-react'
import { Link } from 'react-router-dom'
import { quickstart } from '../../data/site'
import { methods, overall, SAMPLE_DATA } from '../../data/report'
import { CopyButton } from '../ui/Misc'
import { Reveal } from '../ui/Reveal'

// 同一行对齐原题与分支。切换到收益时，两组都减去各自环境中的基线。
function ReportFigure() {
  const [gain, setGain] = useState(false)
  const unit = gain ? ' pp' : '%'
  const format = (v: number) => `${gain && v > 0 ? '+' : ''}${v}`
  const position = (v: number) => `${gain ? ((v + 5) * 100) / 25 : (v * 100) / 80}%`
  return (
    <figure className="report-figure">
      <div className="plot-toolbar">
        <div className="plot-mode" role="group" aria-label="对照指标">
          {['通过率', '相对基线'].map((label, i) => (
            <button key={label} aria-pressed={gain === !!i} onClick={() => setGain(!!i)}>
              {label}
            </button>
          ))}
        </div>
        {SAMPLE_DATA && <small>示例数据</small>}
      </div>
      <div className="plot-row plot-legend">
        <span>方法</span>
        <span />
        <span>原题</span>
        <span>编辑后</span>
      </div>
      {methods.map((method) => {
        const values = [overall.original, overall.edited].map((group) => group[method.id] - (gain ? group.base : 0))
        const [a, b] = values
        return (
          <div className="plot-row" key={method.id}>
            <span>{method.baseline ? 'Baseline' : method.name}</span>
            <div className="plot-track" aria-hidden>
              {gain && <i className="plot-zero" />}
              <i className="plot-line" style={{ left: position(Math.min(a, b)), right: `calc(100% - ${position(Math.max(a, b))})` }} />
              <i className="plot-start" style={{ left: position(a) }} />
              <i className="plot-end" style={{ left: position(b) }} />
            </div>
            {values.map((v, i) => (
              <span key={i}>
                {format(v)}
                {unit}
              </span>
            ))}
          </div>
        )
      })}
      <figcaption>{gain ? '相对基线的通过率变化，单位为百分点（pp）。' : '同一方法在两种环境下的任务通过率。'}</figcaption>
    </figure>
  )
}

export function ReportTeaser() {
  return (
    <section className="wrap publication" id="research">
      <Reveal className="paper-split">
        <div>
          <div className="paper-label">技术报告</div>
          <h2>
            换个环境，
            <br />
            RSI 还管用吗？
          </h2>
          <p>在 Terminal-Bench 2.1 中，只改一条环境约束。把同一种自我改进方法放回原题和新分支，看看它比基线多做对了多少题。</p>
          <div className="paper-links">
            <Link to="/report" className="paper-action">
              阅读完整报告 <ArrowUpRight />
            </Link>
            <Link to="/report#results">
              查看实验结果 <ArrowUpRight />
            </Link>
          </div>
        </div>
        <ReportFigure />
      </Reveal>
    </section>
  )
}

export function QuickStart() {
  return (
    <section className="wrap publication" id="quickstart">
      <Reveal className="paper-split">
        <div>
          <div className="paper-label">快速开始</div>
          <h2>
            三行命令，
            <br />
            本机跑起来。
          </h2>
          <p>在 AdamHarness 根目录依次安装、自检、启动。打开本地地址就可以浏览题库，接入模型后即可使用 Adam。</p>
          <div className="paper-links">
            <Link to="/docs/zh/start">
              查看安装与模型配置 <ArrowUpRight />
            </Link>
          </div>
        </div>
        <div>
          <div className="setup-code">
            <div>
              <span>
                <Terminal size={16} /> ~/AdamHarness
              </span>
              <CopyButton text={quickstart.join('\n')} />
            </div>
            <pre>
              {quickstart.map((c) => (
                <code key={c}>
                  <span aria-hidden>$</span>
                  {c}
                </code>
              ))}
            </pre>
            <div className="setup-url">
              <span />
              http://127.0.0.1:8765
            </div>
          </div>
          <p className="setup-deps">Linux x86-64（AVX2） · Bash、Git、uv、Node.js 22.12+、npm、ripgrep</p>
        </div>
      </Reveal>
    </section>
  )
}
