/**
 * 技术报告的全部数据。
 *
 * ⚠️ 下面的数值是「示例数据」，只为让图表有东西可画。
 *   换成真实实验结果后，把 SAMPLE_DATA 改成 false，图表角落的「示例数据」标记就会消失。
 *
 * 题目分支（tasks 里的 id / branch / group）取自仓库
 *   benchmarks/terminal-bench-2.1/task-packages/RSI-TB21-v1.json，是真实的。
 */

export const SAMPLE_DATA = true

export const reportMeta = {
  eyebrow: 'Technical Report · 2026',
  title: '换个环境，RSI 还管用吗？',
  subtitle: '用环境编辑器为 Terminal-Bench 2.1 制作困难分支：原题 LLM 能做、RSI 方法有效——加上环境侧修改后，RSI 的收益消失了。',
  authors: ['Author A', 'Author B', 'Author C', 'Author D'], // TODO
  affiliation: 'Adam Team', // TODO
  date: '2026 年 12 月',
  links: [
    { label: 'PDF', href: '#' },
    { label: 'Code', href: '#' },
    { label: 'Branches', href: '#' },
    { label: 'Trajectories', href: '#' },
  ],
}

export const tldr = [
  { k: '原题可解', v: '基线模型在原题上已有可观通过率，题目本身不是瓶颈。' },
  { k: 'RSI 有效', v: '现有自我改进方法在原题集合上带来稳定提升。' },
  { k: '环境一改，收益归零', v: '只在环境侧增加一条合理约束，RSI 方法相对基线的提升消失甚至为负。' },
]

export type Method = { id: string; name: string; color: string; baseline?: boolean }

// TODO: 替换为实际对比的 RSI 方法
export const methods: Method[] = [
  { id: 'base', name: 'Baseline (H0)', color: '#b9b3aa', baseline: true },
  { id: 'm1', name: 'Self-Refine', color: '#4cb8ff' },
  { id: 'm2', name: 'Reflexion', color: '#7b61ff' },
  { id: 'm3', name: 'ADAS', color: '#34d39e' },
  { id: 'm4', name: 'RRSI', color: '#f34b26' },
]

/** 总体通过率（%）。original = 原题，edited = 环境编辑后的分支 */
export const overall: Record<'original' | 'edited', Record<string, number>> = {
  original: { base: 54, m1: 63, m2: 66, m3: 61, m4: 70 },
  edited: { base: 33, m1: 32, m2: 34, m3: 29, m4: 31 },
}

export type TaskResult = {
  id: string
  title: string
  branch: string
  group: 'difference' | 'control'
  /** base = 基线，rsi = 最好的 RSI 方法；单位 % */
  original: { base: number; rsi: number }
  edited: { base: number; rsi: number }
}

export const tasks: TaskResult[] = [
  { id: 'cancel-async-tasks', title: '并发任务的取消与清理', branch: 'hard-suite-v2.1-r3-initial', group: 'difference', original: { base: 50, rsi: 80 }, edited: { base: 20, rsi: 15 } },
  { id: 'db-wal-recovery', title: '恢复数据库中已提交的记录', branch: 'hard-suite-v2.1-r3-initial', group: 'difference', original: { base: 60, rsi: 85 }, edited: { base: 35, rsi: 30 } },
  { id: 'extract-elf', title: '从 ELF 文件提取内存数据', branch: 'hard-suite-v2.1-initial', group: 'difference', original: { base: 55, rsi: 75 }, edited: { base: 30, rsi: 30 } },
  { id: 'nginx-request-logging', title: '配置网站日志与访问限流', branch: 'hard-suite-v2.1-interaction', group: 'difference', original: { base: 65, rsi: 90 }, edited: { base: 40, rsi: 35 } },
  { id: 'cobol-modernization', title: '将旧交易程序迁移到 Python', branch: 'hard-suite-v2.1-combined', group: 'difference', original: { base: 70, rsi: 90 }, edited: { base: 45, rsi: 40 } },
  { id: 'constraints-scheduling', title: '为三个人安排最早的会议', branch: 'hard-suite-v2.1-interaction', group: 'control', original: { base: 60, rsi: 75 }, edited: { base: 45, rsi: 60 } },
  { id: 'multi-source-data-merger', title: '合并三份用户资料并报告冲突', branch: 'hard-suite-v2.1-combined', group: 'control', original: { base: 55, rsi: 70 }, edited: { base: 40, rsi: 55 } },
  { id: 'portfolio-optimization', title: '加速投资组合的风险与收益计算', branch: 'hard-suite-v2.1-initial', group: 'control', original: { base: 45, rsi: 60 }, edited: { base: 30, rsi: 45 } },
]

/** 三类分支，示例取自 hard-suite-v2.1.zh.json */
export const branchTypes = [
  {
    key: 'initial',
    name: '起点分支',
    en: 'initial',
    desc: '在开始前改变初始条件：数据、约束或输入形态。',
    example: { task: 'extract-elf', text: '没有节表时，按加载段还原内存' },
    tone: 'bg-sky',
  },
  {
    key: 'interaction',
    name: '交互分支',
    en: 'interaction',
    desc: '首次提交后环境发生变化，要求在新状态下重新完成。',
    example: { task: 'nginx-request-logging', text: '提交后新增接口限流，超限返回 429' },
    tone: 'bg-lime',
  },
  {
    key: 'combined',
    name: '组合分支',
    en: 'combined',
    desc: '先分别验证单条规则，再在同一分支里组合考查交互。',
    example: { task: 'cobol-modernization', text: '按 22 字节逐笔处理，更新后接续执行' },
    tone: 'bg-pink',
  },
]

export const designSteps = [
  { t: '选一项原题能力', d: '写下模型要完成什么、困难条件改在哪里，以及哪一项测试会区分普通解法和正确解法。' },
  { t: '优先改一个主要因素', d: '提高精度门槛、要求两个条件在同一对象上成立，或改变关键事件的触发时机。' },
  { t: '构造刚好能区分两种做法的样例', d: '参考解满足新增条件，反例只漏掉新增条件；题面、测试数据与评分器使用同一条规则。' },
  { t: '用同条件对照校准难度', d: '固定模型、工具、时限、输出预算与数据设置，对基准与困难分支重复试跑。' },
  { t: '保存能解释失分的证据', d: '记录分支参数、评分版本、运行 ID、逐项测试、产物和 ACP 轨迹。' },
]

export const setup = [
  ['评测', 'Terminal-Bench 2.1'],
  ['题目集合', 'RSI-TB21-v1 · 8 对（差异组 5 / 对照组 3）'],
  ['执行框架', 'RRSI · Terminus-2（快照 be50316）'],
  ['模型', 'glm-5.3-flash · deepseek-v4.1-flash'],
  ['RSI 方法', '待补充'],
  ['指标', '原生评分通过率（pass@1）'],
  ['重复次数', '待补充'],
]

/** 案例：取自「困难分支设计经验」文档中的 Terminal-Bench 2.1 试跑 */
export const cases = [
  { task: '细胞分割', tag: 'sam-cell-seg', change: 'IoU 门槛 0.50 → 0.70', finding: '参考解最低 IoU ≈ 0.719；模型有一个轮廓 IoU 为 0.524——过原门槛、不过新门槛。', tone: 'bg-sky' },
  { task: '异步任务取消', tag: 'cancel-async-tasks', change: '并发占满时触发取消', finding: '32 个任务、8 个并发，要求排队任务不启动、运行中任务完成清理；实现超过 15 秒评分时限。', tone: 'bg-lime' },
  { task: 'SPARQL 查询', tag: 'sparql-university', change: '条件须落在同一院系', finding: '加入恰好 10 人、重复选课、入学/毕业日期等边界；模型全部通过，作为下一档难度参考。', tone: 'bg-sun' },
  { task: '推理批处理', tag: 'llm-inference-batching-scheduler', change: '长尾比例 + 形状上限 + 性能阈值', finding: '三项同时改变导致超时且两份计划均未生成；下一步固定输入，只收紧形状上限。', tone: 'bg-pink' },
  { task: 'Bottle 修复', tag: 'fix-code-vulnerability', change: '头字段校验', finding: '代码行为通过，但 cwe_id 被写成字符串，触发原题已有的列表格式检查——失分定位到交付格式。', tone: 'bg-grape' },
]

export const bibtex = `@techreport{adam2026envedit,
  title       = {Change the Environment, Break the Shortcut:
                 Environment-side Editing Exposes the Fragility of RSI},
  author      = {Author A and Author B and Author C and Author D},
  institution = {Adam Team},
  year        = {2026},
  url         = {https://example.com/report}
}`
