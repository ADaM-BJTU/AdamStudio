/**
 * 工作区的全局界面状态（zustand store）：现在停在环境编辑器还是评测中心、评测中心的哪个视图、当前评测，以及几个一次性的"待办"（selection、editor、task）。
 * 它只存界面状态，不持久化；刷新页面后按 URL 重新初始化。
 *
 * 初始值取自 URL 的 hash：
 * - #evaluations/<section>?benchmark=<评测>：进入评测中心的某个视图。
 *   section 为空是配置页，'history' 是运行记录，其余是批次编号；
 * - #editor/<评测>/<任务编号>：进入环境编辑器并打开这道题；
 * - 其余情况两个面板都不带预设。
 *   App 监听 hashchange，地址变了就调用下面的 showRuns 或 showEditor 同步。
 *
 * 下面的函数是改这个 store 的入口，各处的用法：
 * - switchPanel：切换面板（Navigation 的两个按钮）；
 * - showRuns：进入评测中心的某个 section（运行记录、批次详情、"评测配置"返回）；
 * - showSetup：带着一份评测配置进入配置页（换评测、助手发起评测、编辑器里的"评测此分支"）；
 * - inspectTask、closeTask：打开、关闭题面弹层；
 * - showEditor：回到环境编辑器并打开一道题，可指定载入哪个分支（题面弹层里的按钮、接入评测成功后）；
 * - refreshCatalog：让评测中心重取可选项（新建分支、接入评测之后）；
 * - returnToAssistant：评测中心的光球，回到助手上次停着的那段对话；
 * - startConnect：目录窄栏的加号，打开助手面板，在总览助手里新开一段对话并发出"接入新评测"的提问。
 */
import { create } from 'zustand'
import type { Pair } from '../features/evaluation'

/** 题面弹层的三个视图，与 TaskBrief 的 views 一致。 */
export type TaskView = 'compare' | 'original' | 'variant'
/**
 * 带进评测中心配置页的一份选择（showSetup 的参数，也是 Setup 发布给助手的 configured）。
 * 只有 benchmark 和 branches 必填，其余可选，没给的由评测的声明取默认值。
 * adjust 为 true 表示进来后直接打开"调整题集"弹层。
 * 字段与后端的评测请求体一致：Assistant 把 configured 原样作为 selection 放进每条消息的草稿（metadata.studio）发给模型服务。
 */
export type RequestSelection = { benchmark: string; branches: string[]; suite?: string; scope?: string; harness?: string; model?: string; revision?: string | null; repeats?: number; concurrency?: number; adjust?: boolean; overrides?: import('../features/evaluation').BudgetValues }
/** 助手停在的那段对话：scope 是它所属的范围（题包的键，或 features/conversation.ts 的 OVERVIEW），session 是当前打开的会话编号。 */
export type AssistantAt = { scope: string; session: string }
/** 检阅的来源只供两个面板交接，不能混进发给评测服务的配置。 */
export type EvaluationCard = { part: string; session: string; requestId: string; planKey: string }
/**
 * evaluating 为 true 停在评测中心，false 停在环境编辑器；section 是评测中心的视图。
 * task 是打开中的题面弹层；editor 是"在编辑器里打开这道题（的某个分支）"的请求，由 App 消费后清掉。
 * configured 是配置页当前的配置，供助手读取；selection 是等待配置页应用的一份选择，Setup 用完就清掉。
 * catalogRevision 每次加一，都让评测中心重新读取可选项。
 * assistantAt 是助手面板最近停在的那段对话（Assistant 发布）；returning 是"回到这段对话"的请求，评测中心的光球写下，那个范围的 Assistant 消费后清掉；
 * openAssistant 是"打开右侧助手面板"的请求，App 消费后清掉；
 * connecting 是"在总览助手里接入新评测"的请求，目录窄栏的加号写下：外壳把助手切到总览，总览的面板发出那句提问之后清掉。
 */
type Workspace = {
  evaluating: boolean; section: string
  /** 当前评测。
   * 为空表示 URL 没带 ?benchmark=：评测中心会取登记顺序里第一个可运行的评测并写回这里。
   */
  benchmark: string
  task?: { pair: Pair; view: TaskView }; editor?: { key: string; branch?: string }
  configured?: RequestSelection; selection?: RequestSelection; catalogRevision: number
  review?: EvaluationCard
  assistantAt?: AssistantAt; returning?: AssistantAt; openAssistant?: boolean; connecting?: boolean
}
// 页面打开时的 hash 决定初始停在哪一面、哪个视图。
const hash = location.hash.split('?')[0]
const evaluating = hash.startsWith('#evaluations')
export const useWorkspace = create<Workspace>(() => ({
  evaluating, section: evaluating ? hash.split('/')[1] || '' : '',
  benchmark: new URLSearchParams(location.hash.split('?')[1]).get('benchmark') || '',
  catalogRevision: 0,
}))
/** 切换面板，并关掉打开中的题面弹层。 */
export const switchPanel = (evaluating: boolean) => useWorkspace.setState({ evaluating, task: undefined })
/** 进入评测中心的某个 section：'' 是配置页，'history' 是运行记录，批次编号是详情。
 * 同时关掉题面弹层。
 */
export const showRuns = (section: string) => useWorkspace.setState({ section, evaluating: true, task: undefined })
/** 带着一份评测配置回到配置页：记下 selection 等配置页应用，并把当前评测换成它的 benchmark。 */
export const showSetup = (selection: RequestSelection, review?: EvaluationCard) =>
  useWorkspace.setState({ selection, review, benchmark: selection.benchmark, evaluating: true, section: '', task: undefined })
/** 例：检阅后回助手点了取消，配置还在，但下一次提交不再属于那张卡片。 */
export function endReview(part: string) {
  if (useWorkspace.getState().review?.part === part) useWorkspace.setState({ review: undefined })
}
/** 打开一道题的题面弹层。 */
export const inspectTask = (pair: Pair, view: TaskView) => useWorkspace.setState({ task: { pair, view } })
/** 关闭题面弹层。 */
export const closeTask = () => useWorkspace.setState({ task: undefined })
/** 回到环境编辑器并打开 key 指向的任务（<评测>/<任务编号>）；给了 branch 就载入那个分支。 */
export const showEditor = (key: string, branch?: string) => useWorkspace.setState({ editor: { key, branch }, evaluating: false, task: undefined })
/** 目录变了（新建分支、接入了评测）：让评测中心重取 /api/evaluations/options。 */
export const refreshCatalog = () => useWorkspace.setState(s => ({ catalogRevision: s.catalogRevision + 1 }))
/** 评测中心的光球：回到环境编辑器，打开助手面板，并回到它上次停着的那段对话（assistantAt，没有记录时只是打开面板）。 */
export const returnToAssistant = () => useWorkspace.setState(s => ({ evaluating: false, task: undefined, returning: s.assistantAt, openAssistant: true }))
/** 目录窄栏的加号：打开右侧的助手面板，并请总览助手接入新评测（不针对某道题，所以不在本题模式里做）。那句提问由 Assistant 写。 */
export const startConnect = () => useWorkspace.setState({ connecting: true, openAssistant: true })
