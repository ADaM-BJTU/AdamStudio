// 录屏工具：用 CDP screencast 抓高质量帧，ffmpeg 合成 H.264。
// 画面里注入一个假光标 + 点击涟漪（无头浏览器本身不画光标），并支持 CSS 镜头推拉。
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
export const FFMPEG = process.env.FFMPEG || 'ffmpeg'
export const BASE = process.env.STUDIO_URL || 'http://127.0.0.1:8876/'

const INIT = `
(() => {
  const css = document.createElement('style');
  css.textContent = \`
    #__cur { position: fixed; z-index: 2147483647; left: 0; top: 0; width: 26px; height: 26px; pointer-events: none;
      transform: translate(-3px,-2px); transition: transform .12s; filter: drop-shadow(0 3px 6px rgba(0,0,0,.28)); }
    #__cur.down { transform: translate(-3px,-2px) scale(.86); }
    .__ripple { position: fixed; z-index: 2147483646; width: 14px; height: 14px; margin: -7px 0 0 -7px; border-radius: 50%;
      background: rgba(243,75,38,.35); border: 2px solid rgba(243,75,38,.8); pointer-events: none; animation: __rp .6s ease-out forwards; }
    @keyframes __rp { to { transform: scale(4.2); opacity: 0; } }
    html.__zoom body { transition: transform .9s cubic-bezier(.22,1,.36,1); }
  \`;
  const mount = () => {
    document.head.appendChild(css);
    const c = document.createElement('div'); c.id = '__cur';
    c.innerHTML = '<svg viewBox="0 0 24 24" width="26" height="26"><path d="M4 2.5 20 11l-7.2 1.6L9.6 20z" fill="#17181b" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg>';
    document.body.appendChild(c);
    window.__curEl = c;
    // 隐藏 mac 本地缺少 OpenCode 运行时产生的提示（Linux 正式部署不会出现）
    new MutationObserver(() => {
      document.querySelectorAll('.toast').forEach(t => { if (/OpenCode/.test(t.textContent)) t.style.display = 'none' });
    }).observe(document.body, { subtree: true, childList: true, characterData: true });
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount); else mount();
  window.__moveCur = (x, y) => { const c = window.__curEl; if (c) { c.style.left = x + 'px'; c.style.top = y + 'px'; } };
  window.__click = (x, y, down) => {
    const c = window.__curEl; if (!c) return;
    c.classList.toggle('down', down);
    if (down) { const r = document.createElement('div'); r.className = '__ripple'; r.style.left = x + 'px'; r.style.top = y + 'px'; document.body.appendChild(r); setTimeout(() => r.remove(), 700); }
  };
  // 镜头：把 body 放大到 scale，并以 (x,y) 为中心
  window.__zoom = (scale, x, y) => {
    document.documentElement.classList.add('__zoom');
    const b = document.body;
    b.style.transformOrigin = x + 'px ' + y + 'px';
    b.style.transform = scale === 1 ? '' : 'scale(' + scale + ')';
  };
})();
`

export async function session(name, { width = 1600, height = 1000, dsf = 1.2 } = {}) {
  const browser = await chromium.launch()
  const ctx = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: dsf })
  await ctx.addInitScript(INIT)
  const page = await ctx.newPage()
  const cdp = await ctx.newCDPSession(page)
  const dir = path.join(here, 'frames', name)
  fs.rmSync(dir, { recursive: true, force: true })
  fs.mkdirSync(dir, { recursive: true })
  const frames = []
  let recording = false
  cdp.on('Page.screencastFrame', async (f) => {
    cdp.send('Page.screencastFrameAck', { sessionId: f.sessionId }).catch(() => {})
    if (!recording) return
    const file = path.join(dir, String(frames.length).padStart(6, '0') + '.jpg')
    fs.writeFileSync(file, Buffer.from(f.data, 'base64'))
    frames.push({ file, t: f.metadata.timestamp })
  })

  let cx = width / 2, cy = height / 2
  const h = {
    page,
    async start() {
      await cdp.send('Page.startScreencast', { format: 'jpeg', quality: 94, maxWidth: Math.round(width * dsf), maxHeight: Math.round(height * dsf), everyNthFrame: 1 })
      recording = true
      // 让光标在静止画面里也会刷新出帧
      await page.evaluate(([x, y]) => window.__moveCur(x, y), [cx, cy])
    },
    wait: (ms) => page.waitForTimeout(ms),
    async move(x, y, ms = 700) {
      const steps = Math.max(8, Math.round(ms / 16))
      const sx = cx, sy = cy
      for (let i = 1; i <= steps; i++) {
        const k = i / steps
        const e = k < 0.5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2
        const nx = sx + (x - sx) * e, ny = sy + (y - sy) * e
        await page.mouse.move(nx, ny)
        await page.evaluate(([a, b]) => window.__moveCur(a, b), [nx, ny])
        await page.waitForTimeout(16)
      }
      cx = x; cy = y
    },
    async to(locator, ms = 700, dx = 0.5, dy = 0.5) {
      const l = typeof locator === 'string' ? page.locator(locator).first() : locator
      await l.scrollIntoViewIfNeeded()
      const b = await l.boundingBox()
      if (!b) throw new Error('no box for ' + locator)
      await h.move(b.x + b.width * dx, b.y + b.height * dy, ms)
      return l
    },
    async click(locator, ms = 700, opt = {}) {
      if (locator) await h.to(locator, ms, opt.dx, opt.dy)
      await page.evaluate(([a, b]) => window.__click(a, b, true), [cx, cy])
      await page.mouse.down(); await page.waitForTimeout(90); await page.mouse.up()
      await page.evaluate(([a, b]) => window.__click(a, b, false), [cx, cy])
    },
    async type(text, delay = 70) {
      for (const ch of text) { await page.keyboard.type(ch); await page.waitForTimeout(delay + Math.random() * 40) }
    },
    async zoom(scale, locator) {
      let x = width / 2, y = height / 2
      if (locator) { const b = await page.locator(locator).first().boundingBox(); if (b) { x = b.x + b.width / 2; y = b.y + b.height / 2 } }
      await page.evaluate(([s, a, b]) => window.__zoom(s, a, b), [scale, x, y])
    },
    async wheel(dy, steps = 20) {
      for (let i = 0; i < steps; i++) { await page.mouse.wheel(0, dy / steps); await page.waitForTimeout(16) }
    },
    async finish(out, { fps = 30 } = {}) {
      recording = false
      await cdp.send('Page.stopScreencast').catch(() => {})
      await browser.close()
      if (frames.length < 2) throw new Error('no frames')
      // 按真实时间戳生成 concat 列表，再重采样成恒定帧率
      const list = frames.map((f, i) => {
        const next = frames[i + 1]
        const d = next ? Math.max(0.001, next.t - f.t) : 0.5
        return `file '${f.file}'\nduration ${d.toFixed(4)}`
      }).join('\n') + `\nfile '${frames.at(-1).file}'\n`
      const lf = path.join(dir, 'list.txt')
      fs.writeFileSync(lf, list)
      execFileSync(FFMPEG, ['-loglevel', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', lf,
        '-vf', `fps=${fps},scale=1920:-2:flags=lanczos,format=yuv420p`, '-c:v', 'libx264', '-preset', 'slow', '-crf', '20',
        '-movflags', '+faststart', '-an', out])
      console.log('wrote', out, frames.length, 'frames')
    },
  }
  return h
}
