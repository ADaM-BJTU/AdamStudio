import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, ChevronDown, GitBranch, RefreshCw, RotateCw, Tag } from 'lucide-react'
import { errorText, request } from '../environment'
import { Sheet } from './EvaluationSheet'
import { FormattedText } from './FormattedText'
import { LiquidUpdate } from './LiquidUpdate'
import './updates.css'

/** 服务端一次重启的进度：phase 是阶段；failed 时 detail 是原因（重启没有做，Studio 仍在运行重启前的版本）。 */
type Progress = { phase: 'rebuilding' | 'checking' | 'restarting' | 'failed'; detail: string }
/** changes 是本地改动的数量：tracked 未提交的修改、untracked 未跟踪的文件、ahead 当前版本之上的本地提交。tag 是指向当前提交的标签，有本地提交时没有，base 是它之前最近的那一个。 */
type Local = {
  tag: string | null; base: string | null; commit: string; branch: string; dirty: boolean
  changes: { tracked: number; untracked: number; ahead: number }
  restart: boolean; restarting: Progress | null
}
type Release = { tag: string; repository: string; notes: string; published: string | null; url: string }
type Check = { release: Release | null; available: boolean; local: Local }
type Phase = 'idle' | 'checking' | 'ready' | 'fetching' | 'applying' | 'done' | 'restarting'

/** 重启进行中，服务端各阶段在页面上的说法。 */
const rebooting: Record<Progress['phase'], string> = {
  rebuilding: '正在按新代码安装依赖并重新构建，通常需要一两分钟。请不要关闭 Studio。',
  checking: '正在检查新版本能否启动…',
  restarting: '正在重启 Studio，页面会自动刷新…',
  failed: '',
}
/** 重启最多等多久：服务端重新构建和自检各有限时，这里比它们的和再宽一些。 */
const REBOOT_LIMIT = 45 * 60 * 1000

/** 两个工作区共用入口。只在本机显示，打开前不访问 GitHub。 */
export function UpdateCenter() {
  const [open, show] = useState(false)
  if (!['localhost', '127.0.0.1', '[::1]'].includes(location.hostname)) return null
  return <>
    <button type="button" className="update-entry" title="更新中心" aria-haspopup="dialog" onClick={() => show(true)}>
      更新中心<ChevronDown />
    </button>
    {open && <UpdateDialog close={() => show(false)} />}
  </>
}

function UpdateDialog({ close }: { close: () => void }) {
  const [local, setLocal] = useState<Local>()
  const [release, setRelease] = useState<Release | null>()
  const [phase, setPhase] = useState<Phase>('idle')
  const [step, setStep] = useState<Progress | null>(null)
  const [message, inform] = useState('')
  const [error, fail] = useState('')
  const pending = useRef<AbortController | null>(null)
  const busy = phase === 'fetching' || phase === 'applying' || phase === 'restarting'

  useEffect(() => {
    const ctl = new AbortController()
    request<Local>('updates', undefined, ctl.signal).then(data => {
      setLocal(data)
      if (data.restarting?.phase === 'failed') { setStep(data.restarting); fail(data.restarting.detail) }
      // 页面是在重启进行中打开或刷新的：接着等服务回来。
      if (data.restarting && data.restarting.phase !== 'failed') { setStep(data.restarting); setPhase('restarting'); void follow(ctl) }
      else if (data.restart) setPhase('done')
    }).catch(e => { if (!ctl.signal.aborted) fail(errorText(e)) })
    return () => { ctl.abort(); pending.current?.abort() }
  }, [])

  async function check() {
    const ctl = pending.current = new AbortController()
    setPhase('checking'); fail(''); inform(''); setRelease(undefined)
    try {
      const data = await request<Check>('updates/check', {}, ctl.signal)
      setLocal(data.local); setRelease(data.release)
      if (data.local.restart) return setPhase('done')
      setPhase(data.available ? 'ready' : 'idle')
      if (!data.release) inform('这个仓库还没有发布正式版本。')
      else if (!data.available) inform('当前版本已是最新，或高于最新正式版。')
    } catch (e) {
      if (!ctl.signal.aborted) { setPhase('idle'); fail(errorText(e)) }
    }
  }

  function cancel() {
    pending.current?.abort()
    setPhase('ready'); inform('已取消安装，当前代码未切换。')
  }

  async function install() {
    if (phase !== 'ready' || !release || !local) return
    const ctl = pending.current = new AbortController()
    const selection = { commit: local.commit, tag: release.tag, repository: release.repository }
    setPhase('fetching'); inform(''); fail('')
    try {
      const { target } = await request<{ target: string }>('updates/prepare', selection, ctl.signal)
      // 下载只写 Git 对象；用户取消后，即使下载请求在服务端完成，也不会切换工作区。
      if (ctl.signal.aborted) return
      pending.current = null
      setPhase('applying')
      const { tag, commit, kept } = await request<{ tag: string; commit: string; kept: { tracked: number; untracked: number; commits: number } }>(
        'updates/apply', { ...selection, target })
      // 本地改动跟着一起到了新版：接上去的本地提交让当前提交不再指向标签，版本按它之前的那个标签显示。
      setLocal({ tag: kept.commits ? null : tag, base: tag, commit, branch: '', dirty: kept.tracked + kept.untracked > 0,
        changes: { tracked: kept.tracked, untracked: kept.untracked, ahead: kept.commits }, restart: true, restarting: null })
      setPhase('done')
    } catch (e) {
      if (!ctl.signal.aborted) { setPhase('idle'); fail(errorText(e)) }
    }
  }

  // 重启在服务端进行（重新构建、自检，再在原进程里退出并换成新进程）；这里每两秒读一次状态，服务回来后刷新页面。
  async function follow(ctl: AbortController) {
    let stopping = false, misses = 0
    const deadline = Date.now() + REBOOT_LIMIT
    while (!ctl.signal.aborted && Date.now() < deadline) {
      await new Promise<void>(resolve => window.setTimeout(resolve, 2000))
      let data: Local
      try { data = await request<Local>('updates', undefined, ctl.signal) }
      catch {
        // 服务正在退出，连接被拒是预期中的：接着等新进程。
        if (ctl.signal.aborted) return
        stopping = true; setStep({ phase: 'restarting', detail: '' })
        // 退出只占几秒。开始退出之后连续两分钟连不上，是新进程没有起来。
        if (++misses >= 60) { setPhase(local?.restart ? 'done' : 'idle'); fail('Studio 没有重新启动，请到运行它的终端里查看原因。') }
        continue
      }
      misses = 0
      if (data.restarting?.phase === 'failed') {
        // 没有重启：带着原因回到重启前的界面，可以再试一次。
        setLocal(data); setStep(data.restarting); setPhase(data.restart ? 'done' : 'idle'); fail(data.restarting.detail)
        return
      }
      if (data.restarting?.phase === 'restarting') stopping = true
      setStep(data.restarting ?? null)
      // 见过"正在退出"之后服务又给出状态，就是新进程起来了。
      if (stopping && !data.restarting) { location.reload(); return }
    }
    if (!ctl.signal.aborted) { setPhase(local?.restart ? 'done' : 'idle'); fail('重启没有在限定时间内完成，请到终端里查看。') }
  }

  async function reboot() {
    const ctl = pending.current = new AbortController()
    setPhase('restarting'); fail(''); inform(''); setStep(null)
    try {
      await request<{ rebuild: boolean }>('updates/restart', {}, ctl.signal)
      await follow(ctl)
    } catch (e) {
      if (!ctl.signal.aborted) { setPhase('idle'); fail(errorText(e)) }
    }
  }

  const tip = phase === 'fetching' ? '正在下载并核对标签，可取消安装。'
    : phase === 'applying' ? '正在切换代码，请勿关闭 Studio。'
    : phase === 'ready' ? message || '将切换至此标签，本地改动会一起带过去。更新后需重启 Studio。'
    : phase === 'done' ? '代码已切换，重启 Studio 后生效。'
    : phase === 'restarting' ? (step ? rebooting[step.phase] : '正在重启…')
    : message
  return <Sheet title="更新中心" className="update-center" close={() => {
    if (phase === 'fetching') cancel()
    else if (!busy) close()
  }}>
    <div className="update-body scroll">
      <div className="update-version">
        <div>
          <div className="update-product">Adam Studio</div>
          <h3>{local ? local.tag || (local.base ? `${local.base} + 本地提交` : '开发版') : '当前版本'}</h3>
          {local && <div className="update-source"><GitBranch />{local.branch || '标签检出'}<code>{local.commit.slice(0, 8)}</code></div>}
        </div>
        {phase === 'ready' || phase === 'fetching' || phase === 'applying' || phase === 'done'
          ? <LiquidUpdate state={phase} start={install} cancel={cancel} />
          : <button className="btn check-version" disabled={phase !== 'idle' || (!local && !error)} onClick={check}>
              <RefreshCw className={phase === 'checking' || phase === 'restarting' ? 'spin' : ''} />
              {phase === 'checking' ? '正在检查' : phase === 'restarting' ? '正在重启' : '检查更新'}
            </button>}
      </div>
      {/* 本地改动不拦更新：这里只说清楚有什么、会怎么处理。合不上的文件在安装时由服务端拒绝并列出来（见下面的 error）。 */}
      {local && local.changes.tracked + local.changes.untracked + local.changes.ahead > 0 && <p className="update-note">
        本地改动会跟着一起到新版：{[
          local.changes.tracked > 0 && `${local.changes.tracked} 个文件的修改`,
          local.changes.untracked > 0 && `${local.changes.untracked} 个未跟踪的文件`,
          local.changes.ahead > 0 && `${local.changes.ahead} 个本地提交`,
        ].filter(Boolean).join('、')}。
        只有和新版把同一处改成不一样样子的文件才会拦下并列出来。
      </p>}
      {tip && <p role="status" className="update-tip">{tip}</p>}
      {/* 重启在原进程里进行：进程、终端和端口都不变，所以不需要到终端里重新启动。 */}
      {local && phase !== 'restarting' && <div className="update-restart">
        <button className="btn" disabled={busy} onClick={() => void reboot()}>
          <RotateCw />{local.restart ? '重新构建并重启' : '重启 Studio'}
        </button>
        <span>{local.restart ? '按新代码安装依赖、构建网页，然后重启。' : '端口和终端都不变。'}</span>
      </div>}
      {error && <p role="alert" className="error">{error}</p>}
      {release && <section className="release-notes">
        <div className="release-title"><Tag /><b>{release.tag}</b>{release.published?.slice(0, 10)}
          <a href={release.url} target="_blank" rel="noopener noreferrer">GitHub Release<ArrowUpRight /></a>
        </div>
        <FormattedText text={release.notes || '此版本没有附加说明。'} />
      </section>}
      {release === undefined && !error && <p className="update-tip">{phase === 'checking' ? '正在读取 GitHub Release…' : phase !== 'done' && phase !== 'restarting' && '检查 GitHub 上的最新正式版，查看版本说明后再决定是否更新。'}</p>}
      <small>Adam Studio 使用 <a href="/licenses/MiSans.pdf" target="_blank" rel="noopener noreferrer">MiSans</a>、<a href="/licenses/Inter.txt" target="_blank" rel="noopener noreferrer">Inter</a> 和 <a href="/licenses/JetBrainsMono.txt" target="_blank" rel="noopener noreferrer">JetBrains Mono</a> 字体。</small>
    </div>
  </Sheet>
}
