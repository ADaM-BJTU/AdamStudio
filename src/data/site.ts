/**
 * 全站文案与列表数据集中在这里，改内容不用动组件。
 */

export const site = {
  name: 'Adam Studio',
  tagline: '编辑环境，看见真实能力',
}

export const navLinks = [
  { label: '环境编辑器', to: '/#editor' },
  { label: 'Benchmark 接入', to: '/#benchmarks' },
  { label: '评测中心', to: '/#evaluations' },
  { label: 'Trace', to: '/#traces' },
  { label: '使用说明', to: '/docs/zh/start' },
  { label: '技术报告', to: '/report' },
]

/** 跑马灯里的评测与执行框架（取自仓库 benchmarks/ 与 harnesses/） */
export const benchmarks = [
  { name: 'τ²-bench', color: 'bg-brand' },
  { name: 'Terminal-Bench 2.1', color: 'bg-grape' },
  { name: 'SkillsBench v1.1', color: 'bg-lime' },
  { name: 'AutomationBench', color: 'bg-sky' },
  { name: 'SWE-Bench Pro', color: 'bg-sun' },
  { name: 'LiveCodeBench', color: 'bg-mint' },
  { name: 'GDPval', color: 'bg-pink' },
  { name: 'MobileGym++', color: 'bg-coral' },
  { name: 'JobBench', color: 'bg-grape' },
  { name: 'WorkBuddy', color: 'bg-sky' },
]
export const harnesses = ['OpenCode', 'Codex', 'DeepSeek', 'RRSI · Terminus-2']

export const stats = [
  { value: 136, suffix: '', label: '参数化题包', note: 'τ² 20 · AutomationBench 30 · SkillsBench 63 · TB2.1 23', tone: 'bg-lime' },
  { value: 10, suffix: '+', label: '原生评测接入', note: '评分以各评测原生结果为准', tone: 'bg-sky' },
  { value: 4, suffix: '', label: '执行框架', note: 'OpenCode · Codex · DeepSeek · RRSI', tone: 'bg-sun' },
  { value: 3, suffix: '', label: '分支类型', note: 'initial · interaction · combined', tone: 'bg-pink' },
]

export const news = [
  {
    tag: '技术报告',
    date: '2026-12',
    title: '换个环境，RSI 还管用吗？',
    desc: '在 Terminal-Bench 2.1 上，对照原题与困难分支，观察自我改进方法的收益如何变化。',
    to: '/report',
    cover: 'report' as const,
  },
  {
    tag: '方法论',
    date: '2026-11',
    title: '困难分支设计经验',
    desc: '从原题已考查的一项能力出发，增加一条合理约束，观察模型在哪种条件下开始失分。',
    to: '/report#design',
    cover: 'design' as const,
  },
  {
    tag: '发布',
    date: '2026-10',
    title: 'Adam Studio 正式版发布',
    desc: '本机运行的环境编辑器、评测中心与 Trace 中心，内置更新中心，一键重建重启。',
    to: '/#editor',
    cover: 'release' as const,
  },
]

export const quickstart = ['./studio.sh setup', './studio.sh doctor', './studio.sh start']
