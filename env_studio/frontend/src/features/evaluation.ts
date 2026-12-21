/**
 * 评测中心前端共享的类型与纯函数，类型与后端（env_studio/backend/evaluation/center.py）的计划 JSON 一一对应。
 *
 * 类型分三组，对应一个批次的前后三个阶段：
 * - Options：GET /api/evaluations/options?benchmark=<评测> 的可选项，全部来自评测适配器的声明；
 * - Plan：POST /api/evaluations/plan 算出的计划，用户确认后带 plan_key POST /api/evaluations/batches 提交；
 * - Batch 与 HistoryRow：GET /api/evaluations/batches/<id>?benchmark=<评测> 的批次详情，
 *     以及 GET /api/evaluations/batches 的运行记录列表（每行只取批次的一小部分字段）。
 *
 * 一个批次在评测输出目录下的样子（位置由 env_interface.core.layout 声明）：
 *
 *     benchmarks/<评测>/output/batches/<batch_id>/
 *     ├── plan.json      提交时的计划，即 Plan 的全部字段，再加上 id、created，以及请求带了才有的 request_id
 *     ├── case-000.json  第 0 道题的最新记录；执行子进程每变一次状态就原子地重写一次
 *     ├── done.json      全部结束时写出 {"finished": "...", "ok": true}
 *     ├── stop           用户确认"停止派发"后出现，之后没轮到的任务记为 cancelled
 *     ├── worker.log     子进程的输出和完整堆栈，不通过接口返回，只能在服务器上查看
 *     └── branches/      本批分支的冻结副本；批次在副本上运行，之后的编辑不影响已核对的计划
 *
 * 使用方是 EvaluationCenter、BatchResults、RunBudget、TaskBrief、SuiteEditor、Decision 和 stores/workspace。
 * 本文件不发请求、不含界面，只有类型、中文文案表和几个纯函数。
 */
/**
 * 题集里的一组对照：同一道原题（task）和它的一个分支（branch）。
 * 来自 GET /api/evaluations/options 的 suites[].pairs 与 choices。
 * 以某个已发布题集的第一组为例：
 *
 *   { task: 'cancel-async-tasks', branch: 'cancel-async-tasks-hard-suite-v2.1-r3-initial', kind: 'initial',
 *     title: '并发任务的取消与清理', summary: '队列满时中断，等待多步清理完成', timeout: 900, accepted: true,
 *     group: 'difference', goal: '...', deliverable: '...', changes: [...], version: '519a5472…' }
 *
 * - kind：分支类型。
 *   initial / interaction / combined 由评测的指南（guides）声明，custom 是 Studio 按参数生成的分支；
 *   文案见 kinds。
 * - changes：[参数含义, 原题, 本次分支] 三元组，题面弹层的"参数对照"表逐行显示它。
 * - timeout：单题时限，单位秒；null 表示沿用评测的原生时限，界面显示"原生时限"。
 * - group：样例类别。
 *   difference / control 只来自评测发布的题集（choices 也按它回填），其余一律是 custom；
 *   它来自历史对照记录，不是本次得分。
 * - accepted：是否通过过验收。
 *   运行前 worker 会重新验收，这里只用来统计题集概览。
 * - version 与 benchmark：后端在目录（catalog）里给每个条目补上的分支内容指纹和所属评测，评测的指南里没有。
 */
export type Pair = {
  benchmark: string; version?: string; task: string; branch: string; kind: 'initial' | 'interaction' | 'combined' | 'custom'
  timeout: number | null; group: 'difference' | 'control' | 'custom'; accepted: boolean
  title: string; goal: string; deliverable: string; summary: string; changes: [string, string, string][]
}
/**
 * 题集：分支的命名集合。
 * options.suites 的顺序是：评测发布的题集（published 为 true，name 与 id 相同）在前；
 * 评测没有发布题集时补一个 id 为 'current' 的"当前题单"；然后是 Studio 保存的自定义题集（<项目根>/benchmarks/<评测>/output/suites/<suite_id>.json，
 *   id 以 suite- 开头，按文件名从新到旧）。
 * 响应里还有 adjusted（本批的题单是否被改过），前端不读，所以这里没有声明。
 */
export type Suite = { benchmark?: string; id: string; name: string; published?: boolean; pairs: Pair[] }
/**
 * 执行框架的一个已登记版本。
 * commit 是框架代码的提交号，label 是展示名（如 'H0 · Baseline'）。
 * 评测可以附加自己的校验字段（如 tree、sha256），前端只读 commit 与 label。
 */
export type Version = { commit: string; label: string } & Record<string, unknown>
/** 一个可以提交运行的评测：标识与展示名，来自 GET /api/evaluations/benchmarks，按登记顺序排列。 */
export type Benchmark = { benchmark: string; label: string }
/**
 * 逐题生效的四项预算，键名与后端 resolve_budget 的 LABELS 一致。
 * timeout_sec 的单位是秒，output_tokens 与 context_window 是模型的文本单位（tokens），reasoning_effort 是执行框架声明的档位（如 'high'）。
 */
export type BudgetValues = { timeout_sec?: number; output_tokens?: number; context_window?: number; reasoning_effort?: string }
/**
 * 一道题的预算。
 * values 是生效值；sources 说明每个值从哪来，优先级是 自定义 > 题目包 > 原题 > 策略默认值（后两者带各自的来源说明，
 *   如 '项目配置'、'模型配置'、'执行框架'）；limits 是允许填写的 [下限, 上限]，已经按题目包和原题的上限收窄。
 * 例：
 *
 *   { values: { timeout_sec: 900, output_tokens: 32768, context_window: 131072, reasoning_effort: 'high' },
 *     sources: { timeout_sec: '题目包', output_tokens: '项目配置', context_window: '项目配置',
 *                reasoning_effort: '模型配置' },
 *     limits: { output_tokens: [256, 50000], timeout_sec: [60, 900], context_window: [4096, 250000] } }
 *
 * limits 里没有的键表示框架不给这一项设范围，例如 reasoning_effort 只能从 BudgetPolicy.efforts 里选。
 */
export type Budget = { values: BudgetValues; sources: Record<keyof BudgetValues, string>; limits: Partial<Record<keyof BudgetValues, [number, number]>> }
/**
 * 执行框架为一个模型开放的预算：默认值及其来源、可填范围，以及可选的推理强度档位 efforts（如 ['low', 'medium', 'high', 'xhigh']；框架不分档时是空数组）。
 */
export type BudgetPolicy = { defaults: Record<string, string | number>; sources: Record<string, string>; limits: Budget['limits']; efforts: string[] }
/**
 * 执行框架下可选的一个模型。
 * credentials 是用这个模型启动前必须存在的凭据环境变量名，写法同框架一级的 RunProfile.credentials（如 'TB21_API_KEY'）。
 * budget 为 null 表示这个框架不开放预算参数，评测按自身的配置运行，界面也不显示预算面板。
 */
export type ModelProfile = { id: string; label: string; credentials: string[]; budget: BudgetPolicy | null }
/**
 * 评测声明的一种运行方式（env_interface.spec.runs.RunProfile），一个执行框架一条。
 * - harness / label：标识与展示名；评测没有声明展示名时，后端把它填成标识本身。
 * - models：这个框架下可选的模型；accepts：交给适配器 run() 的参数名里它接受的那些。
 * - versions：框架版本的来源。
 *   key 是承载版本的运行参数名（如 'harness_revision'），baseline 是默认基线的提交号，items 是已登记的版本。
 *   为 null 表示这个框架没有版本可比，界面不显示"框架版本"。
 * - defaults：该框架恒定或默认的运行参数（如关闭上下文压缩、基线版本），原样并入计划的 config。
 * - credentials：框架一级的凭据环境变量名，如 'TB21_API_KEY'；scopes：支持的范围，'both' 表示可以"原题与分支"对照。
 * - max_repeats / max_concurrency：评测声明的上限；repeats_max / concurrency_max：再与 Studio 的成本上限（重复 3 次、并发 4）取小之后，
 *     界面真正提供的选项。
 *
 * 例：某评测的一个框架声明 scopes 为 ['original', 'branch', 'both']、max_repeats 为 20、max_concurrency 为 4，
 *   options 里它对应的 repeats_max 是 3、concurrency_max 是 4。
 */
export type RunProfile = {
  harness: string; label: string; models: ModelProfile[]; accepts: string[]
  versions: { key: string; baseline: string; items: Version[] } | null
  defaults: Record<string, unknown>; credentials: string[]; scopes: string[]
  max_repeats: number | null; max_concurrency: number | null; repeats_max: number; concurrency_max: number
}
/** GET /api/evaluations/options?benchmark=<评测> 的响应：可运行的评测、题集、分支目录（choices，一个列表）和运行方式。 */
export type Options = { benchmark: string; benchmarks: Benchmark[]; suites: Suite[]; choices: Pair[]; profiles: RunProfile[] }
/**
 * 计划的运行配置，也是 comparable() 逐项比较的内容。
 * 固定有 harness、model、repeats；其余键由声明决定：
 * 框架的 defaults 里有才出现（如 compaction），版本写进 versions.key 指定的键（如 harness_revision），所有题目取值相同的预算项也会提到这里。
 * 例：
 *
 *   { harness: <框架标识>, model: <模型标识>, repeats: 1, harness_revision: 'be50316e1db0…', output_tokens: 32768,
 *     context_window: 131072, reasoning_effort: 'high' }
 */
export type Config = { harness: string; model: string; repeats: number; harness_revision?: string; compaction?: boolean; context_window?: number; output_tokens?: number; reasoning_effort?: string }
/**
 * 一个原生试次公开的结果：env_interface.core.runs.PUBLIC_FIELDS 里的字段加上 passed。
 * - trial：试次编号，形如 '<题目 ID>__<随机后缀>'，例如 'cancel-async-tasks__wNabqgk'。
 * - reward：原生评分，得 1 分算通过；passed：reward 为 1 时是 true，否则是 false；出错或没有评分时是 null，valid() 据此把这样的试次排除在通过率之外。
 *   答题超时（error 为 'AgentTimeoutError'）在界面上统一标成 "答题超时"；有的评测适配器把它按失败计（passed 为 false、reward 为 0），这时它计入通过率，只是不通过。
 * - error：异常类别，如 'AgentTimeoutError'；issue：批次详情接口附加的启动诊断，如 '终端启动失败'。
 * - steps、tool_calls、input_tokens、output_tokens、receipts、tests：后端按字段名逐个取值，
 *     评测没有记录的项是 null（评测自行执行的批次里 steps、tool_calls 等就是这样），界面逐项判断后才显示。
 *   tests 只保留数值项，如 { tests: 3, passed: 0, failed: 1, skipped: 2 }。
 * - receipts：分阶段提交的回执 [{ stage, accepted }]；artifacts 与 artifact_dir（相对项目根的目录）是交付文件清单。
 */
export type Trial = {
  trial: string; reward: number | null; passed: boolean | null; error?: string; issue?: string; artifacts?: string[]; artifact_dir?: string
  steps: number; tool_calls: number; started_at: string; finished_at: string
  input_tokens?: number; output_tokens?: number; tests?: Record<string, number>; receipts?: {stage: number; accepted: boolean}[]
}
/**
 * 计划里的一道待执行的题；批次开始执行后，同一个对象带上最新状态。
 * 后端 cases() 按题集的每组对照和范围展开，scope 为 'both' 时每组先原题后分支各一行。
 * 例（某评测的计划，范围 both）：
 *
 *   { task: 'cancel-async-tasks', branch: null, kind: 'original', version: null, timeout: 900,
 *     status: 'pending', results: [], events: [], budget: {...} }
 *   { task: 'cancel-async-tasks', branch: 'cancel-async-tasks-hard-suite-v2.1-r3-initial', kind: 'branch',
 *     version: '519a547212c0…', timeout: 900, status: 'pending', results: [], events: [], budget: {...} }
 *
 * - branch：分支编号。
 *   原题在开跑前没有分支编号，所以是 null，worker 准备运行时才由评测决定并写回。
 * - version：分支内容的指纹。
 *   worker 运行前核对它，计划核对之后分支被改动过就拒绝运行。
 * - timeout：这道题的时限（秒）；budget：模型开放预算时逐题生效的预算，否则没有这个键。
 * - status：pending → checking（重新验收）→ accepted → queued → preparing → running → completed；
 *   失败是 error，停止派发后没轮到的是 cancelled。
 *   文案见 states。
 * - results：每个重复一个 Trial；events：状态变化的时间线 [{ at, state }]。
 * - run_id：提交运行后得到的运行编号；reason：出错原因，如 '执行异常或原生评分不完整'。
 */
export type Case = { budget?: Budget; timeout: number | null; task: string; branch: string | null; kind: string; status: string; run_id?: string; results: Trial[]; events: {at: string; state: string}[]; reason?: string }
/**
 * 批次记录自带的运行身份。
 * 后端把它写进 plan.json，之后翻看运行记录不必再反查声明，声明改了也不影响旧记录的显示。
 * 例：
 *
 *   { benchmark: '<评测>', benchmark_label: '<评测展示名>',
 *     labels: { harness: <RunProfile.label>, model: <ModelProfile.label> }, baseline: 'be50316e1db0…' }
 *
 * - labels：框架与模型的展示名，分别取自运行方式和模型的声明。
 *   评测自行执行（harness 为 'native'）时是 '原生执行框架' 和 '沿用评测配置'。
 * - baseline：该框架声明的基线版本提交号；框架没有版本声明时是 null。
 */
export type Identity = { benchmark: string; benchmark_label: string; labels: { harness: string; model: string }; baseline: string | null }
/**
 * POST /api/evaluations/plan 返回的计划，也是 plan.json 的内容：提交前给用户核对，提交时只回传 plan_key。
 * 后端 build_plan() 生成它，下面按字段说明。
 * 整体形状（取值见各字段）：
 *
 *   { suite: {...}, config: {...}, version: {...} | null, scope: 'both', concurrency: 1, cases: [...],
 *     total: 16, missing: ['TB21_API_KEY'], budget_key: '428e5116…', overrides: {}, submit: {...},
 *     efforts: [...], labels: { harness: <框架展示名>, model: <模型展示名> }, baseline: 'be50316e…' | null,
 *     benchmark: '<评测>', benchmark_label: '<评测展示名>', selection_key: '207cd231…', plan_key: 'e88eafff…' }
 *
 * - suite：本次实际运行的题单。
 *   请求里带了与题集不同的 branches 时，它带 adjusted: true。
 * - config：运行配置，见 Config。
 *   version：选中的框架版本；框架没有版本声明时是 null。
 * - scope：'original' 仅原题、'branch' 仅分支、'both' 两者对照，文案见 scopes。
 * - concurrency：并发数，即执行子进程的槽位数；下标对它取模等于槽位号的任务归这个槽位。
 * - cases：逐题展开的待执行项，见 Case。
 *   total 是 cases.length × repeats，也就是一共调用模型多少次。
 * - missing：服务端缺少的凭据环境变量名，即框架与模型的 credentials 里进程环境中没有的那些，例如 ['TB21_API_KEY']。
 *   非空时确认页显示"服务端尚未配置 …，无法启动"，提交接口也会拒绝。
 * - budget_key：所有题目实际生效预算的指纹。
 *   它比较的是生效值，不是用户是否手动填过，所以把默认值原样填进自定义设置不会改变它；模型不开放预算时是 null。
 * - overrides：用户在"查看与调整"里填的自定义预算（去掉留空项），全部按默认时是 {}。
 * - submit：真正交给评测适配器 run() 的参数，只含 config 里框架声明接受（accepts）的键；worker 再逐题并入 budget.values。
 *   overrides 与 submit 在响应里有、前端不读，所以类型里没有声明。
 * - efforts：可选的推理强度档位，如 ['low', 'medium', 'high', 'xhigh']；模型没有预算声明时是 []。
 * - labels、baseline：运行身份，见 Identity。
 *   benchmark、benchmark_label：所属评测及其展示名。
 * - selection_key：题单的指纹，即 sha256([评测, 每组对照的 (branch, version) 排序后])。
 *   它不含框架、模型和范围，所以同一题单换框架，它不变：三个框架的计划里都是 '207cd231…'。
 * - plan_key：整个计划的指纹，即 sha256([selection_key, budget_key, config, scope, concurrency, version])。
 *   题单、分支、预算或配置任何一项变了，提交时重新算出的值就对不上，后端拒绝并要求重新检查计划。
 */
export type Plan = Identity & {
  selection_key: string; plan_key: string; budget_key?: string | null; efforts: string[]; suite: Suite; version: Version | null
  config: Config; scope: string; total: number; missing: string[]; concurrency: number; cases: Case[]
}
/**
 * GET /api/evaluations/batches/<id>?benchmark=<评测> 的响应：计划加上执行后的状态。
 * - id：批次编号，形如 'batch-20261214T114354-46290472'（UTC 时间加 8 位十六进制）。
 * - state：running、stopping（已请求停止派发）、completed、cancelled（停止后结束）、error，文案见 states。
 * - created、finished：提交与结束的时间（ISO 8601，UTC）；finished 在批次结束后才有。
 * - capabilities：评测适配器声明的能力，取自批次所属的评测。
 *   BatchResults 用 capabilities.includes('tools') 判断能不能查看试次的工具调用序列。
 */
export type Batch = Plan & { id: string; request_id?: string; state: string; created: string; finished?: string; capabilities: string[] }
/**
 * GET /api/evaluations/batches 的一行：运行记录列表跨全部评测，按 created 从新到旧。
 * 列表只需要题集名、运行身份、次数和状态，所以只取批次的一小部分字段，不带 cases。
 * 例：
 *
 *   { id: 'batch-20261214T114354-46290472', suite: {...}, version: {...}, config: {...}, scope: 'branch',
 *     created: '2026-12-14T11:43:54.284983+00:00', total: 8, state: 'completed', budget_key: '428e5116…',
 *     selection_key: null, benchmark: '<评测>', benchmark_label: '<评测展示名>', labels: {...} }
 *
 * 磁盘上较早的 plan.json 没有 selection_key（也没有 plan_key、submit）。
 * 后端用 data.get() 取值，读出来是 null，这些批次照常出现在列表里；comparable() 见到 null 直接判为不可比较。
 */
export type HistoryRow = Identity & Pick<Batch, 'id' | 'suite' | 'version' | 'config' | 'scope' | 'created' | 'total' | 'state' | 'budget_key' | 'selection_key'>
/** 分支类型（Pair.kind）的中文文案；题集概览按它分组计数。 */
export const kinds = { initial: '初始状态', interaction: '交互条件', combined: '综合变化', custom: '自定义' }
/** 批次与任务状态的中文文案。
 * 键是后端写进 plan.json 和 case-NNN.json 的状态名。
 */
export const states: Record<string, string> = { pending: '待执行', checking: '验收中', accepted: '验收通过', queued: '排队中', preparing: '准备中', running: '运行中', completed: '已完成', error: '异常', stopping: '停止中', cancelled: '已停止' }
/** 对照范围（Plan.scope）的中文文案，与后端 SCOPES 一致。 */
export const scopes: Record<string, string> = { both: '原题与分支', original: '仅原题', branch: '仅分支' }
/** 把 ISO 时间格式化成"月/日 时:分:秒"（zh-CN、24 小时制、不带年份，按浏览器时区）；用于运行记录和事件时间线。 */
export const when = (time: string) => new Date(time).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })
/** 批次是否还在跑：state 是 running 或 stopping。
 * BatchResults 与 RunLink 只在这两种状态下继续轮询。
 */
export const live = (state?: string) => state === 'running' || state === 'stopping'
/** 试次有没有有效成绩：passed 不是 null。
 * 出错或没有评分的试次不计入通过率。
 */
export const valid = (t: Trial) => t.passed != null
/**
 * 汇总若干道题的通过率：把所有试次摊平，只统计有效的（valid），返回通过数、有效数和两者的比值。
 * 例：某批次 8 道题各有 1 个有效试次、其中 3 个通过，结果是 { passed: 3, scored: 8, score: 0.375 }。
 * 一个有效试次都没有时 score 是 null，percent() 把它显示成 '—'。
 */
export function tally(rows: Case[]) {
  const scores = rows.flatMap(c => c.results).filter(valid)
  const passed = scores.filter(t => t.passed).length
  return { passed, scored: scores.length, score: scores.length ? passed / scores.length : null }
}
/** 比值转成百分比文本，保留一位小数：0.375 → '37.5%'；null → '—'。 */
export const percent = (value: number | null) => value === null ? '—' : `${+(value * 100).toFixed(1)}%`
/**
 * 判断运行记录里的 b 能不能当作批次 a 的"基线版本"：题集（selection_key）、范围、预算（budget_key）、框架、模型、重复次数和各项预算配置完全相同，只是框架版本不同，并且两者都已完成。
 * - 为什么要求双方都有 version：这个对比衡量的是"其他都不变、只换框架版本"带来的变化。
 *   没有版本声明的框架跑出的批次，配置相同的两个批次只是同一次评测的重复，分不出基线和候选，所以不算。
 * - 为什么要求 a.selection_key 非空：磁盘上较早的批次记录没有 selection_key（读出来是 null），无法证明题单相同。
 * 例：运行记录里有两条真实记录，较早的一条有 version 但 selection_key 是 null，另一条有 selection_key 但 version 是 null（评测自行执行），
 *   所以它们和任何批次都判为不可比较。
 */
export function comparable(a: Batch, b: HistoryRow) {
  return a.id !== b.id && !!a.selection_key && a.selection_key === b.selection_key && a.scope === b.scope && a.budget_key === b.budget_key
    && a.state === 'completed' && b.state === 'completed' && !!a.version && !!b.version && a.version.commit !== b.version.commit
    && a.config.harness === b.config.harness && a.config.model === b.config.model && a.config.repeats === b.config.repeats
    && a.config.reasoning_effort === b.config.reasoning_effort
    && a.config.output_tokens === b.config.output_tokens && a.config.context_window === b.config.context_window
}
/** 把 data 格式化成缩进 2 格的 JSON 并触发浏览器下载，文件名是 <name>.json；用于"导出题单"和"导出结果"。 */
export function download(data: unknown, name: string) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url; link.download = `${name}.json`; link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
