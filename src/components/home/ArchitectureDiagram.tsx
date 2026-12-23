import { useRef, useState, type ReactNode } from 'react'
import { Check, Download, GitBranch, Layers3, Route, SlidersHorizontal, Terminal, X, type LucideIcon } from 'lucide-react'
import { records } from '../../data/traceRecords.json'

const [short, complete] = records
const ink = '#202127',
  grey = '#686972',
  red = '#df4422',
  green = '#107c65',
  violet = '#7150c9'
const routes = { input: '#53555d', variant: red, result: green, planned: violet }

// 节点和端口共用同一份几何数据。横版与竖版只改变布局，保持数据流向一致。
const wide = {
  width: 1200,
  height: 570,
  editor: { x: 22, y: 158, w: 322, h: 244 },
  benchmark: { x: 254, y: 16, w: 326, h: 94 },
  harness: { x: 620, y: 16, w: 326, h: 94 },
  run: { x: 482, y: 168, w: 236, h: 224 },
  trace: { x: 856, y: 158, w: 322, h: 244 },
  agent: { x: 403, y: 458, w: 394, h: 94 },
}
const narrow: typeof wide = {
  width: 420,
  height: 1010,
  editor: { x: 49, y: 12, w: 322, h: 228 },
  benchmark: { x: 44, y: 268, w: 158, h: 108 },
  harness: { x: 218, y: 268, w: 158, h: 108 },
  run: { x: 82, y: 422, w: 256, h: 134 },
  trace: { x: 49, y: 614, w: 322, h: 228 },
  agent: { x: 49, y: 900, w: 322, h: 94 },
}
type Box = typeof wide.run
type Point = [number, number]
const left = (b: Box, dy = 0): Point => [b.x, b.y + b.h / 2 + dy]
const right = (b: Box, dy = 0): Point => [b.x + b.w, b.y + b.h / 2 + dy]
const top = (b: Box, dx = 0): Point => [b.x + b.w / 2 + dx, b.y]
const bottom = (b: Box, dx = 0): Point => [b.x + b.w / 2 + dx, b.y + b.h]

// 只对折角做圆角处理。直线段的起终点固定在面板边界，箭头尖端就是终点。
function wire(points: Point[]) {
  let path = `M${points[0]}`
  for (let i = 1; i < points.length - 1; i++) {
    const [x, y] = points[i]
    const near = ([a, b]: Point) => [x + Math.sign(a - x) * 12, y + Math.sign(b - y) * 12]
    path += ` L${near(points[i - 1])} Q${x},${y} ${near(points[i + 1])}`
  }
  return path + ` L${points.at(-1)}`
}
// 用端口生成折线路径，模块位置变化时拐点仍与两端水平或垂直对齐。
function viaX(start: Point, x: number, end: Point): Point[] {
  return [start, [x, start[1]], [x, end[1]], end]
}
function viaY(start: Point, y: number, end: Point): Point[] {
  return [start, [start[0], y], [end[0], y], end]
}
function bend(start: Point, end: Point, verticalFirst: boolean): Point[] {
  return [start, verticalFirst ? [start[0], end[1]] : [end[0], start[1]], end]
}
function Links({ mobile, example, prefix }: { mobile: boolean; example: boolean; prefix: string }) {
  const { editor, benchmark, harness, run, trace, agent } = mobile ? narrow : wide
  const arrow = (kind: keyof typeof routes, points: Point[], label?: string, position?: Point, rotate = 0) => {
    const color = routes[kind],
      planned = kind === 'planned'
    return (
      <g fill={color}>
        <path
          data-wire={kind}
          d={wire(points)}
          fill="none"
          stroke={color}
          strokeWidth="2"
          strokeDasharray={planned ? '6 5' : undefined}
          markerEnd={`url(#${prefix}-${kind})`}
        />
        <circle cx={points[0][0]} cy={points[0][1]} r="3.6" />
        {label && position && (
          <text
            transform={`translate(${position}) rotate(${rotate})`}
            textAnchor="middle"
            fontSize={mobile ? 15 : 16}
            fontWeight="580"
          >
            {label}
          </text>
        )}
      </g>
    )
  }
  // 两条输入分别是任务与运行框架。Trace 回送给 EvalAgent，复测与编辑走独立线路。
  return (
    <g>
      {mobile ? (
        <>
          {arrow('input', viaX(left(editor), 17, left(run, -25)), example ? '3 次 / 4 次' : '原题与分支', [34, 310], -90)}
          {arrow('input', [bottom(benchmark), top(run, -87)])}
          {arrow('planned', [bottom(harness), top(run, 87)])}
          {arrow('result', [bottom(run), top(trace)], '原生轨迹', [264, 590])}
          {arrow('planned', [bottom(trace), top(agent)], '分析结果', [264, 876])}
          {arrow('planned', viaX(left(agent), 17, left(run, 25)), '复测', [34, 730], -90)}
          {arrow('planned', viaX(right(agent), 403, right(editor)), '调整环境', [386, 536], 90)}
        </>
      ) : (
        <>
          {arrow('input', viaY(bottom(benchmark), 136, top(run, -54)))}
          {arrow('planned', viaY(bottom(harness), 136, top(run, 54)))}
          {arrow('input', [right(editor, -38), left(run, -38)], example ? '3 次调用' : '原始环境', [413, 228])}
          {arrow('variant', [right(editor, 38), left(run, 38)], example ? '4 次调用' : '扰动分支', [413, 304])}
          {arrow('result', [right(run), left(trace)], '原生轨迹', [787, 266])}
          {arrow('planned', bend(bottom(trace), right(agent), true), '分析结果', [906, 491])}
          {arrow('planned', [top(agent), bottom(run)], '复测', [636, 431])}
          {arrow('planned', bend(left(agent), bottom(editor), false), '调整环境', [294, 491])}
        </>
      )}
    </g>
  )
}

function Surface({ box, prefix, children, core = false }: { box: Box; prefix: string; children: ReactNode; core?: boolean }) {
  return (
    <g transform={`translate(${box.x} ${box.y})`}>
      <rect
        data-surface=""
        width={box.w}
        height={box.h}
        rx={core ? 28 : 21}
        fill={core ? `url(#${prefix}-wash)` : '#fff'}
        stroke={core ? '#efb297' : '#e3ded7'}
        strokeWidth="1.2"
        filter={`url(#${prefix}-shadow)`}
      />
      {children}
    </g>
  )
}
function Heading({
  icon: Icon,
  title,
  color,
  w,
  planned = false,
  small = false,
}: {
  icon: LucideIcon
  title: string
  color: string
  w: number
  planned?: boolean
  small?: boolean
}) {
  return (
    <g>
      <Icon x={small ? 12 : 21} y={small ? 17 : 20} size={small ? 18 : 22} color={color} strokeWidth={2} />
      <text x={small ? 36 : 54} y={small ? 32 : 39} fontSize={small ? 17 : 22} fontWeight="680" letterSpacing="-.45">
        {title}
      </text>
      {planned && (
        <text
          x={small ? 15 : w - 21}
          y={small ? 60 : 38}
          textAnchor={small ? 'start' : 'end'}
          fill={violet}
          fontSize="15"
          fontWeight="550"
        >
          开发中
        </text>
      )}
    </g>
  )
}

// 中央的三层等距投影共用 Adam 字标里的折线和朱红信号点。
function Engine({ mobile, prefix, example }: { mobile: boolean; prefix: string; example: boolean }) {
  return (
    <>
      <g transform={mobile ? 'translate(55 67) scale(.54)' : 'translate(118 80) scale(.92)'}>
        {[30, 15, 0].map((y, i) => (
          <g key={y} transform={`translate(0 ${y})`}>
            <path
              d="M-78 -11 Q-88 -17 -78 -23 L-10 -57 Q0 -62 10 -57 L78 -23 Q88 -17 78 -11 L10 24 Q0 29 -10 24 Z"
              fill={['#f58056', '#ffbd99', '#fffefa'][i]}
              stroke={['#db5327', '#ee885b', '#ddae94'][i]}
              strokeWidth="1.6"
            />
          </g>
        ))}
        <g transform="matrix(.34 0 0 .244 -35 -41)">
          <path
            d="M141 79 115.4 28.6C109 15.9 91 15.9 84.6 28.6L20.7 157.7C13.2 173 27.8 187.8 43.4 179.1L137 128.7C148.5 122.5 160.8 125 166.3 136.2L177.1 157.7C184.8 173 170 187.8 154.4 179.1L77 135.8C59.5 126 66.3 103 85 103H163"
            fill="none"
            stroke={ink}
            strokeWidth="15"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <circle cx="193" cy="103" r="14" fill={`url(#${prefix}-signal)`} />
        </g>
      </g>
      <g transform={mobile ? 'translate(177 63)' : 'translate(118 166)'} textAnchor="middle">
        <text fontSize="25" fontWeight="720" letterSpacing="-.7">
          评测中心
        </text>
        <text y="29" fontSize={mobile ? 14 : 16} fill={grey}>
          {example ? short.metrics.model : '同一模型 · 对照运行'}
        </text>
      </g>
    </>
  )
}
function EditorRows({ example, mobile }: { example: boolean; mobile: boolean }) {
  const rows = example ? ['删除旧任务', '清单排序', '工具调用上限'] : ['初始条件', '工具联动', '判分规则']
  const values = example
    ? ['同步进度', '待办优先', `${short.budget} 次 / ${complete.budget} 次`]
    : ['减少已知信息', '触发状态变化', '收紧通过条件']
  return (
    <>
      <path d="M22 58H300" stroke="#eae8e3" />
      {rows.map((name, i) => (
        <g key={name} transform={`translate(22 ${(mobile ? 85 : 90) + i * (mobile ? 50 : 57)})`}>
          <text fontSize="17" fontWeight="560">
            {name}
          </text>
          <text x="278" textAnchor="end" fontSize="16" fill={i === 2 ? red : grey}>
            {values[i]}
          </text>
          {example ? (
            <path d="M0 18H278" stroke="#eeeae5" />
          ) : (
            <>
              <path d="M4 18 H274" fill="none" stroke="#eeebe7" strokeWidth="6" strokeLinecap="round" />
              <path d={`M4 18 H${[86, 166, 222][i]}`} fill="none" stroke="#fa825b" strokeWidth="6" strokeLinecap="round" />
              <circle cx={[86, 166, 222][i]} cy="18" r="7" stroke={red} strokeWidth="2" fill="white" />
            </>
          )}
        </g>
      ))}
    </>
  )
}
function TraceRows({ example, mobile }: { example: boolean; mobile: boolean }) {
  return (
    <>
      <path d="M22 58H300" stroke="#eae8e3" />
      {example ? (
        <>
          <text x="22" y="91" fontSize="16" fill={grey}>
            调用上限
          </text>
          <text x="300" y="91" textAnchor="end" fontSize="16" fill={grey}>
            顺序检查
          </text>
          {records.map((r, i) => {
            const ok = r.checks.order,
              Status = ok ? Check : X
            return (
              <g transform={`translate(22 ${121 + i * 38})`} key={r.id}>
                <text fontSize="18" fontWeight="600" y="6">
                  {r.budget} 次
                </text>
                {[0, 1, 2, 3].map((n) => (
                  <rect
                    key={n}
                    x={68 + 35 * n}
                    y="-6"
                    width="29"
                    height="12"
                    rx="4"
                    fill={n < r.budget ? green : '#fae4dc'}
                    stroke={n < r.budget ? 'none' : red}
                    strokeDasharray="3 3"
                  />
                ))}
                <Status x="248" y="-12" size={24} color={ok ? green : red} />
              </g>
            )
          })}
          <text x="22" y={mobile ? 201 : 211} fontSize="16" fill={green}>
            第 {complete.budget} 次调用：{complete.lines.at(-1)!.label}
          </text>
        </>
      ) : (
        <>
          <text x="22" y="91" fontSize="17" fontWeight="560">
            格式与指标归一
          </text>
          <text x="22" y="119" fontSize="16" fill={grey}>
            回复 · 调用 · 返回值 · 用量
          </text>
          <g transform={`translate(30 ${mobile ? 151 : 159})`}>
            <path d="M0 -16V36Q0 45 9 45H21M0 7H21" fill="none" stroke="#9cbbaf" strokeWidth="2" />
            {['结构分析', '语义分析'].map((label, i) => (
              <g transform={`translate(21 ${7 + 38 * i})`} key={label}>
                <circle r="4" fill={green} />
                <text x="13" y="6" fontSize="17" fill={green} fontWeight="620">
                  {label}
                </text>
                <text x="249" y="6" fontSize="16" fill={grey} textAnchor="end">
                  {i ? '意图与回答' : '顺序与逻辑'}
                </text>
              </g>
            ))}
          </g>
        </>
      )}
    </>
  )
}

function SystemMap({ mobile = false, example }: { mobile?: boolean; example: boolean }) {
  const boxes = mobile ? narrow : wide
  const { editor, benchmark, harness, trace, run, agent, width, height } = boxes
  const prefix = mobile ? 'map-phone' : 'map-wide'
  return (
    <svg
      className={mobile ? 'map-phone' : 'map-wide'}
      xmlns="http://www.w3.org/2000/svg"
      viewBox={`0 0 ${width} ${height}`}
      fill={ink}
      fontFamily="Inter Variable, Inter, PingFang SC, Microsoft YaHei, sans-serif"
      role="img"
      aria-label={
        example
          ? 'TodoList 在三次和四次工具额度下的评分对照'
          : '环境分支、Benchmark 和 Harness 汇入评测中心，运行结果进入 Trace。开发中的 EvalAgent 读取分析结果，调整环境并发起复测。'
      }
    >
      <defs>
        {Object.entries(routes).map(([id, color]) => (
          <marker
            key={id}
            id={`${prefix}-${id}`}
            markerWidth="12"
            markerHeight="12"
            markerUnits="userSpaceOnUse"
            refX="12"
            refY="6"
            orient="auto"
          >
            <path d="M0 0L12 6L0 12L3 6Z" fill={color} />
          </marker>
        ))}
        <filter id={`${prefix}-shadow`} x="-18%" width="136%" y="-20%" height="150%">
          <feDropShadow dx="0" dy="5" stdDeviation="6" floodColor="#392318" floodOpacity=".07" />
        </filter>
        <linearGradient id={`${prefix}-wash`} x2=".45" y2="1">
          <stop stopColor="#fff4e8" />
          <stop offset="1" stopColor="#fffefd" />
        </linearGradient>
        <radialGradient id={`${prefix}-signal`} cx=".3" cy=".25" r=".85">
          <stop stopColor="#ff9f6d" />
          <stop offset="1" stopColor="#f34b26" />
        </radialGradient>
      </defs>
      <Surface box={editor} prefix={prefix}>
        <Heading icon={SlidersHorizontal} title="环境编辑器" color={red} w={editor.w} />
        <EditorRows example={example} mobile={mobile} />
      </Surface>
      <Surface box={benchmark} prefix={prefix}>
        <Heading icon={Layers3} title={mobile ? 'Benchmark' : 'Benchmark 接入'} color={ink} w={benchmark.w} small={mobile} />
        <text x={mobile ? 15 : 22} y={mobile ? 61 : 71} fontSize={mobile ? 15 : 16} fill={grey}>
          {example ? (mobile ? 'TodoList' : 'TodoList · 整理发布清单') : mobile ? '安装 · 验收' : '环境安装 · 基线验收 · 集中管理'}
        </text>
        {mobile && (
          <text x="15" y="86" fontSize="15" fill={grey}>
            {example ? '整理发布清单' : '集中管理'}
          </text>
        )}
      </Surface>
      <Surface box={harness} prefix={prefix}>
        <Heading
          icon={Terminal}
          title={mobile ? 'Harness' : '任意 Harness 接入'}
          color={violet}
          w={harness.w}
          planned
          small={mobile}
        />
        <text x={mobile ? 15 : 22} y={mobile ? 86 : 71} fontSize={mobile ? 15 : 16} fill={grey}>
          {mobile ? '执行框架接入' : '执行框架 · 工具接口 · 运行配置'}
        </text>
      </Surface>
      <Surface box={run} prefix={prefix} core>
        <Engine mobile={mobile} prefix={prefix} example={example} />
      </Surface>
      <Surface box={trace} prefix={prefix}>
        <Heading icon={Route} title="Trace 管理中心" color={green} w={trace.w} />
        <TraceRows example={example} mobile={mobile} />
      </Surface>
      <Surface box={agent} prefix={prefix}>
        <Heading icon={GitBranch} title="EvalAgent" color={violet} w={agent.w} planned />
        <text x="22" y="72" fill={grey} fontSize="16">
          优化策略模型 · 更新评测任务
        </text>
      </Surface>
      <Links mobile={mobile} prefix={prefix} example={example} />
    </svg>
  )
}

export function ArchitectureDiagram() {
  const [example, setExample] = useState(false)
  const figure = useRef<HTMLElement>(null)
  // 导出自带样式的横版矢量图，演示时无需截取网站的按钮或导航栏。
  function download() {
    const svg = figure.current!.querySelector<SVGSVGElement>('.map-wide')!.cloneNode(true) as SVGSVGElement
    svg.setAttribute('viewBox', '0 -105 1200 675')
    svg.setAttribute('width', '1200')
    svg.setAttribute('height', '675')
    svg.insertAdjacentHTML(
      'afterbegin',
      `<rect y="-105" width="1200" height="675" fill="#fbf8f3"/><text x="24" y="-40" font-size="38" font-weight="700">从环境扰动到<tspan fill="${red}">持续学习</tspan></text><text x="1176" y="-40" font-size="22" text-anchor="end">Adam Studio${example ? ' · TodoList' : ''}</text>`,
    )
    const url = URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(svg)], { type: 'image/svg+xml;charset=utf-8' }))
    const link = document.createElement('a')
    link.href = url
    link.download = `Adam-Studio-${example ? 'TodoList' : 'Architecture'}.svg`
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  return (
    <section className="architecture wrap" id="architecture" aria-labelledby="map-title">
      <div className="map-heading">
        <h2 id="map-title">
          从环境扰动到<em>持续学习</em>
        </h2>
        <div className="map-tools">
          <div role="group" aria-label="切换架构图内容">
            {['系统总览', 'TodoList 实例'].map((name, i) => (
              <button key={name} aria-pressed={example === !!i} onClick={() => setExample(!!i)}>
                {name}
              </button>
            ))}
          </div>
          <button onClick={download} aria-label="下载 SVG 架构图" title="下载 SVG 架构图">
            <Download size={18} />
          </button>
        </div>
      </div>
      <figure ref={figure} key={String(example)}>
        <SystemMap example={example} />
        <SystemMap example={example} mobile />
      </figure>
    </section>
  )
}
