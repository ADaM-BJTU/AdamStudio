/**
 * 助手输入框下方的"模型与思考强度"菜单。
 * 模型和思考强度都是当前会话的设置：Assistant 把会话正在用的那一个（current）传进来，用户改了之后经 choose 写回会话
 *   （POST /opencode/api/session/<编号>/model）。
 *
 * 可选的模型来自 Studio 托管的 OpenCode 服务（GET /opencode/api/model），每个模型带着各自声明的推理档位（variants）；
 *   例：声明了 low、medium、high 三个档位，滑块就均分成三格。
 * 档位有几个、叫什么只在 env_studio/opencode.json 里写，这里是读出来的。
 * 模型地址和凭据不进前端：服务返回的列表里带着 apiKey，代理转发前已经删掉。
 *
 * 面板底部有一条"连接新的模型服务"：去 /connect 页面给助手连接别的模型服务（登录授权、API Key、自定义接口），在新标签页里打开。
 *
 * 本文件在后端门禁（tests/test_declared.py）的例外名单里，算纯展示：family() 和 Emblem() 把模型 id 美化成展示名和图标，只是外观，不属于评测的声明数据。
 * 评测和执行框架的模型、预算、凭据都来自 /api/evaluations/options，与这里无关。
 */
import { useEffect, useId, useLayoutEffect, useRef, useState, type RefObject } from 'react'
import { AnimatePresence, motion } from 'motion/react'
import { ChevronUp, ChevronsUpDown, Cpu, ExternalLink, Layers, Orbit, Sparkle } from 'lucide-react'
import type { ModelInfo, ModelRef } from '../api/opencode'
import { usePopover } from './Popover'
import { Thinking } from './Thinking'
import './model-menu.css'

/** 当前会话用的模型：info 是它在列表里的那一项（带着推理档位），ref 是会话里的引用（带选中的档位）。 */
export type Selection = { info: ModelInfo; ref: ModelRef }

/**
 * 从模型列表里找出会话正在用的那个模型。
 * 找不到（列表还没读到，或会话用的模型不在列表里）时返回 undefined，菜单这时只显示占位。
 */
export function selectionOf(models: ModelInfo[], ref?: ModelRef): Selection | undefined {
  const info = models.find(m => m.id === ref?.id && m.providerID === ref.providerID)
  return info && ref ? { info, ref } : undefined
}

/**
 * 模型 id 的展示名：去掉服务商后缀，再把常见的前缀写成带空格的名字。
 * 纯展示规则，只影响面板和按钮上的文字，请求里从不使用它。
 */
function family(id: string) {
  const name = id.replace(/-(ark1?|bigmodel|workbuddy)(-anthropic)?$/, '')
  return name.replace(/^deepseek-v/, 'DeepSeek V').replace(/^deepseek-/, 'DeepSeek -').replace(/^glm-/, 'GLM ').replace(/^gpt-/, 'GPT ').replace('-flash', ' Flash').replace('-astra', ' Astra').replace('-sol', ' Sol')
}
/** 按模型 id 的前缀选一个图标，并在 <span> 上留一个样式钩子。
 * 纯展示。
 */
function Emblem({ id }: { id: string }) {
  const Icon = id.startsWith('deepseek') ? Orbit : id.startsWith('glm') ? Layers : id.startsWith('gpt') ? Sparkle : Cpu
  return <span className={`emblem ${id.split('-')[0] || 'none'}`}><Icon /></span>
}

/** trigger 是触发按钮，Panel 用它定位，并判断点击是否在外面；id 给 aria-controls 用；current 是会话当前的模型和档位，choose 在用户改选后收到新的引用。 */
type Props = {
  trigger: RefObject<HTMLButtonElement | null>; id: string; close: () => void
  models: ModelInfo[]; current?: Selection; choose: (model: ModelRef) => void
}
/**
 * 弹出的面板。位置和关闭方式见 Popover.tsx 的 usePopover；打开后焦点落在当前选中的档位上。
 */
function Panel({ trigger, id, close, models, current, choose }: Props) {
  // 当前模型的推理档位；level 是选中档位在其中的下标（当前档位不在列表里时停在最低一档）。
  const efforts = current?.info.variants.map(v => v.id) ?? []
  const level = Math.max(0, efforts.indexOf(current?.ref.variant ?? ''))
  const panel = useRef<HTMLDivElement>(null)
  usePopover(panel, trigger, close)
  useLayoutEffect(() => { panel.current?.querySelector<HTMLElement>('[aria-pressed=true]')?.focus({ preventScroll: true }) }, [])
  return <motion.div ref={panel} id={id} role="dialog" aria-label="模型与思考强度" className="model-panel scroll"
    initial={{ opacity: 0, y: 7, scale: .98 }} animate={{ opacity: 1, y: 0, scale: 1 }} exit={{ opacity: 0, y: 3 }} transition={{ duration: .16 }}>
    {/* 模型：只有一个时只是展示；有多个时每个一行，点一下换过去，推理档位尽量沿用当前选中的。 */}
    {models.map(info => <div className="model-item" key={`${info.providerID}/${info.id}`} title={info.modelID}
      data-current={current?.info === info || undefined} onClick={() => {
        if (current?.info === info) return
        const kept = info.variants.some(v => v.id === current?.ref.variant) ? current?.ref.variant : info.variants.at(-1)?.id
        choose({ providerID: info.providerID, id: info.id, ...(kept ? { variant: kept } : {}) })
      }}><Emblem id={info.modelID} />{family(info.modelID)}{models.length > 1 && current?.info !== info && <small>切换</small>}
    </div>)}
    {current && efforts.length > 0 ? <Thinking key={`${current.info.providerID}/${current.info.id}`} efforts={efforts} level={level} setLevel={n => choose({ ...current.ref, variant: efforts[n] })} />
      : <p className="model-wait">{current ? '此模型没有可调的思考强度' : models.length ? '正在读取当前模型' : '正在读取模型列表'}</p>}
    {/* 去连接别的模型服务：登录授权、API Key，或者一个自定义接口。是一个独立的页面，所以在新标签页里打开，当前的工作台不受影响。 */}
    <a className="model-connect" href="/connect" target="_blank" rel="noopener noreferrer" title="在新标签页里打开">连接新的模型服务<ExternalLink /></a>
  </motion.div>
}

/** 触发按钮（模型展示名和当前档位）加面板。
 * models 是服务里的模型列表，current 是当前会话用的那一个，choose 在用户改选后收到新的引用。
 * disabled 时强制收起：助手正在执行时不改设置。
 */
export function ModelMenu({ disabled, models, current, choose }: Omit<Props, 'trigger' | 'id' | 'close'> & { disabled: boolean }) {
  const [open, setOpen] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null), id = useId()
  useEffect(() => { if (disabled) setOpen(false) }, [disabled])
  const name = current?.info.modelID ?? '…'
  return <>
    <button className="model-trigger" aria-expanded={open} aria-haspopup="dialog" aria-controls={open?id:undefined} disabled={disabled} ref={trigger} onClick={() => setOpen(!open)} title="模型与思考强度">
      <Emblem id={name} />
      <span>{name === '…' ? name : family(name)}</span><small>{current?.ref.variant}</small>{open ? <ChevronUp /> : <ChevronsUpDown />}
    </button>
    <AnimatePresence>{open && <Panel {...{ id, trigger, models, current, choose }} close={() => setOpen(false)} />}</AnimatePresence>
  </>
}
