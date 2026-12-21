# AdamHarness 项目约定

- 首次部署按 [DEPLOY.md](DEPLOY.md) 操作。只修改本地配置副本，不把个人配置写进模板。

- 各自的 `benchmarks/<评测>/` 存放启动脚本、题库和专用运行环境。入口接收原生参数，GDPval 使用项目的 Harbor 入口。统一入口的 OpenCode 适配代码位于 `src/baseline/`。
- 分层：`env_interface/` 是统一环境接口（协议、共用核心与各评测适配器），`harnesses/` 是执行框架的声明与上游代码，`env_studio/` 是只读声明呈现的环境编辑器与评测中心。
- 项目根的 `.opencode/` 是 OpenCode 的项目级配置：`agents/` 是 adam 助手（studio）和题面解读（preview）两个 agent 的提示词与权限，`plugins/` 是 Studio 提供给助手的工具（adam_*）。改提示词、权限或工具去那里，不改 `env_studio/`；它们由 Studio 托管的 OpenCode 服务加载。
- 接入新评测只写 `env_interface/adapters/<评测>/`（放进去自动登记）、`tools/collectors/` 下的采集器文件和本机单价 `configs/pricing.local.yaml`；不改 `env_interface/registry.py`、`tools/metrics.py`、`configs/pricing.yaml` 这些随版本更新的公共文件，本地改过它们更新时会被拦下。接入新执行框架只写 `harnesses/<名字>/` 并在 `harnesses/__init__.py` 登记。两者都不修改 `env_studio/`；接入评测的步骤见 `.opencode/skills/connect-benchmark`，接入执行框架的指南（connect-harness）这个版本没有随包提供。
- 各层的源码和配置里不写死其他层的名字：评测名、执行框架名和模型名只出现在各自的声明里，调用方读声明，不写兜底分支。
- 测试放在各层自己的 `tests/` 下，本地保留，不进 Git。
- 注释写给不了解本项目的读者，用具体的 case 讲解：模块说明画出数据在磁盘上的样子，函数用"例：…"给真实的输入输出，行内注释讲为什么。注释一句话一行，不按宽度折行；超过约 110 字符的句子在逗号处断开，续行缩进两格；并列的内容分点列出。注释里不出现机器名、内网地址和凭据取值。
- 对需要转换题目的评测，`datasets/raw/` 存原始数据与评分材料，`datasets/tasks/` 存可交给 Agent 的任务包。Verifier 单独读取评分材料。
- 使用 `./bench.sh` 执行评测。OpenCode、Python 环境、Docker CLI 和镜像从项目目录读取。轨迹、运行日志、交付物和评分默认写入相应的 `benchmarks/<评测>/output/`。
- 模型名称、地址和参数由 `envscaler/shared/llm.yaml` 管理。项目根目录的私有 `.env` 只存 API key。计划、轨迹和 README 省略密钥。
  Studio 的 adam 助手是例外：它用的模型通道写在 `env_studio/opencode.json`，凭据同样只在 `.env` 里，配置里用 `{env:变量名}` 引用。
  评测的配置只写模型的角色（例：`{"role": "workbuddy_solver"}`），通道按 `tools/model_channels.py` 的 `channel_for()` 从 `llm.yaml` 里取；评测自己直接调模型时也走它。
- 本机的地址、代理和网段只有一份：`configs/machine.toml`（不进 Git，从 `configs/machine.example.toml` 复制后填写），由 `tools/machine_config.py` 读取。
  代码和评测配置里只写 `${network.container_gateway}` 这样的占位符（读配置时展开），或读 `MACHINE_*` 环境变量（先 `source scripts/machine-env.sh`）。
  查本机还缺哪一项：`python3 tools/machine_config.py check`；给设置添一项只改 `tools/machine_config.py` 的 `SETTINGS`，模板由它生成。
- 版本与发布：`dev` 是主线。发布时在要发布的提交上打注解标签 `v<主>.<次>.<修订>`（消息写 `Adam Studio vX.Y.Z`）并推送标签，`.github/workflows/release.yml` 据此建 Release。
  进 Git 的只有源码、模板和随包材料：私有配置、测试、本地产物和本地专用题包都在 `.gitignore` 里，提交前用 `git status --short` 再核对一遍。
- 按题单、环境状态和原生评分报告结果。
