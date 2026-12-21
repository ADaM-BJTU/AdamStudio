# AdamHarness 统一环境接口器（`env_interface`）

统一的跨评测可编程任务环境协议、组合编辑器与通用运行时，不包含任何单题实现。这一层不认识具体的评测和执行框架：评测的适配器放在 `adapters/` 下自动登记（随包发布的评测在 `registry.BUILTIN` 里定顺序），执行框架在 `harnesses/` 声明，这里只读这些。

## 目录结构

```text
env_interface/
├── AGENTS.md                 # 本说明
├── __init__.py               # 导出 api、TaskSpec / Recipe / BranchRecord 与基类
├── __main__.py               # CLI：benchmarks / list / describe / preview / compose / create / branches / update / delete / acceptance / run / status / propose / check / serve
├── protocol.py               # BenchmarkAdapter 抽象协议与 InterfaceError
├── registry.py               # 多评测调度器 EnvInterface：登记表是 BUILTIN 加 adapters/ 下自动登记的适配器，顺序即展示顺序；按磁盘现状热加载（_sync）
├── propose.py                # 评测后编排：扫 jobs_dir 全通过题 → 调 opencode run → 编辑器校验/物化
├── spec/                     # 统一协议 v1（Pydantic v2 BaseModel + JSON Schema）
│   ├── schema.py             # Option / Dimension / Preset / TaskSpec / VariantSpec / BranchRecord
│   ├── layers.py             # 四层定义：initial_state / interaction / feedback / agent
│   ├── runs.py               # 运行声明 RunProfile / ModelProfile / BudgetPolicy / Versions、native_profile 与生效预算的解析
│   └── manifest.schema.json  # 由 TaskSpec.model_json_schema() 导出的 JSON Schema
├── editor/
│   └── compose.py            # 确定性参数编辑器（零 AI 依赖）：单组校验、load_variants 读取方案、validate_plan 列表校验
├── core/                     # 跨评测共用，不含评测名与框架名
│   ├── task_package.py       # TaskPackage 题目基类
│   ├── branch_service.py     # BranchService：原子生成分支、干净重建、删除与验收，写 branch.json
│   ├── layout.py             # 评测 output/ 的目录布局，唯一出处
│   ├── runs.py               # 运行记录：编号、状态，以及按声明的位置查找历史记录
│   ├── traces.py             # 按评测声明的 trace_layout 索引原生试次轨迹；另有把整条原生轨迹读成句子序列的读取器（读全轨）
│   └── solver.py             # 原生执行框架沿用的项目默认求解模型配置
├── layers/                   # 面向对象四层通用装配（继承 EnvLayer，各评测可按需覆写）
│   ├── base.py               # LayerContext（Pydantic）与抽象基类 EnvLayer
│   ├── initial_state.py      # 复制原题、改题面、按终点裁剪测试、移除技能
│   ├── interaction.py        # observe / sync / mislead 插件装配、revise / late
│   ├── feedback.py           # disturb* 档位、fx-policy 与哨兵装配
│   └── agent.py              # OpenCode 配置（opencode.json）与 agent 时限
├── runtime/                  # 进容器或在宿主机执行的通用部件
│   ├── opencode-plugin/      # OpenCode 插件调度器（index.ts / type.ts / package.json）
│   ├── sentinel/watch.sh     # 容器内 root 常驻哨兵
│   └── distorber.py          # 宿主机外置执行器
├── adapters/                 # 各评测专属适配器；本层不导入任何子包
│   ├── skillsbench/          # adapter / service / worker / results
│   ├── tau2bench/            # adapter / service / worker / results / metrics / environment / probe；controllers/ 是用户模拟器的几种控制策略
│   ├── terminal_bench/       # adapter / service / runner / profiles / budgets / results / worker 等
│   ├── workbuddy/            # adapter / service / layers / spec / results / worker / converter
│   ├── swebench_pro/         # adapter / service / worker / results
│   ├── automationbench/      # adapter / service / worker / environment / hooks / probe
│   ├── text_tasks.py         # 标准文本题：数据即任务，不导入题目代码
│   └── text_worker.py        # 在模型上下文之外运行并判分
└── tests/contract/           # 契约测试：本地保留，不进 Git
```

各评测的任务包源码、配方与分支产物位于各自的 `benchmarks/<评测>/task-packages/` 目录；原子文件写入与 ID 工具位于 [tools/records.py](../tools/records.py)。
跟机器有关的地址只有一份，在项目根的 `configs/machine.toml`（不进 Git），由 [tools/machine_config.py](../tools/machine_config.py) 读取：
- 评测配置（例：Terminal-Bench 的 `config.acp.json`）里写 `${network.container_gateway}` 这样的占位符，用 `machine_config.load_json()` 读；
- 代码里取值用 `machine_config.get('network.container_gateway')`，容器里访问宿主机上回环地址的服务时用 `tools/llm_config.py` 的 `docker_gateway()`；
- 调试用的 Shell 脚本先 `source scripts/machine-env.sh`，再读 `MACHINE_*` 变量。
每一项的含义见 `configs/machine.example.toml`，`python3 tools/machine_config.py check` 列出本机缺什么。

## 依赖方向

```text
env_studio ──▶ env_interface ──▶ harnesses、tools、benchmarks/<评测>/ 的运行时
```

- `env_interface` 只从 `harnesses/` 取执行框架的身份、版本与上游代码位置；模型清单和预算策略属于评测，写在评测自己的适配器里。
  模型通道不写在适配器里：评测的配置只写角色（例：`{"role": "workbuddy_solver"}`），通道、接口地址和凭据的环境变量名取自 `envscaler/shared/llm.yaml`，
  用 [tools/model_channels.py](../tools/model_channels.py) 的 `channel_for(role)` 取；`TEST_SOLVER` 这类换通道的环境变量也在那里登记。
- `env_studio` 只调用 `registry.api` 和适配器的声明（`label`、`capabilities`、`trace_layout`、`run_profiles()`），不导入任何适配器的内部模块。
- 启动一个执行框架的代码属于评测的运行时（如 `adapters/terminal_bench/runner.py`），`harnesses/<名字>/launch.py` 只放该框架自己的配置。

## 四层模型（v1）

- `initial_state`：输入数据、题面、技能移除与验收终点裁剪
- `interaction`：运行中的信息反馈（`observe`/`sync`/`mislead`）与中途换输入（`revise`/`revise-late`）
- `feedback`：产出交付物后的容器外障碍机关（`disturb*`）
- `agent`：Agent 运行参数（`opencode.json`、权限、模型）；`agent_timeout_sec` 由 initial_state 层在写题面时写进 `task.md` 的 `agent.timeout_sec`

## 运行声明

适配器用 `run_profiles()` 声明这个评测能怎样运行，未声明的组合一律拒绝，没有兜底：

- 沿用评测自己的作业模板时统一用 `native_profile(credentials, model=…)`：模型取自项目配置，每道题只跑一次。
- 用执行框架时 `harness`、`label` 取自 `harnesses.profile("<名字>")`，`models` 里的每个 `ModelProfile` 带凭据的环境变量名和 `BudgetPolicy`（默认值必须注明来源）。
- 生效预算按「自定义 > 题目包 run_defaults > 原题 native_run > 策略默认」解析；非自定义值超过上限时截断并标注来源，自定义值越界直接报错。
- 运行记录换过位置的评测（Terminal-Bench、WorkBuddy）用 `RUNS` 声明现行与历史位置，查找经过 `core.runs.locate`；只有一处位置的评测直接读 `output/runs/<run_id>/`。
- 试次结束时写出效率指标：评测的 worker 在收尾时调用 `tools.metrics.record_trial()`（协议 `trial-metrics-v1`，写在 `<试次目录>/metrics.json`），写不出来只记一行日志、不影响评分。
  运行器不给每个试次建目录时，由 worker 建目录并放一份指回原生文件的 `trial.json`（例：τ-bench 2 的全部试次在同一个 results.json 里）。

## CLI 示例

```bash
python3 -B -m env_interface benchmarks
python3 -B -m env_interface list --benchmark skillsbench-v1.1
python3 -B -m env_interface describe skillsbench-v1.1 econ-detrending-correlation
python3 -B -m env_interface preview skillsbench-v1.1 econ-detrending-correlation --preset hard-final

# 单组校验或按方案列表批量校验（支持 --plan 文件或 stdin '-'）
python3 -B -m env_interface compose skillsbench-v1.1 econ-detrending-correlation --preset hard-final
python3 -B -m env_interface compose skillsbench-v1.1 --plan - < plan.json

# 评测全通过后自动唤醒 opencode run 生成下一轮方案列表（加 --apply 直接建分支）
python3 -B -m env_interface propose skillsbench-v1.1 <jobs_dir> --goal "加难但不改评分口径" --out next-plan.yaml

# 分支生命周期（创建、查看、干净重建修改、删除、验收、运行）
python3 -B -m env_interface create skillsbench-v1.1 econ-detrending-correlation --preset hard-final --as demo
python3 -B -m env_interface branches skillsbench-v1.1 --task econ-detrending-correlation
python3 -B -m env_interface update skillsbench-v1.1 econ-detrending-correlation-demo --set environment_note=off
python3 -B -m env_interface delete skillsbench-v1.1 econ-detrending-correlation-demo
python3 -B -m env_interface acceptance skillsbench-v1.1 '<branch_id>'
python3 -B -m env_interface run skillsbench-v1.1 '<branch_id>' --config '{"dry_run":true}'
python3 -B -m env_interface status skillsbench-v1.1 '<run_id>'
```

出错的调用返回码为 2，错误以 JSON 写到 stderr。

## OpenCode 隔离约定

- 各分支的 OpenCode 配置、插件与障碍配置都隔离在各自的 `branches/<branch-id>/environment/` 下：`opencode.json` 在根，observe / sync 的插件和障碍配置在 `env-feedback/`，`env-plugin/` 只给 mislead 档位用；**不要修改 `harnesses/opencode/upstream/` 或 `~/.config/opencode/`**。
- 模型通道（`providers`）由 `run_skillbench` 通过 `OPENCODE_CONFIG_CONTENT` 统一注入，分支 `opencode.json` 仅放分支专属配置（如 `plugins`、`permissions`）。
- 修改已有分支请使用 `update`（从只读原题干净重建并原子替换），避免原地反复修改造成旧配置与 `Dockerfile` 残留。

## 接入与验收

- 接入新评测：写一个适配器子包放进 `adapters/`，在子包的 `__init__.py` 里导出适配器类，就算登记完了；步骤见 [.opencode/skills/connect-benchmark](../.opencode/skills/connect-benchmark/SKILL.md)。
  不改 `registry.py`：它随版本更新，带着本地改动更新时会和新版冲突；`BUILTIN` 只管随包发布的评测和它们的顺序。
  放进去之后不用重启服务：`EnvInterface` 在列出评测、找不到某个评测时按磁盘上的 `BUILTIN`、`adapters/` 下新出现的适配器和各适配器子包的源码同步（`registry` 的 `_sync`），
  新放进去的当场加载，源码改过的重新加载，加载不了的原因由 `registry.failures()` 报出来。
  热加载的只有适配器子包：它依赖的 `env_interface/core`、`tools/` 等模块在后端里只在启动时导入一次，改了这些要重启 Studio；
  给适配器新添的共用函数放进新的小模块（例：`tools/model_channels.py`），适配器才读得到，否则热加载会报 `ImportError`。
- 接入新执行框架：在 `harnesses/<名字>/profile.py` 声明并在 `harnesses.ORDERED` 登记，再由评测的 `run_profiles()` 引用；分步指南（connect-harness）没有随这个版本提供。
  登记表在服务运行中也按磁盘现状读（`harnesses.registered()`），新登记的框架不用重启就取得到。
- 两种接入都不需要修改 `env_studio/`。契约测试在本层自己的 `tests/` 下，不进 Git：

```bash
python3 -B -m unittest env_interface.tests.contract.test_protocol env_interface.tests.contract.test_runs
```
