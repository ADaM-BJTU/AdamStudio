import { lazy, Suspense, useState } from 'react'
import { ArrowRight, Check, Download, FileCode2, FileText, Folder, FolderOpen, ChevronRight } from 'lucide-react'
import { Link } from 'react-router-dom'
import { CopyButton } from '../ui/Misc'
import { Reveal } from '../ui/Reveal'
import packages from '../../data/packages.json'
import { asset } from '../../lib/asset'

const GuideTool = lazy(() => import('../../studio/Stage').then((m) => ({ default: m.GuideTool })))
const inbox = packages.find((p) => p.id === 'INBOX-01')!
const prompt = '帮我把 benchmarks/Inbox 接入评测中心，使用默认参数创建基线，再准备一次评测。'
const steps = [
  { title: '放好题包', body: '下载并解压，把 Inbox 文件夹放进 AdamHarness 的 benchmarks 目录。打开题面，先看看模型要完成什么任务。' },
  {
    title: '让 Adam 接入',
    body: '在模型菜单连接服务并选好模型。打开 Adam 助手的「总览」，发送下方指令。核对接入卡里的项目名和题目数量，点击「确认接入」。',
  },
  {
    title: '运行第一题',
    body: '在启动卡里展开「题单与预算」，确认分支为 INBOX-01-morning，重复次数为 1。核对模型和运行环境后，点击「确认运行」。',
  },
  {
    title: '读懂成绩',
    body: '点击「查看运行详情」。9 点的任务已完成，10 点的「回复邮件」才是最早到期的待办。模型输出与标准答案完全一致，得 1 分。',
  },
]

// 根据下载包的目录和题面绘制可切换的文件预览，标准答案单独展示。
function PackageFigure() {
  const [file, open] = useState(0)
  return (
    <div className="package-figure">
      <div className="package-path">
        <Folder size={17} /> benchmarks <ChevronRight size={14} /> <b>Inbox</b>
      </div>
      <div className="package-files">
        <div className="package-tree">
          <span>
            <FolderOpen />
            task-packages
          </span>
          <span>
            <FolderOpen />
            tasks / INBOX-01
          </span>
          <button aria-pressed={file === 0} onClick={() => open(0)}>
            <FileText />
            instruction.md
          </button>
          <button aria-pressed={file === 1} onClick={() => open(1)}>
            <FileCode2 />
            manifest.json
          </button>
          <span>
            <FolderOpen />
            datasets / raw
          </span>
          <button aria-pressed={file === 2} onClick={() => open(2)}>
            <FileText />
            expected.txt
          </button>
        </div>
        <div className="package-preview" key={file}>
          <small>{inbox.id}</small>
          {file === 0 ? (
            <>
              <h3>今天的待办</h3>
              {['领取快递', '回复邮件', '提交周报'].map((label, i) => (
                <div key={label} className="inbox-item">
                  <i>{i === 0 && <Check size={12} />}</i>
                  <time>{['09', '10', inbox.defaults.hour][i]}:00</time>
                  {label}
                </div>
              ))}
              <p>只输出最早到期的未完成事项名称。</p>
            </>
          ) : file === 1 ? (
            <>
              <h3>{inbox.title}</h3>
              <p>周报截止时间：{inbox.defaults.hour}:00</p>
              <p>可调范围：12:00 – 19:00</p>
              <p>评分方式：exact-text</p>
            </>
          ) : (
            <>
              <h3>回复邮件</h3>
              <p>评分器会逐字核对这份答案。</p>
            </>
          )}
        </div>
      </div>
    </div>
  )
}

export function Guide() {
  const [step, select] = useState(0)
  return (
    <section className="wrap publication" id="guide">
      <Reveal className="inbox-guide">
        <div className="guide-heading">
          <div>
            <div className="paper-label">使用说明</div>
            <h2>用 Inbox 跑通第一题。</h2>
          </div>
          <a href={asset('Inbox.zip')} download className="paper-action">
            <Download />
            下载 Inbox 题包
          </a>
        </div>
        <div className="guide-grid">
          <div className="guide-steps">
            {steps.map(({ title, body }, i) => (
              <div className="guide-step" key={title}>
                <button aria-expanded={step === i} onClick={() => select(i)}>
                  <small>0{i + 1}</small>
                  {title}
                  <ChevronRight />
                </button>
                {step === i && (
                  <div className="guide-copy">
                    <p>{body}</p>
                    {step === 1 && (
                      <div className="guide-prompt">
                        {prompt}
                        <CopyButton text={prompt} />
                      </div>
                    )}
                    {step === 0 && (
                      <Link to="/docs/zh/start">
                        查看部署指令 <ArrowRight />
                      </Link>
                    )}
                    {step === 3 && (
                      <Link to="/docs/zh/trace">
                        继续学习如何查 Trace <ArrowRight />
                      </Link>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>
          <figure className="guide-picture" aria-label={steps[step].title}>
            <div className={step === 0 ? 'guide-files' : 'guide-card'} key={step}>
              {step === 0 ? (
                <PackageFigure />
              ) : (
                <Suspense fallback={<span>加载工作台…</span>}>
                  <GuideTool step={step} select={select} />
                </Suspense>
              )}
            </div>
          </figure>
        </div>
      </Reveal>
    </section>
  )
}
