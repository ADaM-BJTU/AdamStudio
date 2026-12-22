import clsx from 'clsx'
import { motion, useScroll, useSpring } from 'motion/react'
import { ArrowLeft, BookOpen, Calendar, FileText, Database, Route } from 'lucide-react'
import { useEffect, useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { BranchDiff } from '../components/report/BranchDiff'
import { RsiCollapseChart } from '../components/report/RsiCollapseChart'
import { TaskDumbbell } from '../components/report/TaskDumbbell'
import { Blobs } from '../components/ui/Blobs'
import { CopyButton, GithubIcon, Todo } from '../components/ui/Misc'
import { Reveal } from '../components/ui/Reveal'
import { bibtex, branchTypes, cases, designSteps, reportMeta, setup, tldr } from '../data/report'

const toc = [
  { id: 'tldr', label: 'TL;DR' },
  { id: 'motivation', label: '1 · 动机' },
  { id: 'editor', label: '2 · 环境编辑器' },
  { id: 'design', label: '3 · 困难分支设计' },
  { id: 'setup', label: '4 · 实验设置' },
  { id: 'results', label: '5 · 主要结果' },
  { id: 'cases', label: '6 · 案例分析' },
  { id: 'discussion', label: '7 · 讨论与局限' },
  { id: 'cite', label: '引用' },
]

const tocIds = toc.map((t) => t.id)
const linkIcons = [FileText, GithubIcon, Route, Database]

function useActiveSection(ids: string[]) {
  const [active, setActive] = useState(ids[0])
  useEffect(() => {
    let raf = 0
    // 取「顶部已越过视口 30% 线」的最后一个标题
    const update = () => {
      raf = 0
      const line = window.innerHeight * 0.3
      let cur = ids[0]
      for (const id of ids) {
        const el = document.getElementById(id)
        if (el && el.getBoundingClientRect().top <= line) cur = id
      }
      // 滚到底时高亮最后一节
      if (window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4) cur = ids[ids.length - 1]
      setActive(cur)
    }
    const onScroll = () => {
      if (!raf) raf = requestAnimationFrame(update)
    }
    update()
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onScroll)
    return () => {
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onScroll)
      cancelAnimationFrame(raf)
    }
  }, [ids])
  return active
}

function H2({ id, no, children, tone = 'bg-brand' }: { id: string; no?: string; children: ReactNode; tone?: string }) {
  return (
    <Reveal>
      <h2 id={id} className="mt-24 mb-6 flex scroll-mt-28 items-center gap-4 font-display text-[clamp(28px,3.4vw,40px)] font-bold tracking-tight text-ink">
        {no && <span className={clsx('grid h-11 w-11 shrink-0 place-items-center rounded-2xl font-mono text-base text-ink', tone)}>{no}</span>}
        {children}
      </h2>
    </Reveal>
  )
}

function Figure({ no, caption, children, wide = false }: { no: number; caption: ReactNode; children: ReactNode; wide?: boolean }) {
  return (
    <Reveal className={clsx('my-10', wide && 'lg:-mx-16')}>
      <figure>
        {children}
        <figcaption className="mt-4 text-sm leading-relaxed text-ink/55">
          <b className="text-ink">Figure {no}.</b> {caption}
        </figcaption>
      </figure>
    </Reveal>
  )
}

export default function Report() {
  const { scrollYProgress } = useScroll()
  const progress = useSpring(scrollYProgress, { stiffness: 140, damping: 24 })
  const active = useActiveSection(tocIds)

  return (
    <article>
      {/* 阅读进度条 */}
      <motion.div className="fixed inset-x-0 top-0 z-[70] h-1 origin-left bg-gradient-to-r from-brand via-sun to-lime" style={{ scaleX: progress }} />

      {/* ───── Header ───── */}
      <header className="relative isolate overflow-hidden pt-32 pb-16 sm:pt-40">
        <Blobs dim />
        <div className="dot-grid fade-mask absolute inset-0 -z-10" />
        <div className="wrap max-w-4xl text-center">
          <Reveal>
            <Link to="/" className="inline-flex items-center gap-1.5 text-sm text-ink/55 hover:text-ink">
              <ArrowLeft className="h-4 w-4" /> 返回首页
            </Link>
            <div className="mt-6 inline-flex items-center gap-2 rounded-full bg-ink px-3.5 py-1 text-xs font-semibold uppercase tracking-[.16em] text-white">
              <BookOpen className="h-3.5 w-3.5 text-lime" />
              {reportMeta.eyebrow}
            </div>
          </Reveal>
          <Reveal delay={0.05}>
            <h1 className="mt-7 font-display text-[clamp(40px,7vw,88px)] font-extrabold leading-[1.02] tracking-[-0.03em]">
              换个<span className="relative inline-block -rotate-2 rounded-xl bg-brand px-3 text-white">环境</span>，
              <br />
              RSI 还管用吗？
            </h1>
          </Reveal>
          <Reveal delay={0.1}>
            <p className="mx-auto mt-7 max-w-2xl text-lg leading-relaxed text-muted text-pretty">{reportMeta.subtitle}</p>
          </Reveal>
          <Reveal delay={0.15}>
            <div className="mt-8 flex flex-wrap items-center justify-center gap-x-5 gap-y-2 text-sm text-ink/70">
              {reportMeta.authors.map((a, i) => (
                <span key={a}>
                  {a}
                  <sup className="text-brand">{i < 2 ? '*' : ''}</sup>
                </span>
              ))}
            </div>
            <div className="mt-2 flex items-center justify-center gap-3 text-sm text-ink/45">
              <span>{reportMeta.affiliation}</span>·
              <span className="inline-flex items-center gap-1">
                <Calendar className="h-3.5 w-3.5" /> {reportMeta.date}
              </span>
            </div>
            <div className="mt-8 flex flex-wrap justify-center gap-2">
              {reportMeta.links.map((l, i) => {
                const Icon = linkIcons[i % linkIcons.length]
                return (
                  <a key={l.label} href={l.href} className="inline-flex items-center gap-2 rounded-full bg-ink px-4 py-2 text-sm font-medium text-white transition hover:-translate-y-0.5 hover:bg-brand">
                    <Icon className="h-4 w-4" /> {l.label}
                  </a>
                )
              })}
            </div>
          </Reveal>
        </div>

        {/* 首图：核心结论 */}
        <Reveal delay={0.2} className="wrap mt-16 max-w-5xl">
          <div className="rounded-[32px] bg-white/80 p-6 shadow-[0_40px_100px_-50px_rgba(23,24,27,.4)] ring-1 ring-ink/[.07] backdrop-blur sm:p-10">
            <RsiCollapseChart />
            <p className="mt-6 text-center text-sm text-ink/55">
              <b className="text-ink">Teaser.</b> 点击切换「原题 / 环境编辑后」：原题上各 RSI 方法均高于 Baseline，环境编辑后提升消失。
            </p>
          </div>
        </Reveal>
      </header>

      {/* ───── Body ───── */}
      <div className="wrap grid gap-10 pb-24 lg:grid-cols-[200px_minmax(0,1fr)] xl:grid-cols-[220px_minmax(0,1fr)_120px]">
        <aside className="hidden lg:block">
          <nav className="sticky top-28">
            <div className="mb-3 text-xs font-semibold uppercase tracking-[.18em] text-ink/40">目录</div>
            <ul className="relative space-y-0.5 border-l border-ink/10">
              {toc.map((t) => (
                <li key={t.id} className="relative">
                  {active === t.id && <motion.span layoutId="toc-active" className="absolute -left-px top-0 bottom-0 w-0.5 rounded-full bg-brand" />}
                  <a href={`#${t.id}`} className={clsx('block py-1.5 pl-4 text-sm transition-colors', active === t.id ? 'font-semibold text-ink' : 'text-ink/50 hover:text-ink')}>
                    {t.label}
                  </a>
                </li>
              ))}
            </ul>
          </nav>
        </aside>

        <div className="prose-report mx-auto w-full max-w-3xl">
          {/* TL;DR */}
          <section id="tldr" className="scroll-mt-28">
            <Reveal>
              <div className="relative overflow-hidden rounded-[28px] bg-ink p-7 text-white sm:p-9">
                <div className="absolute -right-10 -top-10 h-40 w-40 rounded-full bg-brand/50 blur-3xl" />
                <div className="relative text-xs font-semibold uppercase tracking-[.2em] text-lime">TL;DR</div>
                <div className="relative mt-5 grid gap-4 sm:grid-cols-3">
                  {tldr.map((t, i) => (
                    <div key={t.k} className="rounded-2xl bg-white/[.06] p-4 ring-1 ring-white/10">
                      <div className="font-display text-3xl font-extrabold text-white/90">{['✓', '↑', '✗'][i]}</div>
                      <div className="mt-2 text-[15px] font-semibold text-white">{t.k}</div>
                      <div className="mt-1 text-[13px] leading-relaxed text-white/60">{t.v}</div>
                    </div>
                  ))}
                </div>
              </div>
            </Reveal>
          </section>

          <H2 id="motivation" no="1">
            动机：提升来自能力，还是来自环境？
          </H2>
          <p>
            近来一批递归自我改进（RSI）方法在固定评测集上报告了稳定的提升。但固定评测的环境——初始状态、参数与验收方式——在多轮迭代中始终不变，
            方法有可能学到的是<strong>这一份环境的特定细节</strong>，而不是题目真正考查的能力。
          </p>
          <p>
            我们的做法是：<strong>保持题目考查的能力不变，只在环境侧加一条合理约束</strong>，做成可复现的题目分支，再在同条件下对比 Baseline 与各 RSI 方法。
            如果 RSI 的收益来自能力，它应当随环境迁移；如果来自对环境的拟合，收益会消失。
          </p>
          <p>
            <Todo>补充相关工作与问题定义</Todo>
          </p>

          <H2 id="editor" no="2" tone="bg-sky">
            环境编辑器
          </H2>
          <p>
            Adam Studio 把每道题描述为一个<strong>任务包</strong>：<code>manifest.json</code> 声明环境条件与预设，<code>task.py</code> 连接单题生成器与验收。
            公共框架提供 <code>describe</code> / <code>materialize</code> / <code>acceptance</code> / <code>run</code> 四个接口，训练 Agent 可以通过 Python、CLI 或 HTTP 调用同一套能力。
            每个分支可以在<strong>起点、参数、终点</strong>三处修改，并按改动时机分为三类：
          </p>
          <div className="not-prose my-8 grid gap-4 sm:grid-cols-3">
            {branchTypes.map((b, i) => (
              <Reveal key={b.key} delay={i * 0.08}>
                <motion.div whileHover={{ y: -6, rotate: i === 1 ? 0 : i === 0 ? -1 : 1 }} className={clsx('h-full rounded-[24px] p-5 text-ink', b.tone)}>
                  <div className="font-mono text-xs font-semibold text-ink/55">{b.en}</div>
                  <div className="mt-1 font-display text-xl font-bold">{b.name}</div>
                  <p className="!mb-0 mt-2 text-[14px] leading-relaxed text-ink/70">{b.desc}</p>
                  <div className="mt-4 rounded-xl bg-white/60 p-3 text-[13px] leading-snug">
                    <div className="font-mono text-[11px] text-ink/45">{b.example.task}</div>
                    <div className="mt-0.5 font-medium">{b.example.text}</div>
                  </div>
                </motion.div>
              </Reveal>
            ))}
          </div>

          <H2 id="design" no="3" tone="bg-lime">
            困难分支怎么设计
          </H2>
          <p>
            困难分支从原题已经考查的一项能力出发，增加一条合理的约束，观察模型在哪种条件下开始失分。下面用一个排期的小例子说明——试试右上角的开关：
          </p>
          <Figure no={1} caption="原题只需避开已有会议，最早可行为 10:00–10:30；困难分支要求会议间留 15 分钟，最早可行变为 10:15–10:45。验收时用这组正反例区分模型是否计入了新规则。">
            <BranchDiff />
          </Figure>
          <p>我们把制作与验收流程固定为五步：</p>
          <div className="my-8 space-y-3">
            {designSteps.map((s, i) => (
              <Reveal key={s.t} delay={i * 0.05}>
                <div className="group flex gap-4 rounded-2xl bg-white p-4 ring-1 ring-ink/[.07] transition hover:ring-ink/20">
                  <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-ink font-mono text-sm font-bold text-lime transition-transform group-hover:rotate-[-8deg]">{i + 1}</span>
                  <div>
                    <div className="font-semibold text-ink">{s.t}</div>
                    <div className="mt-0.5 text-[15px] leading-relaxed text-ink/65">{s.d}</div>
                  </div>
                </div>
              </Reveal>
            ))}
          </div>

          <H2 id="setup" no="4" tone="bg-sun">
            实验设置
          </H2>
          <p>
            我们从 Terminal-Bench 2.1 的 hard-suite-v2.1 中挑出 8 对「原题 / 分支」，组成 <code>RSI-TB21-v1</code>。其中 5 对为<strong>差异组</strong>，
            3 对为<strong>对照组</strong>，用于排除「分支只是更难」这一解释。
          </p>
          <Reveal>
            <div className="my-8 overflow-hidden rounded-[24px] bg-white ring-1 ring-ink/[.07]">
              {setup.map(([k, v], i) => (
                <div key={k} className={clsx('grid grid-cols-[120px_1fr] gap-4 px-5 py-3.5 text-[15px] sm:grid-cols-[160px_1fr]', i % 2 === 1 && 'bg-paper/70')}>
                  <span className="text-ink/50">{k}</span>
                  <span className={clsx('font-medium text-ink', v === '待补充' && 'text-ink/40')}>{v === '待补充' ? <Todo>{k}</Todo> : v}</span>
                </div>
              ))}
            </div>
          </Reveal>

          <H2 id="results" no="5" tone="bg-pink">
            主要结果
          </H2>
          <p>
            <strong>总体上</strong>，原题上所有 RSI 方法都显著高于 Baseline；加上环境侧修改后，Baseline 下降符合预期，但 RSI 方法相对 Baseline 的提升基本归零，部分方法甚至低于 Baseline。
          </p>
          <Figure no={2} wide caption="各方法在原题与环境编辑后分支上的通过率。虚线为 Baseline，柱下徽章为相对 Baseline 的提升。">
            <div className="rounded-[28px] bg-white p-6 ring-1 ring-ink/[.07] sm:p-8">
              <RsiCollapseChart />
            </div>
          </Figure>
          <p>
            <strong>逐题来看</strong>，差异组中 RSI 在原题上的提升在分支上翻转为持平或负值；而对照组的提升在分支上依然保留，说明失效并非仅仅因为分支更难。
          </p>
          <Figure no={3} wide caption="逐题对比。每行两条轨道：上为原题，下为环境编辑后；连线绿色表示 RSI 优于 Baseline，红色表示劣于 Baseline。">
            <TaskDumbbell />
          </Figure>
          <p>
            <Todo>补充统计检验、方差与按模型拆分的结果</Todo>
          </p>

          <H2 id="cases" no="6" tone="bg-grape">
            案例分析
          </H2>
          <p>逐项评分与 ACP 轨迹让我们能把每一次失分落到具体原因：新增规则、原有交付要求，还是运行超时。</p>
          <div className="my-8 grid gap-4 sm:grid-cols-2">
            {cases.map((c, i) => (
              <Reveal key={c.tag} delay={(i % 2) * 0.08} className={clsx(i === cases.length - 1 && cases.length % 2 === 1 && 'sm:col-span-2')}>
                <motion.div whileHover={{ y: -4 }} className="h-full rounded-[24px] bg-white p-5 ring-1 ring-ink/[.07]">
                  <div className="flex items-center justify-between gap-3">
                    <span className="font-display text-lg font-bold text-ink">{c.task}</span>
                    <span className={clsx('h-3 w-3 rounded-full', c.tone)} />
                  </div>
                  <div className="font-mono text-[11px] text-ink/40">{c.tag}</div>
                  <div className={clsx('mt-3 inline-block rounded-lg px-2.5 py-1 text-[13px] font-semibold', c.tone, c.tone === 'bg-grape' ? 'text-white' : 'text-ink')}>{c.change}</div>
                  <p className="!mb-0 mt-3 text-[14.5px] leading-relaxed text-ink/70">{c.finding}</p>
                </motion.div>
              </Reveal>
            ))}
          </div>

          <H2 id="discussion" no="7" tone="bg-mint">
            讨论与局限
          </H2>
          <ul>
            <li>
              <strong>环境编辑是低成本的鲁棒性探针。</strong>一个分支通常只改一个主要因素，却足以区分「真正掌握能力」与「拟合了环境细节」。
            </li>
            <li>
              <strong>对照组很重要。</strong>只看差异组会把「更难」与「失效」混为一谈。
            </li>
            <li>
              <strong>局限：</strong>
              <Todo>样本规模、模型覆盖、单次试跑方差等</Todo>
            </li>
          </ul>

          <H2 id="cite">引用</H2>
          <Reveal>
            <div className="relative overflow-hidden rounded-[24px] bg-ink">
              <div className="flex items-center justify-between border-b border-white/10 px-5 py-3">
                <span className="font-mono text-xs text-white/50">BibTeX</span>
                <CopyButton dark text={bibtex} />
              </div>
              <pre className="overflow-x-auto p-5 font-mono text-[13px] leading-6 text-white/85">{bibtex}</pre>
            </div>
          </Reveal>
        </div>
      </div>
    </article>
  )
}
