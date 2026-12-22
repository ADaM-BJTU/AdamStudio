/**
 * 下拉选择框：评测中心、调整题集、预算设置、轨迹选择、助手接入评测等处共用的下拉控件，是 Radix Select 的薄封装。
 *
 * 用法：options 是 [{ value, label, detail? }]，value 是当前选中的值，change 在用户选择后收到新的 value。
 * 只接受字符串：数字要先转成字符串（如重复次数用 String(d.value)），选回来再转成数字。
 * label 同时用作触发按钮和菜单的无障碍名称；detail 是选项下面的一行小字，如"基线版本"、题集的"N 组对照"。
 * 本文件不取数，也不认识任何评测；选项内容由调用方从后端响应里整理。
 *
 * 例（评测中心的重复次数）：
 *   <Choice label="重复次数" value="1" change={v => repeat(+v)} options={[{ value: '1', label: '1' }]} />
 * 例（框架版本）：每一项是 { value: 版本的提交号, label: 'H0 · Baseline · be50316', detail: '基线版本' }。
 */
import { useState } from 'react'
import * as Select from '@radix-ui/react-select'
import { Check, ChevronDown, ChevronUp } from 'lucide-react'

/** 一项：value 是选中的值，label 是显示的文字，detail 是选项下方的小字说明。 */
type Option = { value: string; label: string; detail?: string }
/** label 是触发按钮的无障碍名称；disabled 为 true 时整个下拉禁用。 */
type Props = { label: string; options: Option[]; value: string; change: (value: string) => void; disabled?: boolean }

/** 渲染一个下拉。
 * 没有选中值时，触发按钮显示占位文字"未设置"。
 */
export function Choice({ label, options, value, change, disabled }: Props) {
  // 把触发按钮存进 state：它挂载后才有 closest() 可用，下一次渲染才算得出 host。
  const [trigger, setTrigger] = useState<HTMLButtonElement | null>(null)
  // 下拉菜单挂在哪里：先找最近的 dialog（Sheet 这类原生模态框），找不到再找 .studio 面板。
  // 这样做有三个原因：
  // 留在 .studio 里面才能继承主题的样式变量；用 showModal() 打开的 dialog 在浏览器顶层，挂到 body 上的菜单会被它压住、点不到；而挂在编辑器内部的滚动容器里，菜单又会被容器的边缘裁掉。
  const host = trigger?.closest<HTMLElement>('dialog, .studio')
  return (
    <Select.Root value={value} onValueChange={change} disabled={disabled}>
      <Select.Trigger ref={setTrigger} className="choice" aria-label={label}>
        <Select.Value placeholder="未设置" />
        <Select.Icon asChild>
          <ChevronDown />
        </Select.Icon>
      </Select.Trigger>
      <Select.Portal container={host}>
        <Select.Content className="choice-menu" position="popper" align="end" sideOffset={6} collisionPadding={12} aria-label={label}>
          <Select.ScrollUpButton className="choice-scroll">
            <ChevronUp />
          </Select.ScrollUpButton>
          <Select.Viewport className="choice-list">
            {options.map((o) => (
              <Select.Item className="choice-item" key={o.value} value={o.value} textValue={o.label}>
                <Select.ItemText>{o.label}</Select.ItemText>
                <Select.ItemIndicator className="choice-check">
                  <Check />
                </Select.ItemIndicator>
                {o.detail && <small>{o.detail}</small>}
              </Select.Item>
            ))}
          </Select.Viewport>
          <Select.ScrollDownButton className="choice-scroll">
            <ChevronDown />
          </Select.ScrollDownButton>
        </Select.Content>
      </Select.Portal>
    </Select.Root>
  )
}
