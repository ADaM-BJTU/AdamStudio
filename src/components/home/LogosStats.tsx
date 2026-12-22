import clsx from 'clsx'
import { benchmarks, harnesses, stats } from '../../data/site'
import { CountUp } from '../ui/Count'
import { Reveal } from '../ui/Reveal'

export function LogoMarquee() {
  const row = [...benchmarks, ...benchmarks]
  return (
    <section className="py-10">
      <p className="text-center text-xs font-semibold uppercase tracking-[.2em] text-ink/40">已接入的原生评测与执行框架</p>
      <div className="edge-mask mt-6 overflow-hidden">
        <div className="flex w-max animate-marquee gap-3 hover:[animation-play-state:paused]">
          {row.map((b, i) => (
            <span key={i} className="inline-flex items-center gap-2.5 whitespace-nowrap rounded-full border border-ink/10 bg-white px-5 py-2.5 font-display text-[15px] font-semibold text-ink/80">
              <span className={clsx('h-2.5 w-2.5 rounded-full', b.color)} />
              {b.name}
            </span>
          ))}
        </div>
      </div>
      <div className="mt-5 flex flex-wrap justify-center gap-2">
        {harnesses.map((h) => (
          <span key={h} className="rounded-full bg-ink/[.05] px-3 py-1 font-mono text-xs text-ink/60">
            {h}
          </span>
        ))}
      </div>
    </section>
  )
}

export function Stats() {
  return (
    <section className="wrap py-14">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {stats.map((s, i) => (
          <Reveal key={s.label} delay={i * 0.08}>
            <div className={clsx('group relative h-full overflow-hidden rounded-[28px] p-6 transition-transform duration-500 hover:-translate-y-1 hover:rotate-[-1deg] sm:p-7', s.tone)}>
              <div className="font-display text-[clamp(48px,6vw,76px)] font-extrabold leading-none tracking-tight">
                <CountUp value={s.value} suffix={s.suffix} />
              </div>
              <div className="mt-3 text-base font-semibold">{s.label}</div>
              <div className="mt-1 text-xs leading-relaxed text-ink/60">{s.note}</div>
              <div className="absolute -right-6 -bottom-6 h-24 w-24 rounded-full bg-white/30 transition-transform duration-700 group-hover:scale-150" />
            </div>
          </Reveal>
        ))}
      </div>
    </section>
  )
}
