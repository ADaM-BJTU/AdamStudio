# 执行框架（`harnesses/`）

每个子目录是一个执行框架。一个框架向项目声明的内容只有 `profile.py` 导出的 `PROFILE`；评测在自己的 `run_profiles()` 里引用它，评测中心只读评测的声明。Studio 自己的模型通道另从 `harnesses.opencode` 取 OpenCode 二进制的位置。

## 目录结构

```text
harnesses/
├── AGENTS.md          # 本说明
├── __init__.py        # ORDERED 登记表（registered() 按磁盘现状读它）；profile(name) 取声明，upstream(name) 取上游代码位置
├── contract.py        # Harness(harness, label, root)
├── rrsi/              # RRSI · Terminus-2
│   ├── profile.py     # 声明、已审核快照的登记与解析（fingerprint / register / resolve / versions）
│   ├── launch.py      # 在 Terminal-Bench 上启动所需的宿主机智能体配置
│   └── registry/      # 登记过的快照，不进 Git
├── deepseek/          # DeepSeek Harness
│   └── profile.py
├── codex/             # Codex ACP
│   └── profile.py
└── opencode/          # OpenCode
    ├── profile.py     # 声明，以及 binary()：可直接运行的打包版本
    ├── upstream/      # 上游源码，不进 Git
    └── bin/           # 打包后的 opencode / rg，不进 Git
```

`deepseek/upstream/`、`codex/upstream/` 同样是不进 Git 的上游代码。这一层只依赖 `tools/`，不依赖 `env_interface`、`env_studio` 或任何评测。

## 声明

```python
PROFILE = Harness(harness="<写入运行记录的标识>", label="<展示名>",
                  root=Path(__file__).resolve().parent / "upstream")
```

- `harness` 是标识，出现在运行记录与计划里；`label` 是展示名，界面不自己翻译标识。
- `root` 是上游代码的位置，没有外部代码的框架省略。Python 代码用 `harnesses.upstream("<名字>")` 取这个位置；启动脚本和容器挂载配置里写相对路径 `../../harnesses/<名字>/upstream`，不要写绝对路径。
- 未登记的名字在 `profile()`、`upstream()` 里直接报错。
- 登记表跟着磁盘走：`registered()` 每次先看本文件改没改，改了就重新读 `ORDERED`，所以服务运行中新登记的框架马上取得到；已经导入过的框架，它的 `profile.py` 改了要重启才生效。

## 放置约定

- 框架自己的配置与版本登记放在 `harnesses/<名字>/`。
- 在某个评测上启动这个框架的代码属于评测的运行时，目前 Terminal-Bench 在 `env_interface/adapters/terminal_bench/runner.py`，WorkBuddy 在 `benchmarks/workbuddy/configs/harnesses/`。
- 模型清单、预算策略和凭据属于评测，写在评测适配器的运行声明里，不写在框架声明里。

## 接入与验收

分步指南（connect-harness）没有随这个版本提供。不变的约束：新框架不需要修改 `env_studio/`；验收时 `git status env_studio` 应无输出。
