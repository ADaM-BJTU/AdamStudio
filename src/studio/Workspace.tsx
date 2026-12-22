import { useState } from 'react'
import {
  Box,
  ChartNoAxesCombined,
  CheckCircle2,
  ChevronRight,
  Eye,
  FileText,
  GitBranch,
  Layers3,
  Maximize2,
  Plus,
  SlidersHorizontal,
  Undo2,
  X,
} from 'lucide-react'
import packages from '../data/packages.json'
import { keyOf, display, fieldName, type Package, type Params, type Spec, type DraftState } from './environment'
import { Editor } from './Editor'
import { Explorer } from './Explorer'
import { Composer } from './Assistant'
import { Suggestion, type Proposal } from './Suggestion'
import { BranchesCard } from './ToolViews'
import { asset } from '../lib/asset'

const tasks = packages as unknown as (Package & Spec)[]
const tabs = ['目录', '参数', 'Adam']
type Props = {
  saveBranch: (branch: { branch_id: string; summary: string }) => void
  step: number
  advance: (n: number) => void
  jump: (n: number) => void
  active: boolean
}

export function Navigation({ jump, editor = false }: { jump: Props['jump']; editor?: boolean }) {
  return (
    <>
      <div className="brand">
        <img src={asset('adam-studio.svg')} alt="Adam Studio" />
      </div>
      <div className="studio-nav">
        <button aria-current={editor || undefined} onClick={() => jump(0)}>
          <SlidersHorizontal />
          环境编辑器
        </button>
        <button aria-current={!editor || undefined} onClick={() => jump(2)}>
          <ChartNoAxesCombined />
          评测中心
        </button>
      </div>
    </>
  )
}

// 题包选择和目录归外层管理。换题时只重置当前题目的草稿和对话。
export function Workspace(props: Props) {
  const [spec, select] = useState(tasks[0])
  const [shown, toggle] = useState(true)
  const [page, view] = useState<{ step: number; tab: number }>()
  const { step, advance, jump, active } = props
  const tab = page?.step === step ? page.tab : [1, 2, 2, 1, 2, 2][step]
  function switchTo(n: number) {
    view({ step, tab: n })
    if (n === 0) toggle(true)
  }
  return (
    <div className={`studio editing right ${shown ? 'left' : ''}`} data-tab={tab}>
      <Explorer
        items={tasks}
        current={keyOf(spec)}
        shown={shown}
        active={active}
        toggle={() => {
          toggle(!shown)
          switchTo(1)
        }}
        startConnect={() => jump(1)}
        select={(key) => {
          select(tasks.find((i) => keyOf(i) === key)!)
          advance(0)
          view({ step: 0, tab: 1 })
        }}
      />
      <div className="mini-tabs">
        {tabs.map((label, i) => (
          <button key={label} aria-pressed={i === tab} onClick={() => switchTo(i)}>
            {i === 2 && tab !== 2 && <span data-orb-seat />}
            {label}
          </button>
        ))}
      </div>
      <Draft key={keyOf(spec)} {...props} spec={spec} />
    </div>
  )
}

function Draft({ step, advance, jump, spec, saveBranch }: Props & { spec: (typeof tasks)[number] }) {
  const [locked, lock] = useState<string[]>([])
  const [edits, setEdits] = useState<Params[]>([])
  const [description, show] = useState(false)
  const [modal, open] = useState('')
  const [request, ask] = useState('')
  const [status, resolve] = useState<Proposal['status']>()
  const todo = spec === tasks[0]
  const [name, rename] = useState(todo ? '精简清单' : `${spec.task_id}-01`)
  const [saved, save] = useState<{ name: string; params: Params }>()
  const suggested = spec.presets[1]?.params ?? { hour: 18 }
  // 支持把示例拆成单项修改，保留未提及的条件。
  const requested: Params = {}
  if (todo && request) {
    if (/删|移除|保留|清理/.test(request)) requested.cleanup = request.includes('保留') ? 'keep' : 'remove'
    if (/优先|顺序|原序|排序|排在/.test(request)) requested.order = /原序|原顺序/.test(request) ? 'original' : 'pending_first'
  }
  if (spec === tasks[1]) {
    const hour = request.match(/1[2-9]/)
    if (hour) requested.hour = Number(hour[0])
  }
  const prompt = todo
    ? '删除旧任务，把待办排在前面。'
    : spec.presets[1]
      ? `帮我套用「${spec.presets[1].label}」。`
      : '把周报截止时间改到 18 点。'
  const filter = (p: Params) => Object.fromEntries(Object.entries(p).filter(([k]) => !locked.includes(k)))
  const patch = filter(Object.keys(requested).length ? requested : suggested)
  const before = edits.at(-1) ?? spec.defaults
  const accepted = step >= 3 && !status
  const params = accepted ? { ...before, ...patch } : before
  const changed = spec.parameters.filter((d) => params[d.name] !== spec.defaults[d.name])
  const branch = { branch_id: name, summary: changed.map((d) => display(d, params[d.name])).join(' · ') || '原题默认值' }
  const draft: DraftState = {
    params,
    base: spec.defaults,
    locked,
    sources: Object.fromEntries(changed.map((d) => [d.name, accepted && d.name in patch ? 'ai' : 'manual'])),
    toggleLock: (key) => {
      if (accepted) {
        setEdits([...edits, params])
        advance(0)
      }
      lock(locked.includes(key) ? locked.filter((x) => x !== key) : [...locked, key])
    },
  }
  // 手动编辑时先保存当前可见参数，之后的撤销按快照逐步回退。
  function apply(values: Params) {
    setEdits([...edits, ...(accepted ? [params] : []), { ...params, ...filter(values) }])
    advance(0)
    resolve(undefined)
    open('')
  }
  function propose(text: string) {
    if (accepted) setEdits([...edits, params])
    ask(text)
    resolve(undefined)
    advance(2)
  }
  function create() {
    saveBranch(branch)
    save({ name, params })
    open('')
    advance(5)
  }
  function confirm() {
    if (step < 3) resolve('undone')
    advance(4)
  }
  return (
    <>
      <header>
        <Navigation jump={jump} editor />
        <div className="spacer" />
        <span className="draft-note">
          <i className={changed.length ? 'dirty' : ''} />
          {changed.length ? `草稿 · ${changed.length} 项改动` : '本地草稿'}
        </span>
        <button
          className="icon undo"
          title="撤销上一步"
          disabled={!edits.length && !accepted}
          onClick={() => {
            if (!accepted) setEdits(edits.slice(0, -1))
            advance(0)
          }}
        >
          <Undo2 />
        </button>
        <button className="btn preview" title="预览题面" onClick={() => open('预览题面')}>
          <Eye />
          <span>预览题面</span>
        </button>
        <button className="btn primary" onClick={step === 5 ? () => advance(6) : confirm}>
          {step === 5 ? (
            '准备对照评测'
          ) : (
            <>
              <Plus />
              创建分支
            </>
          )}
        </button>
      </header>
      <main>
        <div className="editor-head">
          <div className="brand-sub">
            <Box />
            {spec.benchmark_label}
            <ChevronRight />
            <code>{spec.id}</code>
          </div>
          <div className="title-row">
            <h1>{spec.title}</h1>
            <button className="btn" onClick={() => open('载入配置')}>
              <Layers3 />
              载入配置
            </button>
          </div>
          <div className="crumb">
            <div className="baseline">
              <GitBranch />
              <span>{step === 5 ? name : '原题默认值'}</span>
            </div>
            <span>{spec.parameters.length} 项参数</span>
            <button aria-expanded={description} onClick={() => show(!description)}>
              <FileText />
              任务说明
              <ChevronRight />
            </button>
          </div>
          {description && <div className="brief scroll">{spec.description}</div>}
        </div>
        <div className="editor-body scroll" data-applied={accepted}>
          <Editor {...{ spec, draft, apply }} />
        </div>
        <footer>
          <span className="valid">
            <CheckCircle2 />
            {step === 5 ? '已创建分支' : changed.length ? `${changed.length} 项参数已修改` : '原题默认值'}
          </span>
        </footer>
      </main>
      <aside className="assistant edit-chat">
        <div className="panel-head">
          <h2>{step > 1 && <span data-orb-seat />}adam助手</h2>
          <button className="icon" title="展开助手" onClick={() => advance(6)}>
            <Maximize2 />
          </button>
        </div>
        <div className="edit-log scroll" key={step}>
          {step < 2 ? (
            <div className="welcome">
              <div className="signature">
                <span data-orb-seat />
              </div>
              <h3>想怎么调整这道题？</h3>
              <p>告诉我你的想法，确认后再应用到草稿。</p>
              <button className="quick" onClick={() => propose(prompt)}>
                <SlidersHorizontal />
                <span>{prompt}</span>
              </button>
            </div>
          ) : (
            <>
              {step <= 3 && (
                <>
                  <div className="message user">
                    <p>{request || prompt}</p>
                  </div>
                  {Object.keys(patch).length ? (
                    <Suggestion
                      spec={spec}
                      proposal={{ patch, before, revision: 0, status: accepted ? 'accepted' : status }}
                      revision={accepted ? 1 : 0}
                      resolve={(action) => {
                        resolve(action === 'reopen' || action === 'accepted' ? undefined : action)
                        advance(action === 'accepted' ? 3 : 2)
                      }}
                    />
                  ) : (
                    <p>解锁参数后可应用建议。</p>
                  )}
                  {accepted && (
                    <button className="quick" onClick={confirm}>
                      <GitBranch />
                      把当前草稿保存为分支
                      <ChevronRight />
                    </button>
                  )}
                </>
              )}
              {step === 4 && (
                <div className="review decision-card">
                  <div className="review-title">
                    <GitBranch />
                    创建分支
                  </div>
                  <p>{branch.summary}</p>
                  <input className="branch-name" aria-label="分支名称" value={name} onChange={(e) => rename(e.target.value)} />
                  <div className="actions">
                    <button onClick={() => advance(status ? 0 : 3)}>返回</button>
                    <button className="btn primary" disabled={!name.trim()} onClick={create}>
                      确认创建
                    </button>
                  </div>
                </div>
              )}
              {step === 5 && (
                <>
                  <p>已创建「{name}」，原题保留在目录里。</p>
                  <BranchesCard branches={[branch]} total={1} raw={JSON.stringify({ ...branch, params }, null, 2)} />
                  <button className="quick" onClick={() => advance(6)}>
                    让 Adam 准备对照评测
                    <Maximize2 />
                  </button>
                </>
              )}
            </>
          )}
        </div>
        <Composer example={step === 1 ? prompt : ''} placeholder="告诉 Adam 要调整什么…" pause={() => advance(step)} send={propose} />
      </aside>
      {modal && (
        <div className="edit-shade" onClick={() => open('')}>
          <div className="edit-modal scroll" role="dialog" aria-label={modal} onClick={(e) => e.stopPropagation()}>
            <h2>
              <span data-orb-seat />
              {modal}
              <button className="icon" title="关闭" onClick={() => open('')}>
                <X />
              </button>
            </h2>
            {modal === '预览题面' ? (
              <>
                <h3>{spec.title}</h3>
                <p>
                  {todo
                    ? `将「测试登录」标为完成，新增待办「录制演示」。${params.cleanup === 'remove' ? '删除' : '保留'}「同步进度」，${params.order === 'pending_first' ? '把未完成任务排在前面，保持同组内的原顺序。' : '保持原有任务的顺序。'}`
                    : spec.description}
                </p>
                {spec.parameters.map((d) => (
                  <div className="row" key={d.name}>
                    {fieldName(d)}
                    <b>{display(d, params[d.name])}</b>
                  </div>
                ))}
              </>
            ) : (
              <>
                <button className="btn" onClick={() => apply(spec.defaults)}>
                  恢复原题
                </button>
                {spec.presets
                  .filter((p) => Object.keys(p.params).length)
                  .map((p) => (
                    <button key={p.id} className="btn" onClick={() => apply({ ...spec.defaults, ...p.params })}>
                      {p.label}
                    </button>
                  ))}
                {saved && (
                  <button className="btn" onClick={() => apply(saved.params)}>
                    <GitBranch />
                    {saved.name}
                  </button>
                )}
              </>
            )}
          </div>
        </div>
      )}
    </>
  )
}
