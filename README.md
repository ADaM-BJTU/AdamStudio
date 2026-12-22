# Adam Studio · 宣传网站

Vite + React 19 + TypeScript + Tailwind CSS v4 + Motion。

```bash
npm install
npm run dev      # http://localhost:5173
npm run build    # 产物在 dist/
```

## 页面

| 路由 | 内容 |
| --- | --- |
| `/` | 动态标题 · 环境编辑器与 Adam 对照计划 · Benchmark 接入 · 评测中心 · Trace 管理中心 · 评测跑马灯 · 技术报告预告 · 动态 · 快速开始 |
| `/docs/zh/start` | 使用说明：部署、模型、功能配置、接入评测、复盘与日常维护 |
| `/report` | 环境编辑器技术报告：TL;DR · 动机 · 环境编辑器 · 困难分支设计（交互排期图）· 实验设置 · 结果（柱状切换图 + 逐题哑铃图）· 案例 · 讨论 · BibTeX |

## 改内容只改 `src/data/`

- `src/data/site.ts`：导航、评测列表、数据卡、动态、快速开始命令。
- `src/data/report.ts`：报告标题作者、TL;DR、RSI 方法、**实验数据**、分支类型、案例、BibTeX。
  - 现在的数值是 **示例数据**。换成真实结果后把 `SAMPLE_DATA` 改成 `false`，图表上的「示例数据」标记会消失。
  - `tasks` 里的题目与分支取自仓库 `RSI-TB21-v1.json`（差异组 5 对 + 对照组 3 对）。
- 正文里黄色高亮的「待补充」用 `<Todo>` 标出，全局搜索 `<Todo` 就能找到所有待填位置。

## 交互工作台

`/docs/zh/inbox` 提供 Inbox 图文说明，左侧切换步骤，右侧可查看文件、确认接入、运行与查看成绩。

首页的 `#editor`、`#benchmarks`、`#evaluations`、`#traces` 分别定位四个场景。每个场景停稳后自动演示，点击工作台会暂停。底栏可跳步、继续或重播。开启减少动态效果时默认手动操作。

- `src/components/home/RealStudio.tsx` 控制滚动进度与分镜，单颗流体球跟随各幕的 `data-orb-seat`。`src/studio/Stage.tsx` 将 Studio 的 React 界面和独立样式挂到 Shadow DOM。
- `src/data/packages.json` 提供八个题包的参数和预设。手动编辑、分支和会话只保留在当前页面。助手按本地示例和关键词展示工具结果。
- `public/Inbox.zip` 是接入示例的标准文本题包。解压到 Studio 的 benchmarks 目录后，从 Adam 总览选择「接入新评测」。
- `src/data/traceRecords.json` 保存同一条 GLM 回复在 3 次和 4 次工具预算下的两条执行轨迹、原生指标和模型复盘原文。批量调度使用本地队列预演；TodoList 支持引用定位，其他题库展示调度记录。
- `src/data/trials.json` 是 TodoList 两次试次（92c85c11、410207df）的公开摘录，包括原生检查、用量、工具参数和每步清单状态。定时和运行演示使用既有记录。

## 美术素材

- `public/art/3d/`：Microsoft [Fluent Emoji](https://github.com/microsoft/fluentui-emoji) 3D 版，MIT 许可（见 `public/art/LICENSE-fluentui-emoji.txt`）。
- Adam 标志与助手图标来自 AdamHarness 仓库 `env_studio/frontend/public/`。
- 最新动态插图由 `components/home/News.tsx` 直接生成 SVG 线稿。

## 目录

```text
src/
├── data/               文案与数据（site.ts / report.ts）
├── studio/             原生工作台、工具卡、流体球与交互场景
├── pages/              Home · Docs · Report · NotFound
├── components/
│   ├── layout/         Navbar（悬浮胶囊导航）· Footer
│   ├── home/           首页各区块（Hero、RealStudio、News …）
│   ├── report/         RsiCollapseChart · TaskDumbbell · BranchDiff
│   └── ui/             Reveal · Blobs · Button · SectionHeading · CountUp · …
└── styles/index.css    设计 token（品牌朱红 #F34B26 + 辅助色）与报告排版
```

## 部署

纯静态站点，`dist/` 可直接放到 Vercel / Netlify / Cloudflare Pages。
使用 BrowserRouter，静态托管需要把未知路径回退到 `index.html`（上述平台默认或一行配置即可）；
若部署到 GitHub Pages，可在 `main.tsx` 中把 `BrowserRouter` 换成 `HashRouter`。
