import { useState } from 'react'

const modules = [
  {
    id: 'editor',
    number: '01',
    title: '环境编辑器',
    color: '#f34b26',
    detail: ['初始条件', '工具联动', '判分逻辑', '资源约束'],
  },
  {
    id: 'ingest',
    number: '02 / 05',
    title: '评测接入层',
    color: '#d78a1b',
    detail: ['Benchmark 题包', 'Harness 执行器', '环境安装', '基线验收'],
  },
  {
    id: 'trace',
    number: '03',
    title: 'Trace 管理中心',
    color: '#13826b',
    detail: ['结构性分析', '语义性分析', '指标归一', '原文回放'],
  },
  {
    id: 'agent',
    number: '04',
    title: 'EvalAgent',
    color: '#7250d8',
    detail: ['失败模式', '复测策略', '环境提案', '持续学习'],
  },
]

function Arrow({ x1, y1, x2, y2, dashed = false }: { x1: number; y1: number; x2: number; y2: number; dashed?: boolean }) {
  return <path className={dashed ? 'arch-arrow arch-arrow-dashed' : 'arch-arrow'} d={`M ${x1} ${y1} C ${(x1 + x2) / 2} ${y1}, ${(x1 + x2) / 2} ${y2}, ${x2} ${y2}`} />
}

function ModuleLabel({ x, y, number, title, color }: { x: number; y: number; number: string; title: string; color: string }) {
  return (
    <>
      <text x={x} y={y} className="arch-number" fill={color}>{number}</text>
      <text x={x + 58} y={y} className="arch-title">{title}</text>
    </>
  )
}

export function ArchitectureDiagram() {
  const [active, setActive] = useState('trace')
  const selected = modules.find((item) => item.id === active) ?? modules[2]
  return (
    <section className="architecture wrap" id="architecture">
      <div className="architecture-topline">
        <span>Adam Studio</span>
        <span>Environment → Evaluation → Trace → Learning</span>
      </div>
      <div className="architecture-heading">
        <h2>从环境扰动到持续学习</h2>
        <div className="architecture-tabs" role="tablist" aria-label="架构模块">
          {modules.map((item) => (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={active === item.id}
              style={{ '--tab-color': item.color } as React.CSSProperties}
              onClick={() => setActive(item.id)}
            >
              <i />{item.number} {item.title}
            </button>
          ))}
        </div>
      </div>
      <figure className="architecture-figure">
        <svg viewBox="0 0 1200 650" role="img" aria-labelledby="architecture-title architecture-desc">
          <title id="architecture-title">Adam Studio 评测闭环架构</title>
          <desc id="architecture-desc">环境编辑器创建扰动分支，评测接入层运行 Benchmark 和 Harness，Trace 管理中心归一化记录，EvalAgent 读取分析结果并提出下一轮实验。</desc>
          <defs>
            <marker id="arch-arrow" markerWidth="10" markerHeight="10" refX="8" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8" fill="none" stroke="currentColor" strokeWidth="1.4" /></marker>
            <linearGradient id="arch-paper" x1="0" x2="1" y1="0" y2="1"><stop stopColor="#fffdfa" /><stop offset="1" stopColor="#f3efe7" /></linearGradient>
            <linearGradient id="arch-agent" x1="0" x2="1"><stop stopColor="#7250d8" stopOpacity=".18" /><stop offset="1" stopColor="#7250d8" stopOpacity=".04" /></linearGradient>
          </defs>
          <rect className="arch-canvas" x="0" y="0" width="1200" height="650" rx="26" />
          <path className="arch-grid" d="M0 94H1200M0 460H1200M300 0V650M600 0V650M900 0V650" />

          <g className="arch-context">
            <text x="42" y="45" className="arch-kicker">THE QUESTION</text>
            <text x="42" y="75" className="arch-question">原题高分，能否穿过环境变化？</text>
            <rect x="825" y="28" width="142" height="38" rx="19" className="arch-chip" />
            <text x="846" y="52" className="arch-chip-text">同一模型</text>
            <path className="arch-chip-arrow" d="M976 47h42" markerEnd="url(#arch-arrow)" />
            <rect x="1030" y="28" width="128" height="38" rx="19" className="arch-chip arch-chip-warm" />
            <text x="1051" y="52" className="arch-chip-text">两种环境</text>
          </g>

          <g className={`arch-module arch-module-${active === 'editor' ? 'active' : ''}`} onClick={() => setActive('editor')}>
            <rect x="42" y="142" width="270" height="268" rx="18" fill="url(#arch-paper)" />
            <rect x="42" y="142" width="5" height="268" rx="2.5" fill="#f34b26" />
            <ModuleLabel x={68} y={178} number="01" title="环境编辑器" color="#f34b26" />
            <text x="68" y="211" className="arch-muted">参数化实验条件</text>
            {['初始条件', '工具联动机关', '判分严格度', '资源 / 时间'].map((label, i) => (
              <g key={label}><rect x="68" y={233 + i * 31} width="218" height="23" rx="6" className="arch-input" /><circle cx="82" cy={244.5 + i * 31} r="3" fill="#f34b26" /><text x="94" y={249 + i * 31} className="arch-small">{label}</text><text x="272" y={249 + i * 31} textAnchor="end" className="arch-code">{['base', 'hook', 'strict', 'budget'][i]}</text></g>
            ))}
            <rect x="68" y="364" width="102" height="27" rx="7" className="arch-branch arch-branch-base" /><text x="83" y="382" className="arch-branch-text">原题 base</text>
            <rect x="181" y="364" width="105" height="27" rx="7" className="arch-branch arch-branch-focus" /><text x="196" y="382" className="arch-branch-text">扰动 focus</text>
          </g>

          <g className={`arch-module arch-module-${active === 'ingest' ? 'active' : ''}`} onClick={() => setActive('ingest')}>
            <rect x="365" y="142" width="380" height="268" rx="18" fill="url(#arch-paper)" />
            <rect x="365" y="142" width="5" height="268" rx="2.5" fill="#d78a1b" />
            <ModuleLabel x={391} y={178} number="02 / 05" title="评测接入层" color="#d78a1b" />
            <text x="391" y="211" className="arch-muted">Benchmark 与 Harness 统一进入同一套运行链路</text>
            <rect x="391" y="232" width="151" height="70" rx="11" className="arch-entry" /><text x="409" y="256" className="arch-entry-title">Benchmark</text><text x="409" y="278" className="arch-small">题包 · 数据 · 评分器</text><text x="409" y="295" className="arch-code">task / scorer</text>
            <rect x="568" y="232" width="151" height="70" rx="11" className="arch-entry arch-entry-blue" /><text x="586" y="256" className="arch-entry-title">Harness</text><text x="586" y="278" className="arch-small">Agent · 工具 · 运行器</text><text x="586" y="295" className="arch-code">agent / runner</text>
            <path className="arch-inner-arrow" d="M466 313v24M643 313v24M466 337h177" markerEnd="url(#arch-arrow)" />
            <g className="arch-pipeline"><text x="391" y="367" className="arch-small">CONNECT</text><text x="489" y="367" className="arch-small">INSTALL</text><text x="582" y="367" className="arch-small">ACCEPT</text><text x="675" y="367" className="arch-small">RUN</text><circle cx="466" cy="358" r="4" /><circle cx="559" cy="358" r="4" /><circle cx="652" cy="358" r="4" /><circle cx="719" cy="358" r="4" /></g>
            <text x="391" y="395" className="arch-code">network · venv · path · baseline</text>
          </g>

          <g className={`arch-module arch-module-${active === 'trace' ? 'active' : ''}`} onClick={() => setActive('trace')}>
            <rect x="798" y="142" width="360" height="268" rx="18" fill="url(#arch-paper)" />
            <rect x="798" y="142" width="5" height="268" rx="2.5" fill="#13826b" />
            <ModuleLabel x={824} y={178} number="03" title="Trace 管理中心" color="#13826b" />
            <text x="824" y="211" className="arch-muted">原生记录 → 统一指标 → 可读轨迹</text>
            <rect x="824" y="232" width="308" height="42" rx="9" className="arch-trace-row" /><text x="842" y="258" className="arch-small">模型回复</text><text x="1113" y="258" textAnchor="end" className="arch-code">transcript</text>
            <rect x="824" y="282" width="308" height="42" rx="9" className="arch-trace-row" /><text x="842" y="308" className="arch-small">工具调用 / 返回值</text><text x="1113" y="308" textAnchor="end" className="arch-code">tool chain</text>
            <rect x="824" y="332" width="146" height="46" rx="9" className="arch-analysis arch-analysis-struct" /><text x="842" y="358" className="arch-small">结构性</text><text x="842" y="373" className="arch-code">logic / order</text>
            <rect x="986" y="332" width="146" height="46" rx="9" className="arch-analysis arch-analysis-sem" /><text x="1004" y="358" className="arch-small">语义性</text><text x="1004" y="373" className="arch-code">intent / ability</text>
            <path className="arch-trace-arrow" d="M978 303h27M978 355h27" markerEnd="url(#arch-arrow)" />
          </g>

          <Arrow x1={312} y1={276} x2={365} y2={276} />
          <Arrow x1={745} y1={276} x2={798} y2={276} />
          <g className="arch-object arch-object-left"><rect x="286" y="246" width="77" height="27" rx="13.5" /><text x="324" y="264" textAnchor="middle">spec</text></g>
          <g className="arch-object arch-object-right"><rect x="718" y="246" width="84" height="27" rx="13.5" /><text x="760" y="264" textAnchor="middle">trace</text></g>

          <g className={`arch-module arch-module-${active === 'agent' ? 'active' : ''}`} onClick={() => setActive('agent')}>
            <rect x="365" y="486" width="380" height="116" rx="18" fill="url(#arch-agent)" stroke="#7250d8" strokeOpacity=".28" />
            <ModuleLabel x={391} y={522} number="04" title="EvalAgent" color="#7250d8" />
            <text x="391" y="553" className="arch-muted">正在开发 · 读取 Trace，生成下一轮实验</text>
            <rect x="391" y="570" width="95" height="20" rx="10" className="arch-agent-pill" /><text x="438" y="584" textAnchor="middle" className="arch-agent-text">failure mode</text>
            <rect x="494" y="570" width="95" height="20" rx="10" className="arch-agent-pill" /><text x="541" y="584" textAnchor="middle" className="arch-agent-text">re-test</text>
            <rect x="597" y="570" width="95" height="20" rx="10" className="arch-agent-pill" /><text x="644" y="584" textAnchor="middle" className="arch-agent-text">new branch</text>
          </g>
          <Arrow x1={978} y1={410} x2={690} y2={486} dashed />
          <Arrow x1={450} y1={486} x2={210} y2={410} dashed />
          <Arrow x1={570} y1={486} x2={550} y2={410} dashed />
          <text x="828" y="454" className="arch-loop-label">分析结果</text>
          <text x="86" y="474" className="arch-loop-label">新扰动</text>
          <text x="497" y="466" className="arch-loop-label">复测</text>
        </svg>
        <figcaption>
          <span className="architecture-selected" style={{ '--selected-color': selected.color } as React.CSSProperties}><i />{selected.number} {selected.title}</span>
          <span>{selected.detail.join(' · ')}</span>
        </figcaption>
      </figure>
    </section>
  )
}
