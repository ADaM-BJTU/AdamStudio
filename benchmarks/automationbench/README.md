# AutomationBench 1.5.0.1（公开 30 题）

AutomationBench 测的是 Agent 在企业业务工作流里**使用模拟 SaaS 工具完成真实操作**的能力。
每题给 Agent 一段业务诉求和一套模拟 API（`api_search`、`api_fetch`、`base64_encode`、`get_current_time`），
Agent 通过 HTTP 请求读写 CRM、工单、表格、邮件、日历等 47 种模拟服务；没有真实网络，也没有真实 SaaS 账户。

- **一道题长什么样**：题面是一段 system + user 的触发消息（例：处理 Gorgias 中标记为 return-request 的工单）；
  环境由一份初始世界状态（各服务的记录、邮件、工作簿）和一份官方断言列表组成；Agent 做完后世界终态被断言逐条检查。
- **怎么判分**：官方 assertion rubric。每道题的断言逐条对世界终态求值，初始状态就已通过的“白送”断言被排除，破坏原有守卫的计入失败；
  `partial_credit` 是已计分断言的满足比例（0–1），`task_completed_correctly` 要求全部断言通过才是 1 分通过（reward=1）。
- **规模与来源**：公开标准集 30 题，六个业务域各 5 题（sales、marketing、operations、support、finance、hr），
  来自 Zapier `AutomationBench` 1.5.0.1（提交 `e1d85becb7390225abee492e154712c9a2566098`，MIT）。
  这 30 题是公开题，不是官方私有榜的采样，分数不能与官方榜直接比较。上游私有题集不在本仓库内。
- **编辑维度（来自 EditKit 1.0）**：每题三个可调维度、四个预设：
  - `state.primary`（initial_state）：在初始化世界前对官方初始状态应用一次 JSON Patch（案例的 S 预设）；
  - `state.alternate`（initial_state）：对另一处初始状态做一次 JSON Patch（T 预设）；
  - `api.response`（interaction）：在本地 `api_fetch` 回执上拦截一次，形态有 enrich / order / partial / temporary_unavailable / unknown_receipt（I 预设）。
  `control` 是官方原题；每次只启用一项编辑，多项叠加会被维度的 `conflicts` 拒绝。题面、工具集与断言不随编辑变化。
- **预算**：每题最多 50 个模型回复轮（model turns），来自案例 JSON 的 `budget.limit`；每题架一次独立的初始世界。

## 目录与运行环境

```text
benchmarks/automationbench/
├── config.json                 钉住的上游版本、题集范围与预算说明
├── kit/                        EditKit 1.0 的 envkit.py、catalog.json、case.schema.json 与 30 个案例 JSON（评测端专用）
├── upstream/                   Zapier automationbench 1.5.0.1 源码与 uv.lock（不进 Git）
├── .venv-ab/                   评测自己的 Python 3.13 虚拟环境（不进 Git）
├── task-packages/tasks/<题号>/  manifest.json（统一协议 v1）与 instruction.md
├── scripts/build_task_packages.py  从 kit 案例生成 30 个题包的脚本
└── output/                     分支与运行产物（不进 Git）
```

运行环境可用 `uv` 从 `upstream/` 安装（首次需要 Python 包源，之后可离线）：

```bash
cd benchmarks/automationbench/upstream
# uv sync --frozen 按 uv.lock 里记的 wheel URL 下载，--default-index 不会改写已锁定的 URL；
# 走清华 PyPI 镜像时先把 uv.lock 里 https://files.pythonhosted.org/ 换成 https://pypi.tuna.tsinghua.edu.cn/（内容与哈希不变，原文件留作 uv.lock.orig）。
UV_PROJECT_ENVIRONMENT="$(cd .. && pwd)/.venv-ab" uv sync --frozen --python 3.13
cd ../..
# 回到项目根目录。离线探针（不调用模型）：
env_studio/.venv/bin/python -B -m env_interface acceptance automationbench '<分支 ID>'
```

模型与凭据不写在评测配置里：适配器的 `run_profiles()` 用统一接口的 `native_profile`，模型取项目配置
`envscaler/shared/llm.yaml` 的 `workbuddy_solver`，凭据只记环境变量名；要临时换通道就设 `TEST_SOLVER`（选通道的规则见 `tools/model_channels.py`）。
本机的地址、代理和网段另见 `configs/machine.toml`（模板 `configs/machine.example.toml`）；本评测只调模型接口，用到的是模型通道里的地址。

## 统一接口中的用法

适配器在 `env_interface/adapters/automationbench/`，登记在 `env_interface/registry.py` 的 `BUILTIN`（标识 `automationbench`，展示名 `AutomationBench`）。

```bash
# 在项目根目录执行
env_studio/.venv/bin/python -B -m env_interface list --benchmark automationbench
env_studio/.venv/bin/python -B -m env_interface describe automationbench AB-20
env_studio/.venv/bin/python -B -m env_interface preview automationbench AB-20 --preset I

env_studio/.venv/bin/python -B -m env_interface create automationbench AB-20 --preset control --as control
env_studio/.venv/bin/python -B -m env_interface create automationbench AB-20 --preset I --as I
env_studio/.venv/bin/python -B -m env_interface acceptance automationbench AB-20-I
env_studio/.venv/bin/python -B -m env_interface run automationbench AB-20-I --config '{"dry_run": true}'
env_studio/.venv/bin/python -B -m env_interface status automationbench '<run_id>'
```

一次正式运行写到 `benchmarks/automationbench/output/runs/<run_id>/`：

```text
run.json                       运行记录：分支、参数、配置、results 与 summary
plan.json                      提交时冻结的 envkit.prepare 封套
launch.log                     worker 输出
native/AB-20__trial0/
    result.json                官方评分：rewards.reward（0/1）、partial_credit
    agent/trajectory.json      轨迹：题面、模型思考与回复、工具调用与结果
```

## 基线分支与题集

`scripts/create_baseline_branches.py` 给 30 道题各建一条默认参数（`control`）的 `<题号>-base` 分支并跑离线探针验收。
适配器的 `suites()` 把这些基线分支发布为只读题集，按题号顺序分成两份：
`AutomationBench-baseline-AB-01-AB-20`（20 题）与 `AutomationBench-baseline-AB-21-AB-30`（10 题），分组均为 `control`。

## 可见性边界与来源

- `kit/cases/automationbench/*.json` 与 `prepared.json` 是评测端材料，含隐藏业务数据、断言、参考行为、用户私有信息与探针请求；
  求解 Agent 只能拿到题面、工具定义和对话里的回执。模拟 API 里的网址只交给本地模拟器，不发起真实网络请求。
- `api.response` 的 `probe_requests` 只用于另起一个评测副本做联调或验收，不能先在待测会话上运行。
- 上游 AutomationBench 采用 Zapier 的 MIT 许可（见 `upstream/LICENSE`）；EditKit 1.0 说明项目自有数据和适配器的对外再分发需另行确认。
