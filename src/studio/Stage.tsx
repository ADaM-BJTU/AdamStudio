import { createPortal } from 'react-dom'
import { Activity, useRef, useState, type ReactNode, type RefObject, useLayoutEffect } from 'react'
import { Workspace, Navigation } from './Workspace'
import { Assistant, Connect, InboxTools } from './Assistant'
import { Trace } from './Results'
import { Batch, DispatchTrace, type BatchRecord } from './Batch'
import native from './native.css?inline'
import assistant from './assistant-scene.css?inline'
import results from './results.css?inline'
import stage from './stage.css?inline'

// 编辑器与全屏会话共用一条时间线。收起编辑器时保留草稿和手动命名的分支。
function Experiment(props: React.ComponentProps<typeof Assistant> & Omit<React.ComponentProps<typeof Workspace>, 'saveBranch'>) {
  const [branch, saveBranch] = useState<React.ComponentProps<typeof Assistant>['branch']>()
  const planning = props.step >= 6
  return (
    <>
      <Activity mode={planning ? 'hidden' : 'visible'}>
        <Workspace {...props} step={Math.min(props.step, 5)} saveBranch={saveBranch} />
      </Activity>
      {planning && (
        <div className="studio right theater focus expanded-plan">
          <Assistant {...props} branch={branch} step={props.step - 4} advance={(n) => props.advance(n + 4)} />
        </div>
      )}
    </>
  )
}
const scenes = [Experiment, Connect, Batch, Trace]
const styles = [native, assistant, results, stage].join('\n')
type Position = { step: number; version: number }

// 原生样式保留在独立样式树中，工作台的 header、main 和按钮只作用于它自己。
export default function Stage({
  host,
  index,
  progress,
  advance,
  jump,
  active,
  selectedRun,
  inspect,
}: {
  host: RefObject<HTMLDivElement | null>
  index: number
  progress: Position[]
  advance: (step: number) => void
  jump: (index: number, step?: number) => void
  active: boolean
  selectedRun?: BatchRecord
  inspect: (row?: BatchRecord) => void
}) {
  const [initial, setInitial] = useState<string[]>([])
  function prepare(names: string[]) {
    setInitial(names)
    jump(2, 0)
  }
  // 离开的章节停止动效，保留草稿、已打开的工具和手动选中的试次。
  return (
    <StudioSurface host={host}>
      {scenes.map((Scene, i) => {
        const { step, version } = progress[i]
        const content =
          i === 3 && selectedRun && selectedRun.name !== 'TodoList' ? (
            <DispatchTrace record={selectedRun} step={step} advance={advance} study={() => inspect()} back={() => jump(2)} />
          ) : (
            <Scene
              key={version}
              {...{ step, advance, jump, prepare, initial, inspect, active: active && i === index }}
              next={() => jump(i + 1)}
              back={() => jump(2)}
            />
          )
        return (
          <Activity key={i} mode={i === index ? 'visible' : 'hidden'}>
            <div className="scene-pane" data-active={i === index}>
              {i === 0 ? (
                content
              ) : (
                <div className={'studio right theater ' + (i >= 2 ? 'center' : 'focus')}>
                  {i >= 2 && (
                    <header>
                      <Navigation jump={jump} />
                    </header>
                  )}
                  {content}
                </div>
              )}
            </div>
          </Activity>
        )
      })}
    </StudioSurface>
  )
}

// 使用说明与主舞台渲染相同的卡片，交互进度各自独立。
function StudioSurface({ host, children }: { host: RefObject<HTMLDivElement | null>; children: ReactNode }) {
  const [root, attach] = useState<ShadowRoot>()
  useLayoutEffect(() => {
    const node = host.current!
    attach(node.shadowRoot ?? node.attachShadow({ mode: 'open' }))
  }, [host])
  return (
    <div className="studio-host" ref={host}>
      {root &&
        createPortal(
          <>
            <style>{styles}</style>
            {children}
          </>,
          root,
        )}
    </div>
  )
}

export function GuideTool({ step, select }: { step: number; select: (i: number) => void }) {
  const host = useRef<HTMLDivElement>(null)
  return (
    <StudioSurface host={host}>
      <div className="studio right guide-tool">
        <div className="assistant">
          <div className="work-rail">
            <InboxTools key={step} step={[0, 3, 5, 6][step]} advance={(n) => select(n === 2 ? 0 : n === 4 ? 2 : 3)} />
          </div>
        </div>
      </div>
    </StudioSurface>
  )
}
