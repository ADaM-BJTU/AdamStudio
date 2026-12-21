/**
 * 环境编辑器里"预览题面"弹层的内容：按当前草稿的参数渲染出来的题面，加一份模型生成的中文解读。
 *
 * 数据：body 是当前草稿 { benchmark, task_id, params, parent_branch_id }。
 * 进入弹层后依次发两个 POST：
 * - /api/preview：校验参数并返回生效后的题面 { instruction, … }，不调用模型；
 * - /api/preview/explanation：把题面和参数变化交给模型，返回 { explanation }。
 *   后端按提示全文缓存解读，同一份题面第二次打开直接命中缓存。
 * App 用 key={draft.revision} 挂载它，所以草稿每改一次就重新挂载、重新预览。
 *
 * 中文解读只供阅读：它是模型根据公开题面写的，评测时用的仍然是题面原文，界面下方也这样提醒用户。
 */
import { useEffect, useState } from 'react'
import { LoaderCircle, RotateCcw } from 'lucide-react'
import { errorText, request, type Params } from '../environment'
import { FormattedText } from './FormattedText'
import './task-brief.css'

/** 与后端 Selection 模型一致的请求体：评测、任务、草稿参数和父分支。 */
type Selection = { benchmark: string; task_id: string; params: Params; parent_branch_id: string | null }

/**
 * 两个视图：中文解读（默认，explanation）和原文（source）。
 * source 为 undefined 表示题面还没读到；
 * 原文里有中文字符时按钮叫"题面原文"，否则叫"英文原文"。
 * attempt 是重试计数，点"重试"加一，让下面的 effect 重跑。
 */
export function TaskPreview({ body }: { body: Selection }) {
  const [original, showOriginal] = useState(false)
  const [source, setSource] = useState<string>()
  const [explanation, setExplanation] = useState<string>()
  const [error, fail] = useState('')
  const [attempt, retry] = useState(0)

  // 读取过程：先拿题面，题面为空直接报错（这道题没有可预览的题面）；拿到后立刻可以看原文，再去请求中文解读。
  // effect 随 body 和 attempt 重跑，清理函数取消请求，所以草稿一改，旧请求即使回来也不会写进状态。
  useEffect(() => {
    const ctl = new AbortController()
    const { signal } = ctl
    fail('')
    async function load() {
      // 题面还没读到才请求 preview；重试时题面已经有了，只重新请求解读。
      if (source === undefined) {
        const { instruction } = await request<{ instruction: string }>('preview', body, signal)
        if (signal.aborted) return
        if (!instruction?.trim()) throw new Error('这道题没有可预览的题面。')
        setSource(instruction)
      }
      const result = await request<{ explanation: string }>('preview/explanation', body, signal)
      if (!signal.aborted) setExplanation(result.explanation)
    }
    load().catch(e => { if (!signal.aborted) fail(errorText(e)) })
    return () => ctl.abort()
  }, [body, attempt])

  const text = original ? source : explanation
  const label = source && /[\u3400-\u9fff]/.test(source) ? '题面原文' : '英文原文'
  return <div className="task-preview">
    <div className="brief-views" role="group" aria-label="题面视图">
      <button aria-pressed={!original} onClick={() => showOriginal(false)}>中文解读</button>
      <button aria-pressed={original} onClick={() => showOriginal(true)}>{label}</button>
    </div>{/* 三种状态：有文字就显示；出错时给"重试"，题面已读到时还可以"查看原文"；否则显示读取中的提示。 */}
    <div className="preview-body scroll" key={String(original)}>
      {text ? <FormattedText text={text} /> : error ? <div className="preview-state">
        <strong>{source ? '暂时无法生成中文解读' : '题面读取失败'}</strong>
        <p role="alert">{error}</p>
        <div className="row">
          <button className="btn" onClick={() => retry(n => n + 1)}><RotateCcw />重试</button>
          {source && <button className="btn" onClick={() => showOriginal(true)}>查看原文</button>}
        </div>
      </div> : <div className="preview-state" role="status">
        <strong><LoaderCircle className="spin" />{source ? 'adam 正在解读这道题…' : '正在读取题面…'}</strong>
        {source && <button className="link" onClick={() => showOriginal(true)}>先看原文</button>}
      </div>}
    </div>
    {!original && <small>中文解读由 adam 生成，仅供阅读。实际评测使用原文。</small>}
  </div>
}
