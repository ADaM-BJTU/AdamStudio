/**
 * 评测中心顶栏的 adam 助手光球：点一下回到环境编辑器的助手面板，并回到它上次停着的那段对话。
 *
 * 助手面板只在环境编辑器那一侧，评测中心这一侧用它保持和助手的来回：
 * 从助手的评测卡片点"检阅"过来，看完点光球回到卡片；在评测中心里启动的批次，通知也会发进那段对话。
 * 回到哪里由 stores/workspace.ts 记着（assistantAt 由 Assistant 发布，returnToAssistant 写下回去的请求）。
 * 光球总在动（EnergyOrb 的 always）：它就在评测中心的前台，不受"工作台隐藏时暂停"的限制。
 */
import { EnergyOrb } from './EnergyOrb'
import { returnToAssistant } from '../stores/workspace'

export function AssistantOrb() {
  return <button className="icon assistant-orb" title="回到 adam 助手" aria-label="回到 adam 助手" onClick={returnToAssistant}>
    <EnergyOrb state="idle" always />
  </button>
}
