# AdamHarness

在浏览器里查看评测题目、调整环境、提交评测，再让 Adam 根据原生评分和轨迹解释结果。Studio 在本机运行，Adam 由项目内的 OpenCode 提供，不依赖你原来使用的编程助手。

**首次安装请看 [DEPLOY.md](DEPLOY.md)**。可以把这句话交给现有的 AI 助手：

> 在当前仓库按 DEPLOY.md 部署 AdamHarness。先验证 Studio，再帮我配置 Adam。密钥由我在本机填写，不要读取或回显。不要启动评测、发布监控或开放公网端口。

## 本机启动

面向 Linux x86-64（AVX2），需要 Bash、Git、uv、Node.js 22.12+、npm 和 ripgrep。首次安装需要访问软件源。

```bash
./studio.sh setup
./studio.sh doctor
./studio.sh start
```

浏览器打开 <http://127.0.0.1:8765>，按 `Ctrl+C` 停止。下次只需 `./studio.sh start`。

- **看题**：无需 API key、Docker 或完整数据集。磁盘上有题包时，每道题都有可调的编辑维度，可打开 `TAU-A01` 预览题面、调整参数。
  公开版不随包分发任何评测的题包和数据，刚装好时没有题目；按 [NOTICE.md](NOTICE.md) 所列的上游自行获取，或接入自己的评测（见下面的「接入新评测」）。
- **使用 Adam**：打开 <http://127.0.0.1:8765/connect>（或模型菜单底部的“连接新的模型服务”），用登录授权、API Key 或自定义接口（OpenAI 兼容的 Chat Completions，或 Responses API）连接一个模型服务，再给它选一个模型；密钥由 Studio 写进本机的 `.env`。同一页面的「联网检索（可选）」填 Exa 的 API Key 即可让 Adam 搜索网页、读取网页正文，随时可以关闭。
预览解读、对话会把所需内容发往你配置的模型服务，可能产生费用。
- **跑评测**：需要另外安装对应的上游代码、数据、评测运行环境和凭据。Studio 可启动不代表所有评测都能运行。评测报告以原生评分为准。
- **更新与重启**：在运行 Studio 的电脑上打开「更新中心」，可以检查 GitHub 上的最新正式版、读更新日志并安装；之后点「重新构建并重启」，Studio 在原进程里重启，端口和终端都不变。
  本地改动会一起带到新版：没提交的修改、新装的评测、本地提交都保留；只有和新版把同一处改得不一样的文件才会拦下并列出来。

## 随包内容

公开版只含项目自己的代码：适配器、统一接口、入口脚本和生成脚本。评测的题包、案例和数据各有上游许可，不随包分发，见 [NOTICE.md](NOTICE.md)。

| 组件 | 源码包内 | 使用前还需要 |
| --- | --- | --- |
| Studio / Adam | 工作台、后端、助手、工具与接入技能 | `setup` 安装运行时；对话需要自有模型 |
| [τ²](benchmarks/tau2bench/README.md) | 适配器与题包生成脚本 | 自行获取案例与题包；验收和运行需另装上游及专用环境 |
| [AutomationBench](benchmarks/automationbench/README.md) | 适配器与题包生成脚本 | 自行获取案例与题包；验收和运行需另装上游及专用环境 |
| [SkillsBench](benchmarks/skillsbench-v1.1/AGENTS.md) | 适配器与入口脚本 | 自行获取题包定义和原题后才列入编辑器；运行还需专用引擎 |
| Terminal-Bench、SWE-Bench Pro、WorkBuddy | 接口适配器、部分启动脚本 | 独立题库、任务包、镜像或授权运行器；不附带内部实验分支 |
| 其他原生评测 | `bench.sh`、`src/baseline/` 与各入口 | 见 [评测声明](configs/benchmarks.json) 和 [上游版本](configs/sources.lock.json)；[离线评分示例](benchmarks/livecodebench/README.md) |

`bench.sh` 是原生评测入口，`studio.sh` 是工作台入口，两者不共用 Python 虚拟环境。确认评测运行条件后再执行 `./bench.sh run <评测>`。部分评测会启动特权容器，请在隔离环境中运行，不要把个人目录挂给待测程序。

## 目录与数据

```text
AdamHarness/
├── studio.sh · DEPLOY.md           本机安装、自检与启动
├── .opencode/                      Adam 提示词、权限、工具和接入技能
├── env_studio/                     浏览器工作台、后端和助手通道模板
├── env_interface/                  题目、分支、轨迹和评分的统一接口
├── harnesses/                      执行框架声明及各自的运行环境
├── benchmarks/                     评测入口、适配所需的题包及本地产物
├── bench.sh · src/baseline/        原生评测入口与调度
├── envscaler/ · configs/           评测模型模板、版本、价格、运行声明和本机设置模板
├── monitor/ · tools/               本地监控和试次效率统计
└── scripts/                        环境准备和维护工具
```

私有配置和数据留在部署机：`.env`、`env_studio/opencode.json`、`envscaler/shared/llm.yaml`、`configs/machine.toml`（本机的地址、代理和网段）、`configs/pricing.local.yaml`（本机的模型单价，可以没有）、`cache/env-studio/`、`benchmarks/<评测>/output/` 及本地分支目录。浏览器不是数据备份。升级前见 [备份与恢复](DEPLOY.md#备份与恢复)。

接入新评测见 [connect-benchmark](.opencode/skills/connect-benchmark/SKILL.md)：只往 `benchmarks/<评测>/` 和 `env_interface/adapters/<评测>/` 里加文件（需要时加一个 `tools/collectors/` 下的采集器和本机单价），不改随版本更新的公共文件，更新时就不会有冲突。

## 许可证

自有代码以 [MIT + NO CLAUDE License（MITNC-1.0）](LICENSE) 授权：MIT 的宽松条款，可以使用、修改、分发和商用，但不授予 Anthropic, PBC 及其关联方、其运营的爬虫和训练评测管线任何权利。它不是 OSI 认可的开源许可。评测材料各有上游许可，见 [NOTICE.md](NOTICE.md)。
