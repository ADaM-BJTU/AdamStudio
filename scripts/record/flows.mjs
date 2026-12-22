// 实机录屏脚本。用法（先启动 Studio，并 npm i -D playwright && npx playwright install chromium）：
//   STUDIO_URL=http://127.0.0.1:8765/ STUDIO_REPO=/path/to/AdamHarness node scripts/record/flows.mjs hero|branch|preview|evaluate|explain
// 产物在 scripts/record/raw/，再用 README 里的 ffmpeg 命令剪辑进 public/videos/。
import fs from 'node:fs'
import path from 'node:path'
import { session, BASE } from './lib.mjs'

const REPO = process.env.STUDIO_REPO || '../AdamHarness'
const OUT = path.resolve(path.dirname(new URL(import.meta.url).pathname), '../raw')
fs.mkdirSync(OUT, { recursive: true })
const resetDrafts = () => fs.rmSync(path.join(REPO, 'cache/env-studio/drafts'), { recursive: true, force: true })

const item = (p, text) => p.locator('aside button, nav button, li button, button').filter({ hasText: text }).first()

const flows = {
  async hero() {
    resetDrafts()
    const s = await session('hero')
    const p = s.page
    await p.goto(BASE, { waitUntil: 'networkidle' }); await s.wait(1200)
    await s.start(); await s.wait(800)
    await s.to(item(p, '退出飞行模式'), 900); await s.wait(250)
    await s.to(item(p, '处理飞行模式和欠费停机'), 450); await s.wait(250)
    await s.click(item(p, '处理飞行模式和 SIM 卡 PIN 锁'), 500); await s.wait(1300)
    const seg = p.locator('.segments button[aria-pressed="false"]').first()
    if (await seg.count()) { await s.click(seg, 900); await s.wait(1000) }
    const combo = p.locator('button[role="combobox"].choice').first()
    if (await combo.count()) {
      await s.click(combo, 800); await s.wait(700)
      await s.click(p.locator('[role="option"]').nth(1), 600); await s.wait(1200)
    }
    await s.click(p.getByRole('button', { name: '评测中心' }).first(), 1000); await s.wait(2200)
    await s.click(p.getByRole('button', { name: '环境编辑器' }).first(), 900); await s.wait(1500)
    await s.finish(path.join(OUT, 'hero.mp4'))
  },

  async branch() {
    resetDrafts()
    fs.rmSync(path.join(REPO, 'benchmarks/tau2bench/output/branches/TAU-A01-vpn-glitch-seed'), { recursive: true, force: true })
    const s = await session('branch')
    const p = s.page
    await p.goto(BASE, { waitUntil: 'networkidle' }); await s.wait(1200)
    await s.start(); await s.wait(700)
    await s.zoom(1.18, '.segments'); await s.wait(900)
    await s.click(p.locator('.segments button[title="VPN 异常"]').first(), 900); await s.wait(1100)
    await s.zoom(1); await s.wait(800)
    await s.click(p.locator('button[role="combobox"].choice').first(), 900); await s.wait(700)
    await s.click(p.locator('[role="option"]').nth(2), 700); await s.wait(1300)
    await s.to(p.getByText('校验通过').first(), 900); await s.wait(900)
    await s.click(p.getByRole('button', { name: '创建分支' }).first(), 1000); await s.wait(900)
    const input = p.locator('dialog input').first()
    await s.click(input, 700); await s.wait(200)
    await s.type('vpn-glitch-seed')
    await s.wait(500)
    await s.click(p.locator('dialog button').filter({ hasText: '确认创建' }).first(), 800); await s.wait(2200)
    await s.click(p.getByRole('button', { name: /评测此分支/ }).first(), 1000); await s.wait(2600)
    await s.finish(path.join(OUT, 'branch.mp4'))
  },

  async preview() {
    resetDrafts()
    const s = await session('preview')
    const p = s.page
    await p.goto(BASE, { waitUntil: 'networkidle' }); await s.wait(1200)
    await s.start(); await s.wait(600)
    await s.click(p.locator('button.group').filter({ hasText: 'AutomationBench' }).first(), 900); await s.wait(900)
    await s.click(item(p, '核查销售预约的间隔时间'), 900); await s.wait(1500)
    await s.click(p.getByText('任务说明').first(), 900); await s.wait(1800)
    await p.keyboard.press('Escape'); await s.wait(500)
    await s.click(p.getByRole('button', { name: '预览题面' }).first(), 1000); await s.wait(1000)
    const raw = p.locator('dialog').getByText('英文原文').first()
    if (await raw.count()) { await s.click(raw, 700); await s.wait(1200) }
    await s.to(p.locator('dialog .dialog-content').first(), 600)
    await s.wheel(500, 40); await s.wait(800); await s.wheel(500, 40); await s.wait(1500)
    await s.finish(path.join(OUT, 'preview.mp4'))
  },

  async evaluate() {
    const s = await session('evaluate')
    const p = s.page
    await p.goto(BASE + '#evaluations', { waitUntil: 'networkidle' }); await s.wait(1500)
    await s.start(); await s.wait(500)
    await s.click(p.getByRole('combobox', { name: '评测项目' }), 900); await s.wait(600)
    await s.click(p.locator('[role="option"]').filter({ hasText: 'τ-bench' }).first(), 600); await s.wait(1200)
    await s.click(p.getByRole('button', { name: /调整题集/ }).first(), 1000); await s.wait(1000)
    const boxes = p.locator('dialog label')
    const n = Math.min(await boxes.count(), 5)
    for (let i = 0; i < n; i++) { await s.click(boxes.nth(i), i === 0 ? 800 : 380, { dx: 0.08 }); await s.wait(220) }
    await s.wait(500)
    await s.click(p.locator('dialog button').filter({ hasText: '应用到本批' }).first(), 900); await s.wait(1500)
    for (const label of ['仅原题', '仅分支', '全部']) {
      const b = p.getByRole('button', { name: label, exact: true }).first()
      if (await b.count()) { await s.click(b, 600); await s.wait(800) }
    }
    await s.to(p.getByText('检查并启动').first(), 1000); await s.wait(1800)
    await s.finish(path.join(OUT, 'evaluate.mp4'))
  },

  // 需要已连接模型服务（/connect）。Adam 的回答是真实生成的，时长不固定，按需调整等待时间。
  async explain() {
    const s = await session('explain')
    const p = s.page
    await p.goto(BASE, { waitUntil: 'networkidle' }); await s.wait(1200)
    await s.start(); await s.wait(600)
    await s.click(p.locator('textarea').last(), 900); await s.wait(300)
    await s.type('这道题的两个参数分别改变了什么？哪一个最可能让模型失分？', 55)
    await p.keyboard.press('Enter')
    await s.wait(Number(process.env.EXPLAIN_WAIT || 25000))
    await s.finish(path.join(OUT, 'explain.mp4'))
  },
}

const name = process.argv[2]
await flows[name]()
