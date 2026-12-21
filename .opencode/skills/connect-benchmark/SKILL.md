---
name: connect-benchmark
description: 把一个新评测接入 AdamHarness 的统一环境接口，让它出现在环境编辑器里，并在评测中心打开就能评。只写一个适配器并放进 adapters/，不修改任何随版本更新的公共文件；不需要修改 env_interface 协议、env_studio 或 harnesses。
---

# 接入新评测

一个评测由两部分组成：`benchmarks/<评测>/` 下的题库与专用运行环境，以及 `env_interface/adapters/<评测>/` 下的一个适配器。接入只动这两处；要记效率指标时再加一个采集器文件和本机单价。

## 改动范围：只写这几个地方

接入留下的全部改动都在下表的路径里，清单之外的文件一个都不改；做完用 `git status --short` 自查，出现表外的路径就是越界。

| 位置 | 放什么 |
| --- | --- |
| `benchmarks/<评测>/` | 题库、启动脚本、这个评测自己的文档和 `.gitignore`；不进 Git 的东西也放在这里面：上游源码 `upstream/`、数据 `datasets/`、运行环境 `runtime/` 或 `.venv-<名字>/`、产物 `output/`，根目录的 `.gitignore` 已经忽略它们 |
| `env_interface/adapters/<评测>/` | 适配器包，放进来自动登记 |
| `tools/collectors/<框架>.py` | 评测自带运行器的采集器（要记效率指标时），一个框架一个文件，放进来自动加载 |
| `configs/pricing.local.yaml` | 本机的模型单价，不进 Git，自动叠在 `configs/pricing.yaml` 之上 |
| `env_interface/tests/` | 适配器的契约测试，本地保留、不进 Git |

随版本更新的公共文件一个都不改，尤其是 `env_interface/registry.py`、`tools/metrics.py`、`configs/pricing.yaml`：
它们每次更新都可能变，本地改过就会和新版冲突，Studio 更新时会被拦下。放进表里这些位置的东西 Studio 自己会发现。

- 依赖装进评测自己的环境（`benchmarks/<评测>/` 下的虚拟环境或容器镜像），不改项目公共环境的依赖，也不改根目录的依赖声明。
- 临时文件放在 `benchmarks/<评测>/` 下面，用完即删，不在仓库里留下临时目录。
- 需要新的模型通道（`envscaler/shared/llm.yaml`）、新的凭据（`.env`）或统一入口的配置（`configs/`）时，只向用户说明要加什么，由用户来加；凭据只给变量名，不读也不写 `.env`。
  模型的单价是例外：写进 `configs/pricing.local.yaml`（不进 Git），有来源就可以自己加（见"效率指标与监控"）。
- 地址、代理和网段跟机器走，不写进评测的配置和源码：它们只有一份，在项目根的 `configs/machine.toml`（不进 Git，每一项的含义见 `configs/machine.example.toml`）。
  评测的 JSON 配置里写 `${network.container_gateway}` 这样的占位符，读取时用 `tools/machine_config.py` 的 `load_json()` 展开；
  代码里用 `machine_config.get('network.container_gateway')`；Shell 脚本先 `source scripts/machine-env.sh` 再读 `MACHINE_*` 变量。
  本机缺哪一项用 `python3 tools/machine_config.py check` 看，缺了向用户说明是哪一项、不填的后果是什么，由用户来填。
- 不改 `env_interface` 的协议与核心（`protocol.py`、`core/`）、别的评测的目录和 `env_studio/`；接入评测时不动 `harnesses/`。

## 0. 先定下谁来当 Agent

第一版一律按评测自己的默认方式运行，也就是运行声明里的"原生执行框架"（`native_profile`）：不需要和项目里已有的执行框架联动，
能列题、能跑、能回收成绩和轨迹，并且打开评测中心就能直接评（见「4. 能在评测中心跑」），才算接入完成。之后要不要联动，看评测默认用什么跑 Agent：

| 评测默认的 Agent | 做法 |
| --- | --- |
| 评测自带的一个轻量 Agent（一个模型加一段循环） | 不必解耦，继续用 `native_profile` |
| 就是项目里已登记的执行框架 | 联动：`run_profiles()` 里引用 `harnesses.profile("<名字>")`，在适配器里把评测的环境交给这个框架 |
| 一个专门的、有独立版本的 Agent 框架 | 这个版本先不接入：接入新执行框架的指南（connect-harness）没有随包提供，向用户说明，不要自行在 `harnesses/` 下声明 |

评测运行时要用到的其他模型（比如用户模拟器）不属于被测的 Agent，留在评测自己的运行时里，只在 `credentials` 里声明它要的环境变量名。

## 接入前先向用户要的材料

材料不齐不动手；缺哪一项就问哪一项：

- 版本：钉住一个 tag 或 commit；
- 范围：先接哪个子集、多少道题；
- 模型与凭据：被测 Agent 和其他模型各用哪个角色。通道（模型名、接口地址、凭据的环境变量名）在 `envscaler/shared/llm.yaml` 里，评测的配置只写角色，例：`{"role": "workbuddy_solver"}`；
- 预算：单题时限、重复次数、并发的上限，以及默认值的来源；
- 网络：这台机器能否直连代码托管和包仓库，还是走镜像。本机的地址、代理和网段不用问用户，读 `configs/machine.toml`（`python3 tools/machine_config.py check` 列出缺项）。

官方手册要读的几页：安装、运行命令与参数、数据的位置与格式、结果与轨迹的保存位置和格式、评分规则、许可证。

## 先说清楚这个评测是干什么的

读完手册，动手之前先用三五句话向用户介绍这个评测，让没接触过它的人也能马上明白它在测什么：

- 测什么：Agent 的哪一类能力，在什么环境里测；
- 一道题长什么样：Agent 拿到什么、要交出什么；
- 怎么判分：看结果还是看过程，满分和零分各是什么样；
- 规模与来源：一共多少题、题目从哪里来、这次先接哪个子集。

只写手册和题库里查得到的内容，拿不准的标明"待确认"，不凭印象补。同一段介绍写进评测自己的文档（`benchmarks/<评测>/README.md` 或 `AGENTS.md` 的标题下面），
之后打开这个目录的人最先读到的就是它。

## 随时查进度

`adam_connect_benchmark` 带上 `benchmark`（`benchmarks/` 下的目录名）会返回这个评测接到哪一步、还差什么：
目录、适配器，加载之后还有列题、运行声明、凭据、轨迹声明和效率指标（执行框架的采集器、模型的单价），最后是评测中心这一段（每道题的基线分支、一套现成的题集）。
按它列出的待办逐项完成，全部清空才算接入完成。

放进去之后不用重启：Studio 读评测清单时按磁盘上 `adapters/` 里的适配器加载，新评测自己出现在环境编辑器和评测中心里，环境编辑器的目录也会自动跟上。
适配器有语法错误、缺依赖时它加载不了，待办里会写明原因；改好再核对一次，改过的源码也会自动重新加载。
采集器文件（`tools/collectors/`）和本机单价（`configs/pricing.local.yaml`）同样是加了、改了就生效。
热加载的只有这些：适配器依赖的 `env_interface/core`、`tools/` 里已有的模块在后端只在启动时导入一次，接入评测不去改它们；
确实要给适配器添共用的函数时放进新的小模块，适配器才读得到。

## 进度卡

一开始就用 `todowrite` 把接下来的步骤列成计划，五六步以内，每步一个短标题（动词加对象，十个字以内，例：选下载线路、下载源码、写介绍、装依赖、写适配器、验收、接入评测中心），
用户在对话顶部看得到它，当作进度条。每做完一步更新一次。
卡住时（最常见的是网络：克隆、装依赖、拉镜像）把当前这一步留作进行中，标题后面用冒号加半句话说明卡在哪（例：`下载源码：网络不稳，等用户选线路`），
解决后不删这半句，改成一句过去的记录（例：`下载源码：网络不稳，改走清华镜像`）再往下走，不另起一份计划：用户靠这些记录回头查每一步的卡点。
克隆、下载之前先探测线路、请用户选，做法见 adam 助手的"联网"一节。

## 1. 写适配器

在 `env_interface/adapters/<评测>/` 新建包，实现 `env_interface.protocol.BenchmarkAdapter`，并在包的 `__init__.py` 里导出适配器类（`from .adapter import <类名>`）：登记按"子包名.类名"从子包的 `__init__` 里取类。

| 成员 | 作用 |
| --- | --- |
| `list_tasks()`、`describe(task_id)` | 题目清单与 manifest（TaskSpec v1） |
| `compose`、`preview`、`materialize`、`list_branches`、`update`、`delete` | 题目变体的组合校验、预览与分支生命周期 |
| `acceptance(branch_id)` | 分支验收 |
| `run(branch_id, config, *, slot)`、`status(run_id)` | 提交与查询一次运行 |
| `run_profiles()` | 声明这个评测能用哪些执行框架、模型、预算与凭据；未声明的评测不可运行 |
| `suites()` | 评测发布的只读题集：至少含 `id` 和 `pairs`（每项是一道题的一个分支 `task`、`branch` 及分组 `group`）。想让评测中心一打开就有题可评，就在这里发布一套基线题集（见「4. 能在评测中心跑」） |

类上的声明项：

- `benchmark_id`：标识，写成字符串字面量（Studio 只读源码、不执行适配器，靠这一行发现它）；`label`：展示名；`capabilities`：支持的能力，含 `run`、`status`、`branches`、`acceptance` 才会出现在评测中心。
- `trace_layout`：原生试次在评测 `output/` 下的位置与轨迹文件名，旧布局排在后面；不提供轨迹就不声明。
  声明了轨迹的评测再覆写 `trial_transcript(run_id, trial)`：把一次原生试次读成句子序列（题目、模型的思考和回复、工具调用、工具结果），助手的 `adam_get_trajectory` 靠它读全轨；Harbor 的 `trajectory.json`、`.jsonl` 事件流、OpenAI 式消息列表在 `core.traces` 里各有一个现成的读取器。
- `run_profiles()` 的每一项是一个 `RunProfile`：
  - 沿用评测自己的作业模板 → `native_profile(credentials, model=…)`，不要自己拼模型；
  - 评测自己直接调模型时，通道按角色取：`tools/model_channels.py` 的 `channel_for(role)` 返回通道名、通道的字段和凭据的环境变量名，
    接口地址和模型名只在 `envscaler/shared/llm.yaml` 里，评测的配置只写角色，换通道不用改评测；
  - 用某个执行框架 → `harness`、`label` 取自 `harnesses.profile("<名字>")`，`models=[ModelProfile(id, credentials=[环境变量名], budget=BudgetPolicy(...))]`，另声明 `accepts`、`scopes`、`max_repeats`、`max_concurrency`、`versions`。

目录与记录用现成的：产物位置取自 `env_interface.core.layout`（`output_dir`、`runs_dir`、`branches_dir`），运行记录用 `env_interface.core.runs`（`create_run`、`submit`、`finish`、`locate`）。运行记录里封存的历史位置用 `runs.locate([...], run_id)` 按声明查找。

标准文本题（`task-packages/tasks/<id>/manifest.json` 与 `instruction.md`，答案在 `datasets/raw/<id>/expected.txt`）不需要写代码，在 Studio 的「接入评测项目」里直接接入；登记之后同样要做「4. 能在评测中心跑」的两件事。

## 2. 登记

适配器包放进 `env_interface/adapters/`、包的 `__init__.py` 里导出了适配器类，就算登记完了，没有别的步骤：
Studio 读源码发现它，排在随包发布的评测之后（多个按目录名排序）。`env_interface/registry.py` 的 `BUILTIN` 只管随包发布的评测和它们的顺序，接入评测时不要动它。

## 3. 效率指标与监控

- 效率指标：评测的 runner 在每道题结束时调用 `tools/metrics.py` 的 `record_trial()`，为这个试次写出 `metrics.json`（四项 token、工具调用、美元成本，协议 `trial-metrics-v1`）；
  写不出来只记一行日志，不影响评分。评测自己声明了执行框架（`run_profiles()` 里不是 `native_profile`）时，框架要有采集器、模型要有单价，
  `adam_connect_benchmark` 的待办里缺哪个就列哪项：采集器按 `metrics-onboarding` 在 `tools/collectors/` 下加一个文件（不改 `tools/metrics.py`）；
  单价请用户给，或联网查官方价格，写进 `configs/pricing.local.yaml` 的 `models`（不进 Git，写法同 `pricing.yaml`）并在注释里写明来源和日期
  （模型名是网关上的别名时，先问清它对应哪个官方模型）；查不到时成本保持 null，不要估一个填上。
  运行器不给每个试次建目录时（把一次运行的全部试次写进同一个文件），worker 为每个试次建一个目录，里面放一份指回原生文件的 `trial.json`，再对它调用 `record_trial()`。
- 监控：评测中心的批次 `monitor/` 自动能读（`plan.json` 与 `case-<序号>.json` 是统一接口按同一形状写的），不需要为监控做任何事；
  `python3 -m monitor.progress` 不带 `--publish` 时只把快照打印出来，可以用来核对。

## 4. 能在评测中心跑（必做）

评测中心评的是分支，按题集（suite）成批提交：题目本身不能直接评，评测中心也不替你建分支。
所以适配器放进去、能列题之后还要做下面两件事，接进来的评测才算能评（`adam_connect_benchmark` 带 benchmark 的待办里最后两项就是它们）：

1. 基线分支：给每道题建一个不改参数的分支（评测有预设时取默认预设或 control）并通过验收，命名统一，例：`<题号>-base`。
   题多时写一段一次性脚本逐题调用统一环境接口（`env_interface.api` 的 `spec`、`materialize`、`acceptance`），脚本放在 `benchmarks/<评测>/scripts/` 下。
2. 题集，二选一：
   - 在适配器里实现 `suites()`，发布一套基线题集。评测中心把发布的题集排在最前面，打开就默认选它，助手准备评测时也默认用它，所以优先这样做；
   - 做不到时，在评测中心把基线分支另存为一套题集（`adam_edit_suite` 留卡片，用户在界面上确认并另存）。

最后走一遍正式流程：`adam_get_evaluation_options` 查可选项，`adam_prepare_evaluation` 留一张评测卡片（一两道题、一次试次即可），用户确认后由评测中心提交。
之后跑题都走这条流程，不要用命令行直接起评测来代替（下面验收里的命令行冒烟除外）：命令行起的试次不在评测中心里，没有批次、成绩页和轨迹页。

## 5. 验收（必做）

```bash
cd <项目根目录>
# 命令行冒烟
env_studio/.venv/bin/python -B -m env_interface benchmarks
env_studio/.venv/bin/python -B -m env_interface list --benchmark <评测>
# 契约：所有已登记评测的声明完整性、读取一致性与分支一致性，新评测自动纳入
env_studio/.venv/bin/python -B -m unittest env_interface.tests.contract.test_protocol
# Studio 只凭声明就能为每个框架出计划、回读历史批次，且源码里没有任何评测名
env_studio/.venv/bin/python -B -m unittest env_studio.backend.tests.test_declared
# 效率指标：选一个已完成的真实试次，四项检查都通过（模型没有单价时只有 pricing_hit 不通过，等用户补单价）
python3 -B -m tools.metrics verify <试次目录>
# 全部改动都落在「改动范围」的表里
git status --short
# 接入不需要改动 Studio 或执行框架，也没有改动随版本更新的公共文件（下面两条都不该有输出）
git status --short env_studio harnesses
git status --short env_interface/registry.py tools/metrics.py configs/pricing.yaml
```

测试层默认不进 Git；没有它时用下面的最小检查代替前两组：

```bash
env_studio/.venv/bin/python -B - <<'PY'
from env_interface import api
name = '<评测>'
tasks = api.list_tasks(name)
assert tasks and api.describe(name, tasks[0]['task_id'])['id'] == tasks[0]['task_id']
assert api.run_profiles(name), '未声明运行方式'
for profile in api.run_profiles(name):
    print(profile.harness, [m.id for m in profile.models], profile.scopes)
PY
```

通过标准：各组检查通过；`git status` 对 `env_studio`、`harnesses` 没有输出，`env_interface/registry.py`、`tools/metrics.py`、`configs/pricing.yaml` 也没有改动，其余改动都在「改动范围」的表里；
Studio 的环境编辑器能看到题目，评测中心能为每个声明的框架生成计划；
`adam_connect_benchmark`（带 benchmark）的待办是空的，也就是每道题都有基线分支、有一套现成的题集；
评测自己的文档开头有介绍它是什么的一段，用户不需要再问"这个评测是干什么的"；
试次目录下有 `metrics.json`、`verify` 通过（或只差用户确认的单价），有一个从评测中心提交的批次（不是命令行起的试次）跑完，出现在 `monitor` 的快照里。
