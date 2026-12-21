# Terminal-Bench 可编程任务包

## 设计与目录

采用 SkillsBench 分工。公共框架负责 describe、materialize、acceptance、run；每题单独实现输入改写、题面联动、期望值和评分。前端与训练 Agent 使用同一接口。

任务包位于 `benchmarks/terminal-bench-2.1/task-packages`。

- 从 AdamHarness 根目录运行 `./.venvs/harbor/bin/python -B -m env_interface`。
- `env_interface/adapters/terminal_bench/service.py` 继承公共 BranchService，供命令行、网页和训练 Agent 调用。
- `env_interface/adapters/terminal_bench/runner.py` 执行 Harbor 评测，`results.py` 读取评分、日志和轨迹。
- `task-packages/tasks/<task-id>/task.py` 定义继承 `TaskPackage` 的任务类。题目参数由同目录的 `manifest.json` 声明。
- `task-packages/branches/<branch-id>/`：完整 Harbor 题目及分支元数据。
- `output/task-packages/runs/<run-id>/`：配置、日志、轨迹、产物和评分。

页面和数据生成使用 `task-packages/.venv/bin/python`，在本目录安装 pandas/pyarrow；后台评测直接使用 `config.acp.json` 声明的现有 Harbor Python。凭据从服务进程 `TB21_API_KEY` 或 `CLI_PROXY_API_KEY` 读取。页面与记录使用环境引用。

## 统一任务包清单

每道题的目录包含 `manifest.json`、`task.py` 和 `NOTES.md`。逐题配置见 [任务包索引](README.md)。
`suite_v21` 的 `initial`、`interaction`、`combined` 保留原有预设 ID 和行为。组合预览显示实际生效的环境层。已有分支通过原 ID 读取，新建与更新使用统一 BranchRecord 格式。

## 使用命令

新提交默认使用 `deepseek-v4.1-flash-workbuddy`。原题与分支的启动命令见 [Terminal-Bench 2.1 AGENTS.md](../AGENTS.md)。

任务包使用独立 Python 环境。首次安装时可通过仓库配置的 Python 包源安装全部依赖，已缓存的数据处理轮子通过 `--find-links` 复用。

```bash
cd benchmarks/terminal-bench-2.1
../../.venvs/harbor/bin/python -m venv task-packages/.venv
task-packages/.venv/bin/python -m pip install --find-links task-packages/wheels -r task-packages/requirements.txt
```

```bash
# 在项目根目录执行
./.venvs/harbor/bin/python -B -m env_interface describe terminal-bench-2.1 multi-source-data-merger
./.venvs/harbor/bin/python -B -m env_interface create terminal-bench-2.1 multi-source-data-merger --set mode=generated --set conflict_ratio=0.8 --as high-conflict
./.venvs/harbor/bin/python -B -m env_interface acceptance terminal-bench-2.1 multi-source-data-merger-high-conflict
./.venvs/harbor/bin/python -B -m env_interface run terminal-bench-2.1 multi-source-data-merger-high-conflict --config '{"repeats":1,"timeout_sec":900,"output_tokens":32768}'
./.venvs/harbor/bin/python -B -m env_interface status terminal-bench-2.1 '<run-id>'
```

原题：`create multi-source-data-merger --as original`。对照基线：`--set mode=generated --set conflict_ratio=0.1`。`--parent-branch-id` 记录对照对象，`--experiment` 接收包含 question、evidence 的 JSON。先验收，再运行。

## Python 和 HTTP 接口

```python
from env_interface import api

benchmark = 'terminal-bench-2.1'
options = api.describe(benchmark, 'multi-source-data-merger')
branch = api.materialize(benchmark, 'multi-source-data-merger',
    {'mode':'generated','conflict_ratio':0.8},
    experiment={'question':'冲突增加是否导致遗漏？','evidence':'待检验假设'})
report = api.acceptance(benchmark, branch['branch_id'])
result = api.run(benchmark, branch['branch_id'], {'repeats':1})
```

接口返回 JSON 对象：

| 方法 | 输入 | 返回 |
| --- | --- | --- |
| describe | benchmark、task_id | manifest：defaults、parameters、presets、约束、评分版本 |
| materialize | benchmark、task_id、selection、可选 name/experiment/parent_branch_id | branch_id、path、params、changes、facts和题面 |
| acceptance | benchmark、branch_id | passed、checks、验收方法与时间 |
| run | benchmark、branch_id、config | run_id、queued 状态和运行配置 |

HTTP：GET `/api/packages`、`/api/packages/<id>`、`/api/branches`、`/api/runs`、`/api/runs/<id>`。
POST `/api/preview` 和 `/api/branches` 使用 `{task_id, selection, name?, experiment?, parent_branch_id?}`。
POST `/api/acceptance` 使用 `{branch_id}`；POST `/api/runs` 使用 `{branch_id, config}`。
GET `/api/runs/<id>/stream?kind=events&offset=0&trial=<trial-id>` 返回 items、offset、more；下一次传回 offset。kind=log 读取启动日志。未完成的 JSONL 行留待下一次读取。
错误返回 HTTP 400/500 和 `{error: "..."}`。创建返回 201，提交运行返回 202。

## 前端

```bash
# 在项目根目录执行
./.venvs/harbor/bin/python -B -m env_interface serve terminal-bench-2.1 --host 127.0.0.1 --port 9012
```

远程操作请用自己的 SSH 隧道转发本地端口，不要把服务直接暴露到公网。

## 执行和评分

完整分支 → Harbor Job → 独立 Docker 容器 → PackageDeepSeekACP 上传公开输入 → DeepSeek Harness 接收整题 → Harbor 执行评分并收集 ACP 轨迹。

参考答案与评分输入快照保存在分支的 tests/，由 Harbor 在 Agent 执行结束后上传。task-packages/ 整体不挂载到容器。输入路径及产物路径由 manifest.runtime 声明。

验收包含正确产物通过、漏用户/选错值/漏冲突/空产物拒绝。验收报告记录方法为本机参考产物检查；容器环境和实际 Agent 执行通过后记录在运行报告。原题保留原生三项断言和 reward 规则，另存完整审计；生成分支使用 generated-v1。merged_only 选择合并测试子集，题面同步缩减交付要求。

完整率实验固定模型、时间、输出预算、随机种子及评分版本；一次主动改变一个研究条件。记录研究问题、轨迹依据和必要联动。原题/生成数据、full/merged_only 分组统计，运行异常与计分失败分开。

## 开发与扩展

### 新建分支的评分要求

以原题评分为基线，逐项保留原题的检测点、覆盖范围和通过标准。新建分支时，针对新增条件增加独立检测点，禁止删除原题检测点、缩减测试覆盖、放宽通过标准，或用更简单的用例替代原有检测点。

若分支改变输入或交互流程，按新环境调整测试数据和期望结果，保留原题的检测目标与约束强度。验收时逐项核对原题检测点在分支中仍有效，并确认满足原题要求但漏掉新增条件的反例会被相应的新检测点拒绝。

### 困难分支的设计与验收

1. **明确要考查的能力。** 为每个分支写明环境改了什么、模型需要重新判断什么、哪项评分能检验这种判断。例如会议排期加入跨时区的重复事件，检测模型能否换算实际占用时间并重算最早时段。
2. **单维度分支聚焦一个主要因素。** 初始状态分支考查开局变化，交互过程分支考查首轮后的变化，综合分支组合两者。先分别验收各因素，再验证组合后的行为。
3. **保持与原题可比。** 对照原题的输入规模、主要目标、可用工具和提示粒度。确需调整时，在分支记录里注明差异，汇总时单列结果并说明改动对可比性的影响。
4. **让交互更新改变正确结果。** 首轮提交通过后发布新输入。验收时确认首轮的正确产物会因漏掉更新而在第二轮失分，并确认按新条件重新交付能够通过。优先选择需要重新判断或制定方案的环境变化。
5. **用参考解校准难度和阈值。** 在正式评测容器中验证新条件下存在可行解。设置精度、性能和时间阈值时，记录参考解的实测结果，为正常波动留出合理余量。
6. **按同配置比较原题和分支。** 对齐模型入口、Harness、工具、上下文、输出预算和解题时限。复用历史原题结果时记录配置差异。单次试跑用于定位失分点，判断难度变化是否稳定时，对代表性题目复跑或换样本复核。
7. **记录失分发生的阶段和原因。** 初始状态分支记录失分的检测点。交互和综合分支分别记录首轮是否通过、环境更新是否下发、最终提交是否通过。汇总时区分原题要求失分、新增条件失分、解题超时和评测流程异常。

### 任务包开发

以下是已有的十二个任务包：`multi-source-data-merger`、`db-wal-recovery`、`constraints-scheduling`、`cancel-async-tasks`、`llm-inference-batching-scheduler`、`regex-log`、`portfolio-optimization`、`cobol-modernization`、`sparql-university`、`prove-plus-comm`、`overfull-hbox`、`largest-eigenval`。
数据库包支持编码/已解码起点、基础行数最高 100,000、事务数最高 1,000、插入/更新/删除组合与 XOR 参数。
排期包支持原始 ICS/已解析起点、忙碌程度（低/中/高/极高）、时长、前后缓冲和可行/最早终点。
各题说明及评分语义见各自 README.md。前端选择任务包后自动切换参数和默认时限。

项目根目录的 `env_interface/` 提供任务基类、分支服务和参数校验。
本评测的 `task_framework/branch_files.py` 负责 Harbor 目录装配和产物验收。
`task_framework/verifier_entry.py` 在创建分支时复制到评分目录，由容器执行。
任务包通过 manifest.runtime 声明输入与产物；`run_defaults.timeout_sec` 指定每题推荐时限。
新参数中 select 的 value 可为数字，页面根据 default 类型进行序列化。

```bash
./.venvs/harbor/bin/python -B -m env_interface describe terminal-bench-2.1 db-wal-recovery
./.venvs/harbor/bin/python -B -m env_interface create terminal-bench-2.1 db-wal-recovery --set mode=generated --set operation_mix=mixed --as my-mixed
./.venvs/harbor/bin/python -B -m env_interface acceptance terminal-bench-2.1 db-wal-recovery-my-mixed
./.venvs/harbor/bin/python -B -m env_interface describe terminal-bench-2.1 constraints-scheduling
./.venvs/harbor/bin/python -B -m env_interface create terminal-bench-2.1 constraints-scheduling --set mode=generated --set busy_level=high --set duration_minutes=90 --as my-calendar
./.venvs/harbor/bin/python -B -m env_interface acceptance terminal-bench-2.1 constraints-scheduling-my-calendar
```

在 `tasks/<task-id>/manifest.json` 声明 id、defaults、parameters、presets、scoring 和 runtime。
在同目录 `task.py` 实现 `TaskPackage` 子类的 instruction、generate 和 acceptance 方法，并由 `__init__.py` 以 Task 名称导出。基类按清单校验参数。generate 装配 instruction.md、task.toml、environment/ 和 tests/，并返回供页面展示的输入统计。
历史 Harbor 作业通过 `tp.agent:PackageACP` 加载 ACP 适配器。

主体逻辑写注释。编辑使用 apply_patch；复制题目采用普通独立副本。验收改动前后的实际行为和评分边界。

```bash
cd benchmarks/terminal-bench-2.1
export PYTHONPATH="$PWD/../.."
task-packages/.venv/bin/python -B -m unittest discover -s task-packages/tasks/multi-source-data-merger/tests -v
task-packages/.venv/bin/python -B -m unittest discover -s task-packages/tests -v
task-packages/.venv/bin/python -B -m unittest discover -s task-packages/tasks/db-wal-recovery/tests -v
task-packages/.venv/bin/python -B -m unittest discover -s task-packages/tasks/constraints-scheduling/tests -v
```


## 新增五题任务包

以下任务包均用 manifest.json 定义 original/generated 模式与预设，由 task.py 实现题面、数据组装和验收。

- cobol-modernization：transaction_mode=single/sequence；困难分支使用 24 笔交错交易及无效记录。
- sparql-university：department_scope=independent/same；困难分支要求欧盟地点和超过 10 名在读学生的条件落在同一个任职院系。
- prove-plus-comm：proof_target=commutativity/distributivity；困难分支用固定 Peano 自然数、加法与乘法定义证明分配律。
- overfull-hbox：text_width=2.5/2.1/2.0/1.6 英寸；固定同一文本和词表，在较窄栏宽消除溢出警告。
- largest-eigenval：matrix_family=random/near-tie；生成分支检查近等模复特征对、谱半径和特征向量残差。

任务包文件仍只从 task-packages/tasks/<task-id>/ 加载。宿主参考验收使用 Terminal-Bench 2.1 目录内的镜像、缓存及评分依赖，不增加公共接口或修改共享 OpenCode2 harness。


## 两份持续更新的清单

服务器上维护以下两份 Markdown 清单：

- `task-packages/任务包总览.md`：登记全部任务包、原题路径、配置参数、预设、运行产物与评分说明。
- `task-packages/任务分支运行记录.md`：登记全部已创建分支、参数、父分支、验收状态及全部 run_id、模型、状态、reward、测试结果、步骤、工具调用、错误和 ACP 轨迹路径。

每次新增、修改或移除任务包，更新任务包总览。每次物化分支后，立即记录 branch_id、参数、父分支和 acceptance 状态。提交运行后立即记录 run_id 和 queued 状态；状态变为 running、completed 或 error 时更新同一行结果，不能覆盖或删除历史运行。分支验收、运行目录和 ACP 轨迹路径一并登记。完成工作前核对两份清单中的数量和 ID 与 branches/ 及 output/task-packages/runs/ 实际记录一致。

本轮困难分支和已登记的其它任务包见《任务包总览》。

## V2 分支

`suite_v2` 支持 `initial`、`interaction`、`combined` 三种预设。初始状态分支一次性交付。交互和综合分支在同一会话里用 `/app/submit_v2` 提交两次。第一次通过后，由评测进程发布下一阶段数据。第二次提交保存最终快照，评分按两个阶段的真值分别核对。

从 AdamHarness 根目录创建及验收会议排期的交互分支：

```bash
./.venvs/harbor/bin/python -B -m env_interface create terminal-bench-2.1 constraints-scheduling --set mode=generated --set suite_v2=interaction --as hard-suite-v2.0-interaction
./.venvs/harbor/bin/python -B -m env_interface acceptance terminal-bench-2.1 constraints-scheduling-hard-suite-v2.0-interaction
```

《任务包总览》和《任务分支运行记录》的 V2 小节登记当前已物化的分支和容器验收状态。
