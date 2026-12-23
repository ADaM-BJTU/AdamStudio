import { useState, type CSSProperties, type ReactNode } from 'react'
import { ChartNoAxesCombined, GitBranch, Route, SlidersHorizontal, Sparkles } from 'lucide-react'

const modules = [
  { id: 'editor', number: '01', title: '环境编辑器', color: '#f34b26', detail: ['初始条件', '工具联动', '判分逻辑', '资源约束'] },
  { id: 'ingest', number: '02 / 05', title: '评测接入层', color: '#d78a1b', detail: ['Benchmark 题包', 'Harness 执行器', '环境安装', '基线验收'] },
  { id: 'trace', number: '03', title: 'Trace 管理中心', color: '#13826b', detail: ['结构性分析', '语义性分析', '指标归一', '原文回放'] },
  { id: 'agent', number: '04', title: 'EvalAgent', color: '#7250d8', detail: ['失败模式', '复测策略', '环境提案', '持续学习'] },
]

function PanelHeader({ icon, number, title, color, status = '已连接' }: { icon: ReactNode; number: string; title: string; color: string; status?: string }) {
  return (
    <header className="arch-panel-head">
      <span className="arch-panel-icon" style={{ '--module-color': color } as CSSProperties}>{icon}</span>
      <div><small>{number}</small><strong>{title}</strong></div>
      <span className="arch-status"><i />{status}</span>
    </header>
  )
}

function Row({ label, value, tone }: { label: string; value: string; tone?: 'red' | 'green' | 'purple' }) {
  return <div className="arch-row"><span><i className={tone ? `arch-dot ${tone}` : 'arch-dot'} />{label}</span><code>{value}</code></div>
}

export function ArchitectureDiagram() {
  const [active, setActive] = useState('trace')
  const selected = modules.find((item) => item.id === active) ?? modules[2]
  return (
    <section className="architecture wrap" id="architecture">
      <div className="architecture-topline"><span>Adam Studio</span><span>System map · 04 modules</span></div>
      <div className="architecture-heading">
        <h2>从环境扰动到持续学习</h2>
        <div className="architecture-tabs" role="tablist" aria-label="架构模块">
          {modules.map((item) => <button key={item.id} type="button" role="tab" aria-selected={active === item.id} style={{ '--tab-color': item.color } as CSSProperties} onClick={() => setActive(item.id)}><i />{item.number} {item.title}</button>)}
        </div>
      </div>
      <figure className="architecture-figure">
        <div className="arch-appbar"><div className="arch-app-brand"><span><Sparkles /></span><b>Adam</b> Studio</div><div className="arch-app-tabs"><span className="active">系统架构</span><span>运行链路</span><span>Trace</span></div><button>打开 Studio <ChartNoAxesCombined /></button></div>
        <div className="arch-contextbar"><span><i className="arch-dot red" />同一模型</span><GitBranch /><strong>原始环境</strong><span className="arch-context-arrow">→</span><strong className="changed">扰动环境</strong><small>对照实验 / 鲁棒性</small></div>
        <div className="arch-stage">
          <svg className="arch-connectors" viewBox="0 0 1000 520" aria-hidden="true">
            <defs><marker id="arch-arrow-head" markerWidth="9" markerHeight="9" refX="7" refY="4" orient="auto"><path d="M0 0L7 4L0 8" fill="none" stroke="#8e8b86" strokeWidth="1.4" /></marker><marker id="arch-loop-head" markerWidth="9" markerHeight="9" refX="7" refY="4" orient="auto"><path d="M0 0L7 4L0 8" fill="none" stroke="#7250d8" strokeWidth="1.4" /></marker></defs>
            <path className="arch-flow-line" d="M286 185H350" markerEnd="url(#arch-arrow-head)" />
            <path className="arch-flow-line" d="M650 185H714" markerEnd="url(#arch-arrow-head)" />
            <path className="arch-loop-line" d="M865 330V390H650" markerEnd="url(#arch-loop-head)" />
            <path className="arch-loop-line" d="M500 390V330" markerEnd="url(#arch-loop-head)" />
            <path className="arch-loop-line" d="M410 390H150V330" markerEnd="url(#arch-loop-head)" />
          </svg>
          <span className="arch-connector-label spec">环境 spec</span><span className="arch-connector-label trace">规范化 trace</span><span className="arch-connector-label analysis">分析结果</span><span className="arch-connector-label retest">复测</span><span className="arch-connector-label perturb">新扰动</span>
          <article className={`arch-panel arch-editor ${active === 'editor' ? 'is-active' : ''}`} onClick={() => setActive('editor')}>
            <PanelHeader icon={<SlidersHorizontal />} number="01" title="环境编辑器" color="#f34b26" />
            <div className="arch-panel-body"><small className="arch-section-label">PARAMETERS / 环境参数</small><Row label="初始条件" value="base" tone="red" /><Row label="工具联动机关" value="hook" tone="red" /><Row label="判分严格度" value="strict" tone="red" /><Row label="资源 / 时间" value="budget" tone="red" /><div className="arch-branch-row"><span>原题 <code>base</code></span><span className="focus">分支 <code>focus</code></span></div></div>
          </article>
          <article className={`arch-panel arch-ingest ${active === 'ingest' ? 'is-active' : ''}`} onClick={() => setActive('ingest')}>
            <PanelHeader icon={<ChartNoAxesCombined />} number="02 / 05" title="评测接入层" color="#d78a1b" />
            <div className="arch-panel-body"><small className="arch-section-label">CONNECT / 统一运行链路</small><div className="arch-entry-row"><div><b>Benchmark</b><small>题包 · 数据 · 评分器</small><code>task / scorer</code></div><div className="blue"><b>Harness</b><small>Agent · 工具 · 运行器</small><code>agent / runner</code></div></div><div className="arch-pipeline"><span>CONNECT</span><i /><span>INSTALL</span><i /><span>ACCEPT</span><i /><span>RUN</span></div><code className="arch-foot-code">network · venv · path · baseline</code></div>
          </article>
          <article className={`arch-panel arch-trace ${active === 'trace' ? 'is-active' : ''}`} onClick={() => setActive('trace')}>
            <PanelHeader icon={<Route />} number="03" title="Trace 管理中心" color="#13826b" />
            <div className="arch-panel-body"><small className="arch-section-label">READ / 轨迹与指标</small><Row label="模型回复" value="transcript" tone="green" /><Row label="工具调用 / 返回值" value="tool chain" tone="green" /><div className="arch-analysis-row"><span>结构性 <code>logic / order</code></span><span>语义性 <code>intent / ability</code></span></div></div>
          </article>
          <article className={`arch-panel arch-agent ${active === 'agent' ? 'is-active' : ''}`} onClick={() => setActive('agent')}>
            <PanelHeader icon={<Sparkles />} number="04" title="EvalAgent" color="#7250d8" status="开发中" />
            <div className="arch-agent-body"><span>读取 Trace，生成下一轮实验</span><div><code>failure mode</code><code>re-test</code><code>new branch</code></div></div>
          </article>
        </div>
        <figcaption><span className="architecture-selected" style={{ '--selected-color': selected.color } as CSSProperties}><i />{selected.number} {selected.title}</span><span>{selected.detail.join(' · ')}</span></figcaption>
      </figure>
    </section>
  )
}
