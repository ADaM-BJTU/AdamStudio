/**
 * Env Studio 正式工作台的根组件。
 * 界面由两块面板组成，都挂在这里、始终同时存在，靠 stores/workspace 里的 evaluating 切换：
 * 环境编辑器（左目录、中间的参数编辑器、右侧的助手）和评测中心。
 * evaluating 为 true 时显示评测中心，环境编辑器整块 inert；
 * 为 false 时反过来。
 * inert 的那一块在样式里是隐藏的，但组件和状态都还在。
 * 顶栏的"环境编辑器 / 评测中心"两个按钮（EvaluationCenter.tsx 里的 Navigation）改的就是这个值。
 *
 * 本文件负责环境编辑器这一半，自上而下：
 * - App：挂两块面板，把地址栏 hash 的变化翻译成 store 状态；
 * - EditorWorkspace：取环境包列表，决定打开哪一个题包，管理左右侧栏的开合；
 * - Workspace：当前题包的编辑页。
 *   它持有草稿（stores/draftStore，每个题包一个 store），把参数发给后端校验，并承载"载入配置 / 载入分支 / 预览题面 / 创建分支"四个对话框；
 * - ConfigPicker、Modal、Loading：对话框的内容和外框。
 * 评测中心那一半在 features/EvaluationCenter.tsx。
 *
 * 核心数据沿这条链向下传：
 *   Package（目录里的一行）→ GET packages/<键> 得到 Spec（manifest）→ createDraft(item, spec) 得到草稿 draft
 *   → Editor 收 spec 与 draft 画出参数；Assistant 收 item、spec、draft；TaskPreview 收 body。
 * 其中 body = { benchmark, task_id, params, parent_branch_id }，
 *   校验（POST compose）、预览题面（POST preview）和创建分支（POST branches，多一个 name）发的都是它。
 *
 * 地址栏只读不写。
 * 打开页面时读一次：#evaluations/<段> 进评测中心（段是批次编号或 history），?benchmark= 指定评测；
 * #editor/<题包键> 由 EditorWorkspace 读取。
 * 之后地址栏再变化会同步进 store，但界面里的操作不会回写地址栏。
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { AnimatePresence, motion } from 'motion/react'
import { AlertCircle, Box, Check, CheckCircle2, ChevronRight, CircleDashed, Eye, FileText, GitBranch, Layers3, LoaderCircle, Plus, Undo2, X } from 'lucide-react'
import { errorText, keyOf, request, taskTitle, type Branch, type Composition, type Package, type Params, type Spec } from './environment'
import { refreshCatalog, showEditor, showRuns, showSetup, useWorkspace } from './stores/workspace'
import { createDraft, loadDraft, type Snapshot, type DraftState } from './stores/draftStore'
import { Assistant } from './features/Assistant'
import { TaskPreview } from './features/TaskPreview'
import { Editor } from './features/Editor'
import { Explorer } from './features/Explorer'
import { EvaluationCenter, Navigation } from './features/EvaluationCenter'
import type { Benchmark } from './features/evaluation'

/**
 * 四个对话框的标题。
 * Workspace 用一个 state 存"当前打开的是哪一个"（undefined 表示都没开），这个类型就是它的取值。
 */
type DialogName = '预览题面' | '创建分支' | '载入配置' | '载入分支'
// 窗口宽度的两个阈值（像素）：不超过 1080 算窄（compact），助手默认收起；不超过 760 更窄（mobile），目录也收起。
const compact = () => window.matchMedia('(max-width: 1080px)').matches
const mobile = () => window.matchMedia('(max-width: 760px)').matches

/**
 * 对话框的外框：原生 <dialog> 的模态方式。
 * busy 为 true（例如正在创建分支）时不响应 Esc、点击遮罩和右上角的关闭按钮，免得请求进行到一半时界面状态被丢掉。
 * 卸载时关闭 dialog。
 * 具体内容作为 children 传入。
 */
function Modal({ title, close, busy, children }: { title: DialogName; close: () => void; busy?: boolean; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const el = ref.current!
    el.showModal()
    return () => el.close()
  }, [])
  return <dialog ref={ref} aria-label={title} onCancel={e => { e.preventDefault(); if (!busy) close() }}
    onClick={e => { if (e.target === ref.current && !busy) close() }}>
    <div className="dialog-body"><div className="panel-head"><h2>{title}</h2><button className="icon" title="关闭" onClick={close} disabled={busy}><X /></button></div>
      <div className="dialog-content scroll">{children}</div>
    </div>
  </dialog>
}

/**
 * "载入配置"对话框的内容：从三种来源里选一个套用到草稿上，怎么套用由 Workspace 传进来的两个回调决定（都会解除锁定，之后都可以撤销）。
 * - 第一行"原题默认值"：调 load()，草稿回到原题默认参数；
 * - "题目预设"：manifest 里 params 与 defaults 不同的预设，点一个就调 preset；
 * - "已有分支"：这道题已创建的分支，点一个就以它为新的基线，调 load(branch)。
 */
function ConfigPicker({ item, spec, load, preset, clearError }: {
  item: Package; spec: Spec; load: (b?: Branch) => void; preset: (p: Spec['presets'][number]) => void; clearError: () => void
}) {
  // 只列出与默认值不同的预设。
  // 例：cancel-async-tasks 有 16 个预设，其中 original 的参数就是默认值，所以这里是 15 个。
  const presets = spec.presets.filter(p => Object.entries(p.params).some(([key, value]) => spec.defaults[key] !== value))
  // 没有可列的预设时，对话框一开始就停在"已有分支"上。
  const [branches, selectBranches] = useState(!presets.length)
  // 分支如果是按某个预设原样创建的（编号是 `<task_id>-<预设 id>`，每个参数都等于"默认值叠加预设参数"），就显示预设名，否则显示分支编号。
  // 例：已有的分支 cancel-async-tasks-package-v1-queued 参数与预设 queued 相同，但编号不是 cancel-async-tasks-queued，所以列表里显示的是编号。
  function branchName(branch: Branch) {
    const match = spec.presets.find(p => branch.branch_id === `${item.task_id}-${p.id}` &&
      Object.entries({ ...spec.defaults, ...p.params }).every(([key, value]) => branch.params[key] === value))
    return match?.label || branch.branch_id
  }
  // 已有分支列表：GET branches/<题包键>。
  // 对话框一打开就取一次，关闭（组件卸载）时中止请求。
  const [rows, set] = useState<Branch[]>()
  const [error, fail] = useState('')
  useEffect(() => {
    const ctl = new AbortController()
    request<Branch[]>('branches/' + keyOf(item), undefined, ctl.signal).then(set).catch(e => { if (!ctl.signal.aborted) fail(errorText(e)) })
    return () => ctl.abort()
  }, [item])
  return <div className="config-picker">
    <button className="option" onClick={() => load()}><Layers3 /><span>原题默认值<small>重置基线并解除锁定，可撤销。</small></span><ChevronRight /></button>
    <div className="segments" role="group" aria-label="配置来源" onClick={clearError}>
      <button aria-pressed={!branches} onClick={() => selectBranches(false)}>题目预设 · {presets.length}</button>
      <button aria-pressed={branches} onClick={() => selectBranches(true)}>已有分支{rows && ` · ${rows.length}`}</button>
    </div>
    <div className="config-options scroll" key={branches ? 'branches' : 'presets'}>
      {branches ? <>
        <p>以所选分支为基线，载入全部参数并解除锁定。后续编辑不影响原分支。</p>
        {error ? <p className="error">{error}</p> : !rows ? <Loading /> : !rows.length ? <p className="empty">还没有创建分支</p> : rows.map(b =>
          // 小字是验收结果和创建日期：accepted 为 null 或缺失（没有验收记录）时显示"未验收"，日期只取 ISO 时间的前 10 位。
          <button key={b.branch_id} className="option" title={b.branch_id} onClick={() => load(b)}>
            <GitBranch /><span>{branchName(b)}<small>{b.accepted == null ? '未验收' : b.accepted ? '验收通过' : '验收未通过'} · {b.created_at?.slice(0, 10)}</small></span><ChevronRight />
          </button>)}
      </> : <>
        <p>{presets.length ? '用预设替换草稿参数，保留当前基线。与锁定项冲突时不会应用。' : '这道题没有其他预设。'}</p>
        {presets.map(p => <button className="option" key={p.id} onClick={() => preset(p)}>
          <span>{p.label || p.id}{p.question && !p.label?.includes(p.question) && <small>{p.question}</small>}</span><ChevronRight />
        </button>)}
      </>}
    </div>
  </div>
}

/** 加载中的占位：一个旋转的图标加"正在加载…"。 */
function Loading() { return <div className="loading" role="status"><LoaderCircle className="spin" />正在加载…</div> }

/** 编辑器和助手共用当前题包的草稿，只有编辑器的校验、弹窗和请求随题包重新初始化。 */
function Workspace({ item, spec, saved, toggleRight }: {
  item: Package; spec: Spec; saved?: Snapshot; toggleRight: () => void
}) {
  // 例：刷新目录会替换 item 对象，但同一份 manifest 仍然对应正在编辑的草稿。
  const useDraft = useMemo(() => createDraft(item, spec, saved), [spec, saved])
  const draft = useDraft()
  useEffect(() => () => useDraft.getState().close(), [useDraft])
  const [toast, setToast] = useState('')
  const timer = useRef<number>(0)
  // 右下角的提示条：3 秒后自动消失；连续提示时重新计时。
  // 组件卸载时清掉计时器。
  function notify(text: string) {
    clearTimeout(timer.current); setToast(text)
    timer.current = window.setTimeout(() => setToast(''), 3000)
  }
  useEffect(() => () => clearTimeout(timer.current), [])
  return <>
    <TaskEditor key={keyOf(item)} {...{ item, spec, draft, toggleRight, notify }} />
    <Assistant {...{ item, draft, spec, notify }} close={toggleRight} applied={() => { if (compact()) toggleRight() }} />
    <AnimatePresence>{toast && <motion.div role="status" className="toast" initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: 6 }}>{toast}</motion.div>}</AnimatePresence>
  </>
}

function TaskEditor({ item, spec, draft, toggleRight, notify }: {
  item: Package; spec: Spec; draft: DraftState; toggleRight: () => void; notify: (text: string) => void
}) {
  // editor 是别的界面或地址栏发来的"在编辑器里打开某题包，可以带着一个分支"的请求；处理在下面 target 那段 effect 里。
  const target = useWorkspace(s => s.editor)
  const [incoming, setIncoming] = useState<Branch>()
  const [description, toggleDescription] = useState(false)
  // modal 是当前打开的对话框（DialogName），undefined 表示都没开。
  const [modal, show] = useState<DialogName>()
  const [modalError, fail] = useState('')
  // creating：创建分支的请求进行中。
  // 期间对话框不允许关闭，也不重复提交。
  const [creating, setCreating] = useState(false)
  // 最近一次校验：连同它对应的请求体 body 一起存。
  // result 是通过时的 Composition，error 是失败时的原因。
  const [validation, setValidation] = useState<{ body: typeof body; result?: Composition; error?: string }>()
  // 发给后端的请求体。
  // useMemo 让参数和基线不变时 body 始终是同一个对象，下面靠对象相等判断校验结果是否过期。
  const body = useMemo(() => ({ benchmark: item.benchmark, task_id: item.task_id, params: draft.params, parent_branch_id: draft.parent }), [item, draft.params, draft.parent])
  // 相对基线有改动的参数个数（也就是带来源标签的参数）。
  const count = Object.keys(draft.sources).length
  const title = taskTitle(spec.title, spec.id)
  // title 被换成题目 ID 时，被替换下来的 title（通常是题面开头）放进折叠的"任务说明"里；与 description 相同时不重复显示。
  const excerpt = title !== spec.title && spec.title !== spec.description ? spec.title : ''
  // body 变了、而存的校验结果还是旧 body 的，这段时间叫 pending：页脚显示"正在校验"，旧结果作废。
  const pending = validation?.body !== body
  const result = pending ? undefined : validation.result
  const error = pending ? '' : validation.error
  const grade = result?.comparability.grading_compatibility
  // 改动的维度里有 comparable_to_parent 为 false 的，后端就给出 comparable_to_parent: false。
  const breaking = result?.comparability.comparable_to_parent === false
  // 草稿一变就重新校验，但先等 180 毫秒：拖动滑块、连续输入会接连产生很多次改动，只校验最后一次。
  // 清理函数取消计时并中止上一次请求，过期的响应不会覆盖新结果（下面还用 signal.aborted 再挡一次）。
  // compose 返回的 params 如果与发出的不同，说明草稿里有在当前模式下不生效的调整（见这里的报错文字）。
  // 这时不采用这份结果而记下错误：页脚显示原因；预览题面和创建分支都要求 result 存在，所以保持禁用。
  useEffect(() => {
    const ctl = new AbortController()
    const timer = setTimeout(async () => {
      try {
        const result = await request<Composition>('compose', body, ctl.signal)
        if (Object.keys(result.params).some(k => body.params[k] !== result.params[k])) {
          throw new Error('部分调整在原题模式下不生效，请切换为生成分支或恢复默认值。')
        }
        if (!ctl.signal.aborted) setValidation({ body, result })
      } catch (e) { if (!ctl.signal.aborted) setValidation({ body, error: errorText(e) }) }
    }, 180)
    return () => { clearTimeout(timer); ctl.abort() }
  }, [body])
  function open(m: DialogName) { fail(''); show(m) }
  // 处理"带着分支打开"的请求：store 里的 editor 是 { key, branch? }，只有指定了分支、题包也是当前这个时才处理。
  // 先取这道题的分支列表：分支已经不存在就只提示"草稿未改动"；草稿有本地改动或有锁定项时，先用"载入分支"对话框确认（载入会替换整个草稿）；否则直接载入。
  // 三种结果都会把 store 里的 editor 清空，同一条请求不会被处理两次。
  // 依赖只有 target 和 item，所以草稿之后的改动不会让这段重新执行。
  useEffect(() => {
    if (!target?.branch || target.key !== keyOf(item)) return
    const ctl = new AbortController()
    request<Branch[]>('branches/' + target.key, undefined, ctl.signal).then(rows => {
      if (ctl.signal.aborted) return
      const found = rows.find(r => r.branch_id === target.branch)
      if (!found) notify('该分支已不可用，草稿未改动')
      else if (count || draft.locked.length) { setIncoming(found); open('载入分支') }
      else draft.fromBranch(found)
      useWorkspace.setState({ editor: undefined })
    }).catch(e => { if (!ctl.signal.aborted) notify(errorText(e)) })
    return () => ctl.abort()
  }, [target, item])
  // Editor 的每个控件都通过它改草稿，改动来源记为 manual。
  // 草稿拒绝时（例如参数被锁定）把原因显示在提示条里。
  function apply(params: Params) {
    try { draft.applyPatch(params, 'manual') } catch (e) { notify(errorText(e)) }
  }
  // "创建分支"对话框的提交：POST branches，请求体是 body 加上分支名 name，后端返回新分支的记录（Branch）。
  // 成功后：草稿以新分支为基线（fromBranch），关闭对话框，提示新分支的编号，
    // 并让目录重新取一次环境包列表（refreshCatalog 使 EditorWorkspace 里的 catalogRevision 加一）。
  // 校验没有通过、正在创建或名字为空时不提交。
  async function create(name: string) {
    if (!result || creating || !name) return
    setCreating(true); fail('')
    try {
      const record = await request<Branch>('branches', { ...body, name })
      draft.fromBranch(record); show(undefined); refreshCatalog(); notify(`已创建 ${record.branch_id}`)
    } catch (e) { fail(errorText(e)) } finally { setCreating(false) }
  }
  return <>
    <header>{/* Navigation 是顶栏左边的品牌和"环境编辑器 / 评测中心"切换按钮，定义在 EvaluationCenter.tsx。 */}
      <Navigation />
      <div className="spacer" />{/* 草稿状态：写不到服务器时是"草稿未保存"；否则显示相对基线有几项本地改动。 */}
      <span className="draft-note"><i className={!draft.saved || count ? 'dirty' : ''} />{!draft.saved ? '草稿未保存' : count ? `本地草稿 · ${count} 项改动` : '本地草稿'}</span>
      <button className="icon undo" title="撤销上一步" onClick={draft.undo} disabled={!draft.history.length}><Undo2 /></button>
      <button className="btn preview" disabled={!result} title="预览题面" onClick={() => open('预览题面')}><Eye /><span>预览题面</span></button>{/* 草稿停在一个分支上、且没有本地改动时，主按钮是"评测此分支"：showSetup 切到评测中心并预填这个分支（范围只有分支）。
          其余情况是"创建分支"，因为评测中心只能运行已经创建的分支。
          两个按钮都要求校验通过（result 存在）。 */}
      {draft.parent && !count ? <button className="btn primary" disabled={!result} onClick={() => showSetup({ benchmark: item.benchmark, branches: [draft.parent!], scope: 'branch' })}>评测此分支<ChevronRight /></button> :
        <button className="btn primary" disabled={!result} onClick={() => open('创建分支')}><Plus />创建分支</button>}
    </header>
    <main>{/* 题头：评测展示名与题目 ID、标题和"载入配置"按钮、一行面包屑（基线、参数个数、"任务说明"的折叠开关、窄窗口下打开助手的按钮），以及折叠起来的任务说明全文。 */}
      <div className="editor-head">
        <div className="brand-sub"><Box />{item.benchmark_label}
          {title !== spec.id && <><ChevronRight /><code title={spec.id}>{spec.id}</code></>}
        </div>
        <div className="title-row"><h1 title={spec.title}>{title}</h1>
          <button className="btn" onClick={() => open('载入配置')}><Layers3 />载入配置</button>
        </div>
        <div className="crumb">
          <div className="baseline" title={draft.parent || '原题默认值'}><GitBranch /><span>{draft.parent || '原题默认值'}</span></div>
          <span>{spec.parameters.length} 项参数</span>
          {(spec.description || excerpt) && <button aria-expanded={description} onClick={() => toggleDescription(!description)}><FileText />任务说明<ChevronRight /></button>}
          <button className="show-right" title="打开助手" onClick={toggleRight}>
            <img src="/adam-assistant.svg" width="20" height="20" alt="" />问助手
          </button>
        </div>
        <div className={'fold ' + (description ? 'open' : '')} inert={!description}><div>
          <div className="brief scroll">
            {title !== spec.id && <code>{spec.id}</code>}
            {excerpt && <p>{excerpt}</p>}
            {spec.description}
          </div>
        </div></div>
      </div>
      <div className="editor-body scroll"><Editor {...{ draft, apply, spec }} /></div>{/* 参数编辑器：按四层分组画出 spec 里的维度，改动都走 apply。
          下面是页脚，也就是校验状态：校验中、失败原因，或"校验通过"加上评分兼容性等级与可比性提示。 */}
      <footer role="status">
        {pending ? <span className="muted"><CircleDashed className="spin" />正在校验</span> : error ? <span className="error"><AlertCircle />{error}</span> : <>
          <span className="valid"><CheckCircle2 />校验通过</span>{/* 评分兼容性等级来自 compose 的 comparability.grading_compatibility；C 用警告色，另外两级用普通样式。 */}
          {grade && <span className={grade === 'C' ? 'warning' : 'grade'}>评分兼容性 {grade} · {({ A: '原评分不变', B: '需重算期望结果', C: '评分规则改变' })[grade]}</span>}
          {breaking && <span className="warning">与基线不可直接比较</span>}
        </>}
      </footer>
    </main>{/* 四个对话框共用一个 Modal，内容按 modal 选。 */}
    {modal && <Modal title={modal} busy={creating} close={() => show(undefined)}>{/* "载入分支"：带着分支打开、而草稿又有改动或锁定项时的确认。
        选"载入分支"会替换整个草稿。 */}
      {modal === '载入分支' && incoming && <><p>载入 {incoming.branch_id} 将替换当前草稿并解除锁定，可撤销。</p>
        <div className="actions"><button className="btn" onClick={() => show(undefined)}>保留草稿</button><button className="btn primary" onClick={() => { draft.fromBranch(incoming); show(undefined) }}>载入分支</button></div></>}{/* "载入配置"：ConfigPicker 的两个回调。
          load 载入一个分支（不带参数就是原题默认值）作为新基线；preset 把"默认值叠加预设参数"整组套到草稿上、保留当前基线。
          与锁定项冲突时草稿会整组拒绝，原因显示在对话框里。 */}
      {modal === '载入配置' && <ConfigPicker item={item} spec={spec} clearError={() => fail('')}
        load={branch => { draft.fromBranch(branch); show(undefined); notify('已载入基线，可撤销') }}
        preset={p => {
          try { draft.applyPatch({ ...spec.defaults, ...p.params }, 'preset'); show(undefined); notify(`已载入 ${p.label || p.id}`) }
          catch (e) { fail(errorText(e)) }
        }} />}{/* "预览题面"：TaskPreview（features/TaskPreview.tsx）按 body 取题面并生成中文解读。
          key 绑定草稿的 revision，草稿每改一次就重新挂载、重新取。 */}
      {modal === '预览题面' && <TaskPreview key={draft.revision} body={body} />}{/* "创建分支"：只有一个分支名输入框，提交时去掉首尾空白后交给 create。 */}
      {modal === '创建分支' && <form onSubmit={e => { e.preventDefault(); create(String(new FormData(e.currentTarget).get('name')).trim()) }}>
        <p>从「{draft.parent || '原题默认值'}」创建独立分支，包含 {count} 项改动。不会覆盖已有分支。</p>
        {breaking && <p className="warning">评分口径与基线不可直接比较。</p>}{/* 前端先用 pattern 挡一道：以字母或数字开头，只用英文、数字、点、下划线和短横线；后端用同一条规则再校验一次。 */}
        <label>分支名称<input name="name" placeholder="例如 threshold-v2" required autoFocus disabled={creating} pattern="[a-zA-Z0-9][a-zA-Z0-9_.\-]*" title="以字母或数字开头，可使用英文、数字、点、下划线和短横线" /></label>
        <div className="actions"><button className="btn" type="button" disabled={creating} onClick={() => show(undefined)}>取消</button><button disabled={!result || creating} className="btn primary">{creating ? <LoaderCircle className="spin" /> : <Check />}确认创建</button></div>
      </form>}{/* 对话框里的错误（例如创建分支被后端拒绝）：打开对话框时清空，失败时由 fail 写入。 */}
      {modalError && <p role="alert" className="error">{modalError}</p>}
    </Modal>}
  </>
}

/**
 * 根组件。
 * evaluating 为 true 显示评测中心，否则显示环境编辑器；另一块只是 inert 加隐藏，状态都还在。
 *
 * 地址栏的 hash 只在这里翻译：每次 hashchange 时，#evaluations/<段> 交给 showRuns（进评测中心的某一批次；没有段是配置页，段为 history 是运行记录），
 *   其余一律去掉 #editor/ 前缀后交给 showEditor。
 * 所以不认识的 hash 也会回到编辑器；
 * 题包键在列表里找不到时，由 EditorWorkspace 落到默认题包。
 * 挂载时不主动读 hash：初始状态由 stores/workspace 在创建 store 时读一次，#editor/ 后面的键由 EditorWorkspace 读。
 */
export default function App() {
  const evaluating = useWorkspace(s => s.evaluating)
  useEffect(() => {
    function handleLink() {
      const hash = location.hash.split('?')[0]
      if (hash.startsWith('#evaluations')) showRuns(hash.split('/')[1] || '')
      else showEditor(hash.slice('#editor/'.length))
    }
    window.addEventListener('hashchange', handleLink)
    return () => window.removeEventListener('hashchange', handleLink)
  }, [])
  return <>
    <div className="workspace-pane editor-pane" inert={evaluating}><EditorWorkspace /></div>
    <div className="workspace-pane evaluation-pane" inert={!evaluating}><EvaluationCenter /></div>
  </>
}

/**
 * 环境编辑器这块面板：左边目录 Explorer，中间当前题包的编辑页 Workspace，外加一个只在窄窗口下出现的遮罩按钮。
 *
 * 打开哪个题包在下面取列表的 effect 里决定，依次取第一个找得到的：
 *   1. store 里的 editor.key（别的界面或地址栏刚指定的题包）；
 *   2. 上次选中的题包（重新取列表之后保持不动）；
 *   3. 地址栏 #editor/ 后面的键；
 *   4. localStorage 的 studio:recent（上次打开的题包键）；
 *   5. 列表的第一项。
 * 列表为空时整块面板显示"没有可用的环境包"。
 */
function EditorWorkspace() {
  // editor：store 里"要打开的题包"；catalogRevision：需要重新取环境包列表时加一（创建分支、接入新评测之后）。
  const editor = useWorkspace(s => s.editor)
  const catalogRevision = useWorkspace(s => s.catalogRevision)
  const [items, setItems] = useState<Package[]>([])
  // current 是选中的题包键，loaded 是已经取到 manifest 的那个题包。
  // 两者不同说明正在切换。
  const [current, setCurrent] = useState('')
  // saved 是服务器上保存过的这道题的草稿（draftStore.ts 的 loadDraft），和清单一起取回，没有时缺省。
  const [loaded, setLoaded] = useState<{ key: string; spec: Spec; first: boolean; saved?: Snapshot }>()
  const [error, fail] = useState('')
  // 左目录、右助手是否展开。
  // 宽窗口下两边默认都展开；不超过 760 时目录收起，不超过 1080 时助手收起。
  const [left, setLeft] = useState(() => !mobile())
  const [right, setRight] = useState(() => !compact())
  // "打开助手面板"的一次性请求：评测中心顶栏的助手光球写进工作区（openAssistant），这里把右侧面板展开后清掉它。
  const openAssistant = useWorkspace(s => s.openAssistant)
  useEffect(() => {
    if (!openAssistant) return
    setRight(true)
    useWorkspace.setState({ openAssistant: false })
  }, [openAssistant])
  const item = items.find(t => keyOf(t) === loaded?.key)
  // 切换题包期间把编辑页设为 inert 并标记 aria-busy，旧的编辑页不能再操作。
  const loading = current !== loaded?.key
  // 窗口宽度跨过阈值时重设两侧栏的开合；Esc 在没有对话框打开时收起窄窗口下的侧栏。
  useEffect(() => {
    const narrow = matchMedia('(max-width: 1080px)'), phone = matchMedia('(max-width: 760px)')
    function resize() { setRight(!compact()); setLeft(!mobile()) }
    function onEscape(e: KeyboardEvent) {
      if (e.key !== 'Escape' || document.querySelector('dialog[open]')) return
      if (mobile()) setLeft(false)
      if (compact()) setRight(false)
    }
    narrow.addEventListener('change', resize); phone.addEventListener('change', resize); window.addEventListener('keydown', onEscape)
    return () => { narrow.removeEventListener('change', resize); phone.removeEventListener('change', resize); window.removeEventListener('keydown', onEscape) }
  }, [])
  // 取环境包列表（GET packages），再按上面的顺序选出要打开的题包。
  // localStorage 不可用（例如隐私模式）时，读和写都被忽略，当作没有"上次打开"。
  useEffect(() => {
    request<Package[]>('packages').then(list => {
      if (!list.length) throw new Error('没有可用的环境包')
      let recent = ''
      try { recent = localStorage.getItem('studio:recent') || '' } catch { /* session only */ }
      // 优先级依次是：store 指定的题包、上次选中的题包、地址栏 #editor/ 后面的键、上次打开的题包，最后是列表第一项。
      const linked = editor?.key || current || (location.hash.startsWith('#editor/') ? location.hash.slice('#editor/'.length) : '')
      const item = list.find(t => keyOf(t) === linked) || list.find(t => keyOf(t) === recent) || list[0]
      setItems(list); setCurrent(keyOf(item))
    }).catch(e => fail(errorText(e)))
  }, [catalogRevision])
  // 目录自动跟上服务端：页面可见时每 10 秒对一次可以运行的评测清单（GET evaluations/benchmarks），和上一次不一样就让目录重取（refreshCatalog）。
  // 例：助手接入了一个新评测，登记之后 Studio 自己加载它，10 秒内左边目录里就多出这个评测，不用刷新页面；新建分支仍走原来的 refreshCatalog。
  useEffect(() => {
    let last = ''
    const timer = setInterval(() => {
      if (document.hidden) return
      request<Benchmark[]>('evaluations/benchmarks').then(list => {
        const now = JSON.stringify(list)
        // 第一次只记下清单的样子，不触发重取：页面刚打开时目录已经取过一遍。
        if (last && last !== now) refreshCatalog()
        last = now
      }).catch(() => { /* 这一次没对上就等下一次，不打扰用户 */ })
    }, 10000)
    return () => clearInterval(timer)
  }, [])
  // editor 指定的题包在列表里时切过去，并清掉已有的错误提示。
  useEffect(() => {
    if (editor?.key && items.some(t => keyOf(t) === editor.key)) { fail(''); setCurrent(editor.key) }
  }, [editor, items])
  // 选中的题包变化后取它的 manifest（GET packages/<题包键>）和服务器上保存的草稿（GET drafts/<题包键>），两个请求同时发。
  // 请求返回前又切了题包的话，清理函数会中止它，过期的 manifest 不会写进 loaded；成功后把这个题包键记为"上次打开"。
  // first 只在第一次取到时为 true。草稿取不到（没保存过、一时读不到）不影响打开这道题：它按新草稿打开。
  useEffect(() => {
    if (!current || current === loaded?.key) return
    const ctl = new AbortController()
    Promise.all([request<Spec>('packages/' + current, undefined, ctl.signal), loadDraft(current, ctl.signal)]).then(([data, saved]) => {
      if (ctl.signal.aborted) return
      setLoaded(previous => ({ key: current, spec: data, saved, first: !previous }))
      try { localStorage.setItem('studio:recent', current) } catch { /* session only */ }
    }).catch(e => { if (!ctl.signal.aborted) fail(errorText(e)) })
    return () => ctl.abort()
  }, [current, loaded?.key])
  // 在目录里选一项：窄窗口下顺手收起目录；点的是当前题包就不动；否则清掉 store 里的 editor 和错误，切换题包。
  function select(key: string) {
    if (mobile()) setLeft(false)
    if (key === current) return
    useWorkspace.setState({ editor: undefined })
    fail(''); setCurrent(key)
  }
  // studio 上的 left / right 两个类控制目录和助手是否展开。
  // 取列表失败时显示原因和"重新加载"；题包的 manifest 还没到时显示加载中。
  // data-entry 只在第一次取到 manifest 时出现，样式用它给助手的欢迎区播放一次入场动画。
  return <div className={`studio ${left ? 'left' : ''} ${right ? 'right' : ''}`}>{/* 左目录：传入整个列表、当前题包键和选择回调；shown 与 toggle 控制展开。 */}
    <Explorer {...{items, current, select}} shown={left} toggle={() => setLeft(v => !v)} />
    {error ? <main className="fallback"><div className="empty"><p className="error">{error}</p><button className="btn" onClick={() => location.reload()}>重新加载</button></div></main>
      : item && loaded ? <div className="workspace" data-entry={loaded.first || undefined} inert={loading} aria-busy={loading}>
        <Workspace item={item} spec={loaded.spec} saved={loaded.saved} toggleRight={() => setRight(!right)} />
      </div> : <main className="fallback"><Loading /></main>}{/* 窄窗口下侧栏展开时盖在编辑页上的遮罩：点一下收起助手（不超过 1080）和目录（不超过 760）。 */}
    <button className="scrim" aria-label="收起侧栏" onClick={() => { if (compact()) setRight(false); if (mobile()) setLeft(false) }} />
  </div>
}
