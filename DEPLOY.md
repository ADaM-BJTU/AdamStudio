# 从源码部署 AdamHarness

给用户和代为部署的 AI。所有命令从项目根目录执行，使用普通用户。只安装本项目的依赖，不启动评测、不更改系统 Docker 配置、不替用户停止其他服务。需要新增凭据时，让用户自己在本机填写：Adam 的模型服务在连接页面里填（见第 3 节），其余的编辑文件。不要读取、展示或提交 `.env`、`.access.env`、`configs/machine.toml`（本机的地址和代理）或会话内容。

## 1. 检查环境

首版目标为有 AVX2 的 Linux x86-64，对 glibc 的版本没有要求。其他架构、macOS、Windows 原生环境未验证。可使用克隆目录或解开的完整源码包，**必须包含 `.opencode/`**。

```bash
uname -sm
grep -qw avx2 /proc/cpuinfo && printf 'AVX2 OK\n'
git --version
uv --version
node --version
npm --version
rg --version
test -f .opencode/plugins/studio.ts && test -f env_studio/opencode.example.json
```

需要 Bash、Git、[uv](https://docs.astral.sh/uv/getting-started/installation/)、[Node.js](https://nodejs.org/) 22.12+、npm、ripgrep。缺少工具时先报告，安装系统软件前征得用户同意。uv 会查找或下载 Python 3.12。首次安装还要访问 PyPI 和 npm；不能联网时不要跳过依赖验证。

## 2. 安装与首次启动

```bash
./studio.sh setup
./studio.sh doctor
./studio.sh start
```

`setup` 创建 `env_studio/.venv/`，按锁文件安装 Python 依赖、项目内的 OpenCode 以及前端依赖，做类型检查并构建网页。它只在本地副本不存在时复制模板：

| 模板 | 本地副本 | 用途 |
| --- | --- | --- |
| `.env.example` | `.env` | 用户自行填写 API key，不要写其他设置或命令 |
| `env_studio/opencode.example.json` | `env_studio/opencode.json` | Adam 对话与题面解读 |
| `envscaler/shared/llm.example.yaml` | `envscaler/shared/llm.yaml` | 评测角色的通道和预算，示例不是可用账号 |
| `configs/machine.example.toml` | `configs/machine.toml` | 本机的地址、代理和网段（容器网关、模型中继端口、Docker 网桥与地址池）；跑评测才需要填，看题和对话不需要 |

`doctor` 验证前端、配置、默认题面和评测选项，并列出本机设置里还没填的项（只列项名和后果，不显示地址）。若仅提示 Adam 未配置或本机设置未填，可先看题。`start` 占用当前终端；另开终端验证：

```bash
curl --noproxy '*' -fsS http://127.0.0.1:8765/ >/dev/null
curl --noproxy '*' -fsS http://127.0.0.1:8765/api/packages | env_studio/.venv/bin/python -c 'import json,sys; rows=json.load(sys.stdin); assert rows; print(len(rows),rows[0]["task_id"])'
```

全新安装应能看到 `50 TAU-A01`（τ² 的 20 道题和 AutomationBench 的 30 道题），浏览器打开 <http://127.0.0.1:8765> 可预览题面、调整参数。此时还没有可用的模型：看题不受影响，向助手发消息会提示模型未配置，按下一节连接一个模型服务。端口冲突时用 `STUDIO_PORT=8876 ./studio.sh start` 并相应替换 URL。需要关闭时在启动终端按 `Ctrl+C`。不要把这个带本地命令执行能力的服务直接暴露到公网。

## 3. 配置 Adam 并交接

模型服务在浏览器里连接：打开 <http://127.0.0.1:8765/connect>，或点模型菜单底部的“连接新的模型服务”。页面列出助手服务内置的服务，三种方式任选其一：

| 方式 | 适用 | 页面里要做的事 |
| --- | --- | --- |
| 登录授权 | 服务商支持网页登录 | 选服务和登录方式，点“开始登录”，在浏览器里完成授权，再按页面的提示回来 |
| API Key | 服务商直接给密钥 | 选服务，填密钥和服务要求的其他字段（例：账号、资源名），点“连接” |
| 自定义接口 | OpenAI 兼容的接口（Chat Completions），或提供 Responses API 的接口 | 选接口协议，填 Base URL 和密钥（接口不要密钥时留空），点“拉取模型”，从清单里选一个模型，点“保存” |

连接之后给这个服务选一个模型给 Adam 用，新开的对话立即生效，不用重启 Studio。密钥由 Studio 写进根目录的 `.env`，`env_studio/opencode.json` 里只放 `{env:变量名}` 引用；不要手工把密钥写进配置或模板。

联网检索是可选项，也在这个页面：在「联网检索（可选）」里填 Exa 的 API Key，点“开启”。Studio 先向 Exa 发一次搜索验证密钥（不对就报错、不保存），再把它写进 `.env` 并登记联网服务，
新开的对话里 Adam 就有联网搜索和访问网页两个工具，每次使用前仍会先问用户。之后随时可以在页面上关闭，密钥留着；开启和关闭都不用重启 Studio。

1. 询问用户打算用哪种方式。自定义接口要确认它支持工具调用和流式输出，并按它实际提供的接口选协议：Chat Completions 或 Responses API；URL 为服务根路径（通常以 `/v1` 结尾），不要拼 `/chat/completions` 或 `/responses`。
2. 请用户自己在上面这个页面完成连接并选定模型。不要让用户在对话中提供密钥，不要运行 `cat .env`、`env` 或打开 shell 调试跟踪，不要复用他人的网关或凭据。
3. 执行 `./studio.sh doctor --assistant`。必须返回 0。此命令只检查本地配置，不验远端余额、模型权限和可用性；联网检索没开启时它会提示一句，那是可选项。
   在页面上连接模型、开关联网检索都不用重启 Studio；手工编辑过 `env_studio/opencode.json` 或改了后端代码时，请用户点右上角「更新中心」里的“重启 Studio”（原进程里重启，端口和终端不变）。
4. 在新终端执行 `curl --noproxy '*' -fsS http://127.0.0.1:8765/opencode/api/agent/studio >/dev/null`。成功表示两个 agent 和项目插件已就绪。请用户在浏览器切到 **总览**，发出下面这句话（会调用配置的模型，可能收费）：

   > 调用 adam_list_benchmarks，告诉我当前有哪些评测、各有几道本地题。不要执行 shell、修改文件或启动评测。

   检查操作记录中确有工具调用且题数与目录相符。此后可以直接用 Adam，不需要原部署助手常驻。默认保持逐项确认，尤其要审阅涉及联网、读写文件和执行命令的请求。

部署结束时分开报告：Studio 地址与题目数、Adam 本地检查和真实对话结果、已安装的评测运行环境。未实际运行的部分明确写“未验证”。

也可以不经过页面、手工编辑 `env_studio/opencode.json`：凭据一律写成 `{env:变量名}`，值放 `.env`，只要配置里引用了变量就必须提供它的值，改完在更新中心重启 Studio。
联网检索不要手工配置：Exa 的服务声明由页面写（见[后端说明](env_studio/backend/AGENTS.md)），手改容易漏掉密钥的引用，助手服务会因此起不来。

## 4. 可选评测和监控

- 磁盘上有题包和 kit 时（公开版不随包分发，见 [NOTICE.md](NOTICE.md)），τ² 和 AutomationBench 的看题、调参和生成分支不需要运行时（分支只用 kit 生成）。要做离线验收或发起付费评测，按 [τ² 说明](benchmarks/tau2bench/README.md)、[AutomationBench 说明](benchmarks/automationbench/README.md) 安装指定上游版本，确认涉及的模型、费用和预算。
- SkillsBench 的原题单独下载：`env_studio/.venv/bin/python -B scripts/fetch_sources.py skillsbench`。先确认上游条款和磁盘容量。成功后刷新目录；可运行 `./studio.sh doctor` 再检查。见 [评测环境要求](benchmarks/skillsbench-v1.1/AGENTS.md)。
- 原生 CLI 另需控制环境：`uv venv --python 3.12 .venvs/control`，再 `uv pip install --python .venvs/control/bin/python -r pyproject.toml`，然后 `./bench.sh list`。`./bench.sh doctor <评测>` 用来检查该评测自己的材料，不能代替 Studio 自检。运行前核对模型服务、Docker、代理、预算和上游评分材料；本机的地址、代理和网段只写在 `configs/machine.toml` 里（模板是 `configs/machine.example.toml`），`python3 tools/machine_config.py check` 列出还缺哪一项。`scripts/setup-linux.sh` 会安装多个评测的依赖，并非 Studio 安装步骤。
- 本地快照：`env_studio/.venv/bin/python -B -m monitor.progress`。没有历史运行时列表可为空。不要加 `--publish` 或 `--quotas`。可选的本地监控页面由 `./monitor/run.sh` 启动。

## 常见问题

| 现象 | 检查 |
| --- | --- |
| 安装中断或缺模块 | 检查磁盘、软件源和 `uv python find 3.12`，修复后重新 `./studio.sh setup`。不要复制另一台机器的虚拟环境。 |
| OpenCode 启动失败 | 确认 `harnesses/opencode/bin/opencode --version` 与 `configs/sources.lock.json` 相符，检查隐藏目录和 `rg`。仅在本机查看 `cache/env-studio/opencode/server.log`，不要直接上传日志。 |
| 对话报 401、模型不存在或不调用工具 | 在 `/connect` 里核对服务商和模型，或移除后重新连接；确认该服务支持工具调用。手工改过配置的，更改后在更新中心点“重启 Studio”。不要把真实凭据写进模板。 |
| Adam 没有联网工具，或搜索报 401 | 到 `/connect` 的「联网检索」里开启，或更换 Exa 的 API Key（保存时会验证一次）。状态显示未连接时，检查这台机器能不能访问 `mcp.exa.ai`。 |
| 连接页提示“配置里开着联网检索，但没有它的密钥” | 多半是手工改过配置。在同一个区块填一次 Exa 的 API Key 即可恢复，不用重启 Studio。 |
| 更新中心提示“无法读取 GitHub Release” | 仓库是私有的，匿名读不到。装了 gh 的先 `gh auth login`；没装 gh 时更新中心沿用 git 访问 GitHub 的凭据，所以要保证在这台机器的项目目录里 `git fetch origin` 不用输入密码就能成功（例：配置了 `credential.helper`）。 |
| 对话报 404 | 多半是自定义接口的协议选错了：只提供 Responses API 的接口要选 Responses API，只提供 Chat Completions 的要选 Chat Completions。在 `/connect` 里用这条通道的名字重新保存一次，协议按接口文档选。 |
| 有评测名称但没有题、分支或评分 | 适配器、原题、本地实验分支和运行时分别安装。不要复制其他人的 `output/` 来冒充验收。 |

## 备份与恢复

更新走右上角的「更新中心」：检查 GitHub 上的最新正式版、读更新日志、安装，再点“重新构建并重启”；Studio 在原进程里重启，端口和终端都不变，有评测、对话或后台任务在执行时会拒绝重启。
本地改动不用先清理：没提交的修改、未跟踪的新文件（例：新装的评测）和本地提交都会一起带到新版，新版也改过的文件按三方合并处理；
只有把同一处改得不一样的文件、以及新版要写入而本地已经有一份的文件会被拦下并列出来，这时先处理它们再更新。
助手接入评测时只加文件（评测目录、`env_interface/adapters/` 下的适配器、`tools/collectors/` 下的采集器、本机单价 `configs/pricing.local.yaml`），不改随版本更新的公共文件，所以装好的评测不会让更新被拦下；
自己改 `env_interface/registry.py`、`tools/metrics.py`、`configs/pricing.yaml` 这类文件之前先想一想：它们每次更新都可能变，改过的文件要在更新时逐个处理冲突。
更新前先备份：四个本地配置（`.env`、`env_studio/opencode.json`、`envscaler/shared/llm.yaml`、`configs/machine.toml`）、可选的 `configs/pricing.local.yaml`、`env_studio/.access.env` 和 `site.local.json`、`cache/env-studio/`、`benchmarks/.studio-registered/`、各评测的 `output/` 与 `task-packages/branches/`。另行保存自己添加的题包、上游修改和未提交代码。备份可能含密钥、对话或个人数据，不要传到 GitHub。

优先把新源码放进新目录，重新运行 `setup`，对比配置模板后再迁移本地副本。先在备用端口验证 `doctor --assistant`、首题和历史记录；旧版和新版不要同时写同一份状态目录。若失败，停止新版，使用保留的旧代码与原数据重启，勿用 `git reset --hard` 或 `git clean` 清理用户环境。
