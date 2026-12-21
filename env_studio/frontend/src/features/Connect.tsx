/**
 * /connect：给 adam 助手连接模型服务的页面。它是工作台之外的一个独立路径，main.tsx 按地址栏里的路径决定画工作台（App）还是画这一页。
 * 后端是 env_studio/backend/opencode/connect.py，用到的接口（路径是 /api/ 之后的）：
 *
 *   GET  connect                                      → Overview   页面的全部起始数据：已连接的服务、可以连接的内置服务、进行中的登录
 *   POST connect/probe       {base_url, api_key, …}  → Probed     拉取一个接口的模型清单
 *   POST connect/custom      {name, base_url, protocol, …} → …    保存一个自定义接口
 *   POST connect/key         {integration, key, …}   → …          用 API Key 连接一个内置服务，带着它此刻可用的模型
 *   POST connect/select      {provider, model, …}    → …          选好一个模型，之后 Adam 用它
 *   POST connect/oauth/start {integration, method}   → Started    发起登录授权
 *   GET  connect/oauth/status?integration=&attempt=  → Outcome    一次登录的状态
 *   POST connect/oauth/complete {integration, attempt, code} → Outcome
 *   POST connect/oauth/cancel {integration, attempt} → …          放弃一次登录
 *   POST connect/remove      {provider}              → Overview   移除一个服务
 *   POST connect/web         {enabled, api_key?}     → {web, check?}  开启或关闭联网检索（Exa 的搜索和读网页）；填了密钥时后端先向 Exa 验证它
 *
 * 页面分两块：
 * 1. 已连接的服务：配置里启用的每个服务一行，带着它此刻可用的模型；在这里给 Adam 换模型，或者移除它；
 * 2. 添加一个服务，三种方式各一个标签页：
 *    - 登录授权：选服务，发起后在新标签页打开授权页面，页面每两秒问一次状态；
 *    - API Key：选服务、填密钥。密钥只发到 Studio 后端，由它写进 .env，页面不保存；
 *    - 自定义接口：填 Base URL 和 API Key，选接口协议（Chat Completions 或 Responses API），点"拉取模型"看它有哪些模型，选一个保存。
 * 选模型都用同一组控件（ModelList、Picker）：筛选、选中，有推理档位的再选一档。
 * 服务商和模型的名字都来自后端（它读助手服务自己的清单），这个文件里不写任何一家。
 */
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { AnimatePresence, motion } from 'motion/react'
import { ArrowLeft, Check, ExternalLink, LoaderCircle, RefreshCw, Search, TriangleAlert, Unplug } from 'lucide-react'
import { Choice } from './Choice'
import { errorText, request } from '../environment'
import './connect.css'

/** 服务自己的清单里，一种连接方式要填的一个字段（例：资源名、账号）。有 options 的用下拉选，when 是"什么时候才填"的条件。 */
type Field = {
  key: string; title?: string; description?: string; required?: boolean; placeholder?: string; default?: string
  options?: { value: string; label: string; description?: string }[]; when?: { key: string; op: string; value: string }[]
}
/** 一种连接方式：label 是服务给的叫法（例："Sign in with …"），fields 是要填的字段。 */
type Way = { id: string | null; label: string; fields: Field[] }
/** 可以连接的内置服务：logins 是它的登录授权方式，key 是它的 API Key 方式（没有时是 null）。 */
type Service = { id: string; name: string; enabled: boolean; logins: Way[]; key: Way | null }
/** 一个服务此刻可用的一个模型：id 是它在配置里的键，model_id 是接口认它的名字，variants 是推理档位（从低到高），context、output 是上下文窗口和最大输出（tokens）。 */
type Model = { provider: string; id: string; model_id: string; name: string; variants: string[]; context?: number | null; output?: number | null }
/** 选中的模型：providerID 是服务名，variant 是推理档位（不写就是服务的默认档位）。 */
type ModelRef = { providerID: string; id: string; variant?: string }
/** 配置里启用的一个服务。kind：custom 自定义接口、key 用 API Key 连的、login 登录授权连的、none 启用了但还没有凭据；protocol 是自定义接口的协议。 */
type Channel = {
  id: string; name: string; kind: 'custom' | 'key' | 'login' | 'none'; protocol?: Protocol; base_url?: string | null; has_key: boolean; through_proxy: boolean
  logins: { id?: string; label: string; method?: string }[]; default: boolean; models: Model[]
}
/** 联网检索的状态。enabled：配置里登记着联网服务；has_key：这台机器上有它的密钥；in_file：密钥在项目的 .env 里；
 *  status：助手服务报告的连接情况（例：connected、failed），error 是它给的失败原因，没开启或还没报告时都是 null。
 *  连上只说明够得着 Exa，密钥对不对是保存时另发一次搜索验证的（见 setWeb）。 */
type Web = { enabled: boolean; has_key: boolean; in_file: boolean; status: string | null; error: string | null }
/** GET connect 的返回。default 是配置里的默认模型（<服务>/<模型>#<档位>），problem 是助手服务起不来时的原因，pending 是进行中的登录，web 是联网检索的状态。 */
type Overview = {
  default: string | null; proxy: boolean; login: boolean; problem: string
  pending: { integration: string; attempt: string; url: string; instructions: string; paste: boolean }[]
  channels: Channel[]; services: Service[]; web: Web
}
/** 拉取模型清单的返回：models 是 [{ id, name, owner }]。 */
type Probed = { endpoint: string; count: number; truncated: boolean; models: { id: string; name: string; owner: string }[] }
/** 发起登录的返回：url 是要在浏览器里打开的授权地址；paste 为真时登录完成后要把地址栏里的地址交回来。 */
type Started = { attempt: string; integration: string; url: string; instructions: string; paste: boolean; mode: string; proxy: boolean }
/** 一次登录的状态：status 是 pending（进行中），或者终态 complete、failed、expired、cancelled；登录成功时带着这个服务的模型。 */
type Outcome = { status: string; message?: string; models?: Model[] }
type Tab = 'login' | 'key' | 'custom'
/** 自定义接口的协议：chat 是 Chat Completions（任何 OpenAI 兼容的接口），responses 是 Responses API。后端按它决定助手服务用哪个包连这条通道。 */
type Protocol = 'chat' | 'responses'

/** tokens 数的写法：一万以上写成"12.8 万"，其余原样。例：128000 → "12.8 万"，4096 → "4,096"。 */
const count = (n: number) => n >= 10000 ? `${(n / 10000).toFixed(1).replace(/\.0$/, '')} 万` : n.toLocaleString()
/** 连接方式在页面上的叫法。 */
const kinds: Record<Channel['kind'], string> = { custom: '自定义接口', key: 'API Key', login: '登录授权', none: '未连接' }
/** 一次登录的结果在页面上的叫法。 */
const settled: Record<string, string> = {
  complete: '登录成功，这个服务已经连上。', connected: '登录成功，这个服务已经连上。',
  failed: '没有连上。', expired: '这次登录过了有效期，请重新发起。', cancelled: '这次登录已经取消。',
}
/** 把配置里的默认模型拆开：<服务>/<模型>#<档位>。例："office/vendor-alpha-1#high" → { provider: 'office', id: 'vendor-alpha-1', variant: 'high' }。 */
function split(model: string) {
  const [provider = '', id = '', variant] = model.split(/[/#]/)
  return { provider, id, variant }
}

/** 一列可单选的行：左边是名字、等宽字体的名字和小字说明，选中的那行打勾。行多时上面带一个筛选框。 */
function ModelList({ rows, value, pick, label, empty }: {
  rows: { id: string; name: string; code?: string; detail?: string }[]; value?: string; pick: (id: string) => void; label: string; empty: string
}) {
  const [filter, setFilter] = useState('')
  const needle = filter.trim().toLowerCase()
  const shown = rows.filter(row => !needle || `${row.id} ${row.name}`.toLowerCase().includes(needle))
  return <>
    {rows.length > 8 && <div className="search connect-filter"><Search /><input aria-label={label} placeholder={`在 ${rows.length} 个里筛选`} value={filter}
      onChange={e => setFilter(e.target.value)} /></div>}
    <div className="connect-models scroll" role="radiogroup" aria-label={label}>
      {shown.map(row => <button key={row.id} className="connect-model" role="radio" aria-checked={row.id === value} onClick={() => pick(row.id)}>
        <span><strong>{row.name}</strong>{row.code && <code>{row.code}</code>}{row.detail && <small>{row.detail}</small>}</span>
        {row.id === value && <Check />}
      </button>)}
      {!shown.length && <p className="empty">{rows.length ? '没有匹配的' : empty}</p>}
    </div>
  </>
}

/**
 * 从一个服务可用的模型里选一个：选中的模型有推理档位时，下面再多一个下拉，不选就是服务的默认档位。
 * 只负责选，提交由调用方做。
 */
function Picker({ models, picked, pick }: { models: Model[]; picked: ModelRef | undefined; pick: (ref: ModelRef) => void }) {
  const current = models.find(model => model.id === picked?.id && model.provider === picked.providerID)
  return <>
    <ModelList label="模型" rows={models.map(model => ({ id: model.id, name: model.name, code: model.model_id !== model.name ? model.model_id : undefined,
      // 小字：窗口、推理档位数；模型的键和接口认它的名字不一样时（例：名字里带斜杠，键里换成了短横线）也写出来。
      detail: [model.context && `${count(model.context)} tokens 上下文`, model.variants.length ? `${model.variants.length} 档推理强度` : '',
        model.id !== model.model_id ? `配置里的键 ${model.id}` : ''].filter(Boolean).join(' · ') }))}
      value={current?.id} empty="这个服务现在没有可用的模型"
      pick={id => {
        // 换到另一个模型时推理档位尽量沿用；它没有这一档时用它最高的那一档（服务默认用的也是这一档）。
        const next = models.find(model => model.id === id)!
        const variant = next.variants.includes(picked?.variant ?? '') ? picked!.variant : next.variants.at(-1)
        pick({ providerID: next.provider, id: next.id, ...(variant ? { variant } : {}) })
      }} />
    {current && current.variants.length > 0 && <div className="connect-inline"><span>推理档位</span>
      <Choice label="推理档位" value={picked?.variant ?? 'default'} change={variant => pick({ providerID: current.provider, id: current.id, ...(variant === 'default' ? {} : { variant }) })}
        options={[{ value: 'default', label: '服务的默认档位' }, ...current.variants.map(variant => ({ value: variant, label: variant }))]} />
    </div>}
  </>
}

/** 选好模型之后提交：按钮在这里，选中的模型和它所在的服务由调用方给出。using 是提交期间按钮上的文字。 */
function Choose({ models, picked, pick, use, using }: {
  models: Model[]; picked: ModelRef | undefined; pick: (ref: ModelRef) => void; use: () => void; using: string
}) {
  const ready = !!picked && models.some(model => model.id === picked.id && model.provider === picked.providerID)
  return <>
    <Picker models={models} picked={ready ? picked : undefined} pick={pick} />
    <div className="connect-actions"><button className="btn primary" disabled={!ready || !!using} onClick={use}>{using || '使用这个模型'}</button></div>
  </>
}

/** 一种连接方式除密钥外还要填的字段：有选项的用下拉，其余用输入框；when 的条件不成立时不显示（它的值也不会发出去）。 */
function Answers({ fields, values, set }: { fields: Field[]; values: Record<string, string>; set: (values: Record<string, string>) => void }) {
  return <>{fields.map(field => {
    // 字段的显示条件：when 里的每个条件都成立（例：选了"企业版"才填企业地址）；条件里提到的字段还没填时按它的默认值算。
    const shown = (field.when || []).every(term => (values[term.key] ?? fields.find(item => item.key === term.key)?.default ?? '') === term.value)
    if (!shown) return null
    const value = values[field.key] ?? field.default ?? ''
    return <label key={field.key}>{field.title || field.key}{field.required && ' *'}{field.description && <small className="connect-note"> {field.description}</small>}
      {field.options?.length ? <div className="connect-choice"><Choice label={field.title || field.key} value={value} change={next => set({ ...values, [field.key]: next })}
        options={field.options.map(option => ({ value: option.value, label: option.label, detail: option.description }))} /></div>
        : <input value={value} placeholder={field.placeholder} onChange={e => set({ ...values, [field.key]: e.target.value })} />}
    </label>
  })}</>
}

/** 确认框：原生 <dialog> 的模态方式（和工作台的对话框一样），标题、正文和确认按钮的文字由调用方给出。 */
function Confirm({ title, children, remove, close, busy }: { title: string; children: ReactNode; remove: () => void; close: () => void; busy: string }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => { const el = ref.current!; el.showModal(); return () => el.close() }, [])
  return <dialog ref={ref} aria-label={title} onCancel={e => { e.preventDefault(); if (!busy) close() }} onClick={e => { if (e.target === ref.current && !busy) close() }}>
    <div className="dialog-body"><div className="dialog-content">
      <h2><Unplug />{title}</h2>
      <div className="connect-dialog-text">{children}</div>
      <div className="actions"><button className="btn" onClick={close} disabled={!!busy}>取消</button>
        <button className="btn primary" onClick={remove} disabled={!!busy}>{busy || '移除'}</button></div>
    </div></div>
  </dialog>
}

/** /connect 页面。 */
export function Connect() {
  const [data, setData] = useState<Overview | null>(null)
  // 取数或保存失败的原因，显示在页面顶部；busy 是正在做的事，显示在触发它的按钮上，期间别的按钮都不能点。
  const [failure, setFailure] = useState('')
  const [busy, setBusy] = useState('')
  const [toast, setToast] = useState('')
  const [tab, setTab] = useState<Tab>('login')
  // 已连接的服务里正在选模型的那一个，和选中的模型。
  const [picking, setPicking] = useState('')
  const [picked, setPicked] = useState<ModelRef>()
  // 要移除的服务：记着它时弹出确认框。
  const [removing, setRemoving] = useState<Channel | null>(null)
  // 登录授权：选中的服务和登录方式、填的字段、进行中的登录和它的结果。
  const [loginService, setLoginService] = useState('')
  const [loginWay, setLoginWay] = useState('')
  const [loginValues, setLoginValues] = useState<Record<string, string>>({})
  const [login, setLogin] = useState<Started | null>(null)
  const [outcome, setOutcome] = useState<Outcome | null>(null)
  const [pasted, setPasted] = useState('')
  // API Key：筛选词、选中的服务、密钥和别的字段；刚连上的服务的模型和选中的模型。
  const [keyFilter, setKeyFilter] = useState('')
  const [keyService, setKeyService] = useState('')
  const [keyValue, setKeyValue] = useState('')
  const [keyValues, setKeyValues] = useState<Record<string, string>>({})
  const [keyed, setKeyed] = useState<Model[] | null>(null)
  // 刚连上的服务（API Key 或登录授权）里选中的模型：两种方式的标签页不会同时用，共用一个。
  const [fresh, setFresh] = useState<ModelRef>()
  // 自定义接口的表单、拉取到的模型清单。
  const [form, setForm] = useState({ name: '', label: '', base_url: '', protocol: 'chat' as Protocol, api_key: '', proxy: false, model: '', context: '', output: '', use: true })
  const [probed, setProbed] = useState<Probed | null>(null)
  // 联网检索：页面里填的 Exa 的 API Key（只发到 Studio 后端，由它写进 .env，页面不保存）。
  const [webKey, setWebKey] = useState('')
  const timer = useRef<number>(0)

  async function refresh() { setData(await request<Overview>('connect')) }
  // 做一件要等后端的事：期间按钮上显示 label；失败时把原因显示在页面顶部。
  async function run<T>(label: string, action: () => Promise<T>): Promise<T | undefined> {
    setBusy(label); setFailure('')
    try { return await action() } catch (e) { setFailure(errorText(e)) } finally { setBusy('') }
  }
  // 页面底部的提示条：四秒后自动消失；连续提示时重新计时。
  function notify(text: string) {
    clearTimeout(timer.current); setToast(text)
    timer.current = window.setTimeout(() => setToast(''), 4000)
  }
  useEffect(() => {
    document.title = '连接模型服务 · Adam Studio'
    const ctl = new AbortController()
    request<Overview>('connect', undefined, ctl.signal).then(setData).catch(e => { if (!ctl.signal.aborted) setFailure(errorText(e)) })
    return () => { ctl.abort(); clearTimeout(timer.current) }
  }, [])

  // 页面刷新后接着等上一次发起的登录：后端记着进行中的尝试（Overview 的 pending）。
  useEffect(() => {
    if (login || outcome || !data?.pending.length) return
    const { integration, attempt, url, instructions, paste } = data.pending[0]
    setLogin({ integration, attempt, url, instructions, paste, mode: 'auto', proxy: data.proxy })
  }, [data, login, outcome])
  // 登录进行中：每两秒问一次状态，到了终态就停下并刷新页面数据（这时服务重启过，服务的模型清单变了）。
  useEffect(() => {
    if (!login || outcome) return
    let stop = false, misses = 0
    const ask = async () => {
      try {
        const result = await request<Outcome>(`connect/oauth/status?integration=${encodeURIComponent(login.integration)}&attempt=${encodeURIComponent(login.attempt)}`)
        if (stop) return
        misses = 0
        if (result.status !== 'pending') { setOutcome(result); void refresh().catch(e => setFailure(errorText(e))) }
      } catch (e) {
        // 服务正在重启时会有一两次问不到，接着问；连续问不到五次才停下，把原因显示出来。
        if (stop || ++misses < 5) return
        setOutcome({ status: 'cancelled', message: errorText(e) }); void refresh().catch(() => {})
      }
    }
    const clock = window.setInterval(() => void ask(), 2000)
    return () => { stop = true; window.clearInterval(clock) }
  }, [login, outcome])

  const services = data?.services ?? []
  const channels = data?.channels ?? []
  const web = data?.web
  const loginServices = services.filter(service => service.logins.length)
  const keyServices = services.filter(service => service.key)
  const needle = keyFilter.trim().toLowerCase()
  const keyOptions = keyServices.filter(service => !needle || `${service.id} ${service.name}`.toLowerCase().includes(needle))
  const service = loginServices.find(item => item.id === loginService)
  const way = service?.logins.find(item => item.id === loginWay) ?? service?.logins[0]
  const keyedService = services.find(item => item.id === keyed?.[0]?.provider)
  // 自定义接口的名字对上一条已经保存的通道时，密钥留空就是沿用之前的那一把。
  const saved = data?.channels.find(channel => channel.id === form.name.trim())
  const now = data?.default ? split(data.default) : undefined
  const nowModel = now && data?.channels.find(channel => channel.id === now.provider)?.models.find(model => model.id === now.id)

  // 给 Adam 换模型：把选中的模型交给后端，它写进配置并记为用户上次的选择，新开的对话立即用上。
  async function useModel(ref: ModelRef | undefined, label: string, done: () => void) {
    if (!ref) return
    await run(label, async () => {
      await request('connect/select', { provider: ref.providerID, model: ref.id, variant: ref.variant ?? '' })
      done()
      await refresh()
      notify(`Adam 现在使用 ${ref.id}`)
    })
  }

  // 开启或关闭联网检索：后端保存密钥、改配置并让助手服务重启。填了密钥时后端先向 Exa 发一次搜索验证它，不对就报错、什么都不保存；
  // 验证不了（连不上 Exa 之类）时照样保存，回一句说明。开启之后服务要几秒才连上，这里接着读几次状态，直到它报告连接情况。
  async function setWeb(enabled: boolean) {
    await run(enabled ? '正在开启…' : '正在关闭…', async () => {
      const reply = await request<{ web: Web; check: string | null }>('connect/web', { enabled, api_key: enabled ? webKey : '' })
      setWebKey('')
      if (reply.check) notify(reply.check)
      let current = await request<Overview>('connect')
      for (let tries = 0; enabled && !current.web.status && tries < 8; tries++) {
        await new Promise<void>(resolve => window.setTimeout(resolve, 2000))
        current = await request<Overview>('connect')
      }
      setData(current)
    })
  }

  /** 已连接的服务里的一行：名字、连接方式和状态，右边是操作；正在选模型的那一行下面展开模型列表。 */
  function row(channel: Channel) {
    // 状态：有多少模型可用，以及密钥、登录、接口地址的情况。
    const status = channel.models.length ? `${channel.models.length} 个模型可用` : '没有可用模型'
    const detail = [
      channel.kind === 'custom' && channel.base_url,
      // Chat Completions 是自定义接口的默认协议，不用写出来；走 Responses API 的要让人看得出这条通道和别的不同。
      channel.kind === 'custom' && channel.protocol === 'responses' && 'Responses API',
      channel.kind === 'key' && (channel.has_key ? '密钥已保存' : '.env 里没有它的密钥'),
      channel.kind === 'login' && channel.logins.map(item => item.label).filter(Boolean).join('、'),
      channel.kind === 'none' && '启用了，但还没有凭据：在下面重新连接一次',
      channel.through_proxy && '经代理',
    ].filter(Boolean).join(' · ')
    return <div className="channel" key={channel.id} data-kind={channel.kind}>
      <div className="channel-main">
        <div className="channel-name"><strong>{channel.name}</strong><span className="badge">{kinds[channel.kind]}</span>
          {channel.default && <span className="badge current"><Check />Adam 在用</span>}</div>
        <small className={channel.models.length ? '' : 'warning'}>{status}{detail && ` · ${detail}`}</small>
      </div>
      <div className="channel-actions">
        {!!channel.models.length && <button className="btn" disabled={!!busy} onClick={() => { setPicking(picking === channel.id ? '' : channel.id); setPicked(undefined) }}>
          {picking === channel.id ? '收起模型' : '选择模型'}</button>}
        {channel.kind === 'custom' && <button className="btn" disabled={!!busy} onClick={() => {
          setForm({ ...form, name: channel.id, label: channel.name === channel.id ? '' : channel.name, base_url: channel.base_url ?? '', protocol: channel.protocol ?? 'chat' }); setProbed(null); setTab('custom')
        }}>添加模型</button>}
        <button className="btn" disabled={!!busy} onClick={() => setRemoving(channel)}>移除</button>
      </div>
      {picking === channel.id && <div className="channel-picker"><Choose models={channel.models} picked={picked} pick={setPicked}
        use={() => void useModel(picked, '正在保存…', () => setPicking(''))} using={busy} /></div>}
    </div>
  }

  return <div className="studio connect">
    <header>
      <a className="brand" href="/" title="回到工作台"><img src="/adam-studio.svg?v=wordmark" width="136" height="18" alt="Adam Studio" /></a>
      <span className="brand-sub">连接模型服务</span>
      <div className="spacer" />
      <a className="btn" href="/"><ArrowLeft />回到工作台</a>
    </header>
    <main className="connect-page">
      <section className="connect-head">
        <h1>连接模型服务</h1>
        <p>给 Adam 助手接上模型：用账号登录授权，填一个 API Key，或者接一个自定义接口（OpenAI 兼容的 Chat Completions，或 Responses API）。选好模型后，新开的对话立即用它。</p>
        <p className="connect-now">{now && nowModel
          ? <>Adam 现在使用 <strong>{nowModel.name}</strong>（{now.provider}{now.variant && ` · ${now.variant}`}）</>
          : <>Adam 还没有可用的模型：先在下面连接一个服务。</>}</p>
      </section>

      {failure && <p className="connect-problem error" role="alert"><TriangleAlert />{failure}</p>}
      {data?.problem && <p className="connect-problem warning" role="alert"><TriangleAlert />
        助手服务现在起不来，下面的清单可能是空的：{data.problem} 自定义接口那一路用不到它，仍然可以保存。</p>}
      {data?.login && !data.pending.length && <p className="connect-problem warning" role="alert"><TriangleAlert />
        助手服务此刻带着代理运行（上一次登录授权留下的），它空闲下来后会自动恢复。
        <button className="btn" disabled={!!busy} onClick={() => void run('正在恢复…', async () => { await request('connect/oauth/cancel', { integration: '', attempt: '' }); await refresh() })}>现在恢复</button></p>}

      <section className="connect-card">
        <div className="connect-card-head"><h2>已连接的服务</h2>
          <button className="icon" title="重新读取" aria-label="重新读取" disabled={!!busy || !data} onClick={() => void run('正在读取…', refresh)}><RefreshCw /></button></div>
        {!data ? <p className="loading">{failure ? '' : '正在读取'}</p>
          : !channels.length ? <p className="empty">还没有连接任何服务：在下面添加一个。</p>
          : data.channels.map(row)}
      </section>

      <section className="connect-card">
        <div className="connect-card-head"><h2>添加一个服务</h2></div>
        <div className="segments connect-tabs" role="group" aria-label="连接方式">
          <button aria-pressed={tab === 'login'} disabled={!!busy} onClick={() => setTab('login')}>登录授权{login && !outcome && ' · 进行中'}</button>
          <button aria-pressed={tab === 'key'} disabled={!!busy} onClick={() => setTab('key')}>API Key</button>
          <button aria-pressed={tab === 'custom'} disabled={!!busy} onClick={() => setTab('custom')}>自定义接口</button>
        </div>

        {tab === 'login' && <form className="connect-form" onSubmit={e => e.preventDefault()}>
          {!loginServices.length ? <p className="empty">{data?.problem ? '读不到助手服务的清单。' : '没有可以用登录授权连接的服务。'}</p> : !login ? <>
            <div className="connect-grid">
              <label>服务<div className="connect-choice"><Choice label="服务" value={loginService} change={id => { setLoginService(id); setLoginWay('') }}
                options={loginServices.map(item => ({ value: item.id, label: item.name, detail: item.enabled ? '已连接' : undefined }))} /></div></label>
              {(service?.logins.length ?? 0) > 1 && <label>登录方式<div className="connect-choice"><Choice label="登录方式" value={way?.id ?? ''} change={setLoginWay}
                options={service!.logins.map(item => ({ value: item.id ?? item.label, label: item.label }))} /></div></label>}
            </div>
            <Answers fields={way?.fields ?? []} values={loginValues} set={setLoginValues} />
            <p className="connect-note">发起后会在新标签页打开服务的登录页面。登录由助手服务自己去完成，这台机器{data?.proxy ? '经配置的代理连授权服务器。' : '没有配置代理，直连不到授权服务器时这一步会失败。'}</p>
            <div className="connect-actions"><button className="btn primary" disabled={!!busy || !service || !way} onClick={() => void run('正在发起…', async () => {
              const started = await request<Started>('connect/oauth/start', { integration: service!.id, method: way!.id ?? '', answer: loginValues })
              setLogin(started); setOutcome(null); setPasted('')
              // 等后端回来之后再开新标签页，浏览器可能当成弹出广告拦下来：所以下面还留着链接。
              window.open(started.url, '_blank', 'noopener,noreferrer')
            })}>{busy || '开始登录'}</button></div>
          </> : <>
            {!outcome ? <>
              <p className="connect-status" role="status"><LoaderCircle className="spin" />等待你在浏览器里完成登录，这一步最多等十分钟。</p>
              <p><a className="connect-link" href={login.url} target="_blank" rel="noopener noreferrer">{login.url}<ExternalLink /></a></p>
              {login.instructions && <details><summary>服务给的说明</summary><p className="connect-note">{login.instructions}</p></details>}
              {login.paste && <label>登录完成后，把那个页面地址栏里的完整地址粘贴到这里
                <textarea value={pasted} rows={3} placeholder={login.proxy ? 'http://localhost:…/?code=…' : ''} onChange={e => setPasted(e.target.value)} />
              </label>}
              <div className="connect-actions">
                <button className="btn" disabled={!!busy} onClick={() => void run('正在取消…', async () => {
                  // 取消之后停在结果上（"这次登录已经取消"），要再试就点"再来一次"。
                  await request('connect/oauth/cancel', { integration: login.integration, attempt: login.attempt }); await refresh()
                })}>取消</button>
                {login.paste && <button className="btn primary" disabled={!!busy || !pasted.trim()} onClick={() => void run('正在完成…', async () => {
                  const result = await request<Outcome>('connect/oauth/complete', { integration: login.integration, attempt: login.attempt, code: pasted.trim() })
                  if (result.status !== 'pending') { setOutcome(result); await refresh() }
                })}>{busy || '我已完成登录'}</button>}
              </div>
            </> : <>
              <p className={`connect-status ${outcome.status === 'complete' || outcome.status === 'connected' ? 'valid' : 'error'}`} role="status">
                {settled[outcome.status] ?? '这次登录已经结束。'}{outcome.message && outcome.status !== 'complete' && ` ${outcome.message}`}</p>
              {!!outcome.models?.length && <>
                <p className="connect-note">给这个服务选一个模型给 Adam 用（以后也可以在"已连接的服务"里换）。</p>
                <Choose models={outcome.models} picked={fresh} pick={setFresh} use={() => void useModel(fresh, '正在保存…', () => {})} using={busy} />
              </>}
              <div className="connect-actions"><button className="btn" onClick={() => { setLogin(null); setOutcome(null); setFresh(undefined) }}>再来一次</button></div>
            </>}
          </>}
        </form>}

        {tab === 'key' && <form className="connect-form" onSubmit={e => e.preventDefault()}>
          {!keyServices.length ? <p className="empty">{data?.problem ? '读不到助手服务的清单。' : '没有可以用 API Key 连接的服务。'}</p> : keyed ? <>
            <p className={keyed.length ? 'valid' : 'warning'} role="status">{keyed.length
              ? `密钥已保存，${keyedService?.name ?? keyed[0].provider} 已经连上。选一个模型给 Adam 用：`
              : '密钥保存了，但助手服务没有列出这个服务的模型：密钥可能不对，或者这个服务在这里连不上。可以回到"登录授权"或"自定义接口"再试。'}</p>
            <Choose models={keyed} picked={fresh} pick={setFresh} use={() => void useModel(fresh, '正在保存…', () => setKeyed(null))} using={busy} />
            <div className="connect-actions"><button className="btn" onClick={() => setKeyed(null)}>连接别的服务</button></div>
          </> : <>
            <label>找服务<input value={keyFilter} placeholder="按名字筛选，例：输入服务名的一部分" onChange={e => setKeyFilter(e.target.value)} /></label>
            <div className="connect-grid">
              <label>服务<div className="connect-choice"><Choice label="服务" value={keyService} change={setKeyService}
                options={keyOptions.map(item => ({ value: item.id, label: item.name, detail: item.enabled ? '已连接' : undefined }))} /></div></label>
              <label>API Key<input type="password" autoComplete="off" spellCheck={false} value={keyValue} onChange={e => setKeyValue(e.target.value)} /></label>
            </div>
            <Answers fields={services.find(item => item.id === keyService)?.key?.fields ?? []} values={keyValues} set={setKeyValues} />
            <p className="connect-note">密钥只发给 Studio 后端，由它写进项目的 .env；配置里只留一个引用，页面不保存密钥。保存后助手服务会重启一次，有对话在执行时要等它结束。</p>
            <div className="connect-actions"><button className="btn primary" disabled={!!busy || !keyService || !keyValue.trim()} onClick={() => void run('正在连接…', async () => {
              const result = await request<{ channel: string; models: Model[] }>('connect/key', { integration: keyService, key: keyValue.trim(), answer: keyValues })
              setKeyValue(''); setFresh(undefined); setKeyed(result.models); await refresh()
            })}>{busy || '连接'}</button></div>
          </>}
        </form>}

        {tab === 'custom' && <form className="connect-form" onSubmit={e => e.preventDefault()}>
          <div className="connect-grid">
            <label>名字<input value={form.name} placeholder="例：office" spellCheck={false} onChange={e => setForm({ ...form, name: e.target.value })} /></label>
            <label>显示名（可不填）<input value={form.label} placeholder="例：办公室的接口" onChange={e => setForm({ ...form, label: e.target.value })} /></label>
          </div>
          <label>Base URL<input value={form.base_url} placeholder="https://<主机>/v1" spellCheck={false} onChange={e => setForm({ ...form, base_url: e.target.value })} /></label>
          <label>接口协议<div className="connect-choice"><Choice label="接口协议" value={form.protocol} change={value => setForm({ ...form, protocol: value as Protocol })}
            options={[{ value: 'chat', label: 'Chat Completions', detail: 'OpenAI 兼容的接口' }, { value: 'responses', label: 'Responses API', detail: 'OpenAI 的 Responses 接口' }]} /></div></label>
          <label>API Key{saved?.kind === 'custom' && saved.has_key ? '（这条通道已经保存过密钥，留空就沿用）' : '（接口不要密钥时留空）'}
            <input type="password" autoComplete="off" spellCheck={false} value={form.api_key} onChange={e => setForm({ ...form, api_key: e.target.value })} /></label>
          {data?.proxy && <label className="connect-check"><input type="checkbox" checked={form.proxy} onChange={e => setForm({ ...form, proxy: e.target.checked })} />经代理连接（这台机器直连不通时勾选）</label>}
          <div className="connect-actions connect-left">
            <button className="btn" disabled={!!busy || !form.base_url.trim()} onClick={() => void run('正在拉取…', async () => {
              setProbed(await request<Probed>('connect/probe', { base_url: form.base_url, api_key: form.api_key, proxy: form.proxy, channel: form.name.trim() }))
            })}>{busy === '正在拉取…' ? busy : '拉取模型'}</button>
            {probed && <span className="connect-note" role="status">{probed.count ? `${probed.endpoint} 上有 ${probed.count} 个模型${probed.truncated ? '（只列出前一部分）' : ''}。` : '这个地址没有列出任何模型。'}</span>}
          </div>
          {probed && <ModelList label="接口上的模型" rows={probed.models.map(model => ({ id: model.id, name: model.name,
            code: model.name !== model.id ? model.id : undefined, detail: model.owner }))}
            value={probed.models.some(model => model.id === form.model) ? form.model : undefined} empty="" pick={id => setForm({ ...form, model: id })} />}
          <label>模型名{probed?.count ? '（从上面点一个，或者直接填接口认的名字）' : '（接口认它的名字）'}
            <input value={form.model} placeholder="例：接口文档里的模型 ID" spellCheck={false} onChange={e => setForm({ ...form, model: e.target.value })} /></label>
          <details className="connect-more"><summary>窗口大小（可不填）</summary>
            <div className="connect-grid">
              <label>上下文窗口（tokens）<input inputMode="numeric" value={form.context} placeholder="128000" onChange={e => setForm({ ...form, context: e.target.value })} /></label>
              <label>最大输出（tokens）<input inputMode="numeric" value={form.output} placeholder="8000" onChange={e => setForm({ ...form, output: e.target.value })} /></label>
            </div>
          </details>
          <label className="connect-check"><input type="checkbox" checked={form.use} onChange={e => setForm({ ...form, use: e.target.checked })} />保存后让 Adam 用这个模型</label>
          <div className="connect-actions"><button className="btn primary" disabled={!!busy || !form.name.trim() || !form.base_url.trim() || !form.model.trim()} onClick={() => void run('正在保存…', async () => {
            await request('connect/custom', { name: form.name.trim(), label: form.label.trim(), base_url: form.base_url, protocol: form.protocol, api_key: form.api_key, proxy: form.proxy,
              model: form.model.trim(), context: Number(form.context) || 0, output: Number(form.output) || 0, use: form.use })
            notify(form.use ? `Adam 现在使用 ${form.model.trim()}` : '已保存')
            setForm({ ...form, api_key: '', model: '', context: '', output: '' }); setProbed(null); await refresh()
          })}>{busy || '保存'}</button></div>
        </form>}
      </section>

      <section className="connect-card">
        <div className="connect-card-head"><h2>联网检索（可选）</h2>
          {web?.enabled && <span className="badge">{web.status === 'connected' ? '已开启' : '已开启 · 未连接'}</span>}</div>
        {!web ? <p className="loading">{failure ? '' : '正在读取'}</p> : <>
          <p className="connect-note">开启后 Adam 可以搜索网页、读取网页正文，每次使用前都会先问你。用的是 Exa，需要它的 API Key；
            保存密钥时会向 Exa 发一次搜索来验证它。</p>
          {/* 配置里登记了联网服务而密钥不在：多半是有人手工改过配置。填一次密钥就能恢复，不用重启 Studio。 */}
          {web.enabled && !web.has_key && <p className="connect-problem warning" role="alert"><TriangleAlert />
            配置里开着联网检索，但这台机器上没有它的密钥，助手服务因此起不来。在下面填一次密钥就能恢复。</p>}
          {web.enabled && web.has_key && <p className="connect-status" role="status">
            {web.status === 'connected' ? '已连上，新开的对话里就有联网搜索和访问网页。'
              : web.status === 'failed' || web.status === 'needs_auth'
                ? `没有连上（${web.status}）${web.error ? `：${web.error}` : '，请检查这台机器能不能访问 Exa。'}`
                : web.status ? `助手服务正在连接（${web.status}）。`
                : '助手服务正在重启，稍后这里显示连接情况。'}</p>}
          <form className="connect-form" onSubmit={e => e.preventDefault()}>
            {web.enabled && web.has_key
              ? <details><summary>更换密钥</summary>
                  <label>Exa 的 API Key<input type="password" autoComplete="off" spellCheck={false} value={webKey} onChange={e => setWebKey(e.target.value)} /></label>
                </details>
              : <label>Exa 的 API Key{web.has_key ? '（已经保存过，留空就直接开启）' : ''}
                  <input type="password" autoComplete="off" spellCheck={false} value={webKey} onChange={e => setWebKey(e.target.value)} /></label>}
            {web.has_key && !web.in_file && <p className="connect-note">启动 Studio 的环境里已经有 EXA_API_KEY：开启时会把它存进项目的 .env。</p>}
            <div className="connect-actions">
              <button className="btn primary" disabled={!!busy || (!webKey.trim() && (web.enabled || !web.has_key))} onClick={() => void setWeb(true)}>
                {web.enabled && web.has_key ? '保存密钥' : '开启'}</button>
              {web.enabled && <button className="btn" disabled={!!busy} onClick={() => void setWeb(false)}>关闭</button>}
            </div>
          </form>
        </>}
      </section>

      <p className="connect-foot">密钥只保存在这台机器的项目目录里（.env），配置里只留引用；登录授权的令牌由助手服务自己保管。</p>
    </main>
    <AnimatePresence>{toast && <motion.div role="status" className="toast" initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: 6 }}>{toast}</motion.div>}</AnimatePresence>
    {removing && <Confirm title={`移除 ${removing.name}？`} busy={busy} close={() => setRemoving(null)}
      remove={() => void run('正在移除…', async () => {
        await request('connect/remove', { provider: removing.id }); setRemoving(null); await refresh(); notify(`已移除 ${removing.name}`)
      })}>
      <p>会从配置里去掉这个服务{removing.kind === 'custom' ? '和它声明的模型' : ''}，删掉 .env 里它的密钥（别的通道不再用到时）和助手服务里的登录授权。</p>
      <p>已有的对话记录不受影响，只是不能再用它的模型接着聊。</p>
    </Confirm>}
  </div>
}
