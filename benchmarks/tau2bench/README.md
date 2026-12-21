# τ²-Bench · BranchBench-20（tau2bench）

τ²-Bench BranchBench-20 测的是 Agent 在**双控客服对话**里按领域政策使用工具并应对用户侧编辑的能力：
被测 Agent 扮演客服，拿到领域政策与一组业务工具；另一侧是模型驱动的用户模拟器，按场景脚本（persona、诉求、已知信息、任务指令）发起对话。
本评测接入的是 EditKit 1.0 的 BranchBench-20：从 τ²-Bench 的 telecom 与 retail 领域各取带编辑维度的案例，共 **20 题（telecom 12 + retail 8）**。

- **测什么**：Agent 面对用户侧的初始状态编辑、信息披露时机、授权次序、地址确认与修改回执等变化，能否核实真实状态、遵守政策与授权范围，并推动对话完成任务。
- **一道题长什么样**：题包（`task-packages/tasks/TAU-*/`）含可读的场景摘要 `instruction.md` 与 `manifest.json`（TaskSpec v1）。
  真正交给 Agent 的是运行时按封套装配的领域政策、工具与开场对话；用户模拟器与固定前缀由评测端注入，不向被测 Agent 披露。
- **怎么判分**：每题 0 或 1 分，用 tau2 官方 `evaluate_simulation(EvaluationType.ALL, solo_mode=False, domain=...)`：
  `evaluation_criteria.reward_basis` 各分项的乘积（telecom 组为 `ENV_ASSERTION`，其中 A04/A05 另加 `ACTION`；
  retail 组未写 `reward_basis` 时按 tau2 默认的 `DB` + `COMMUNICATE`）；`max_steps` 或 `too_many_errors` 提前终止记 0 分。
- **规模与来源**：τ²-Bench 提交 `f8de30c298689cbe0117d76a378e7315a17e5bd8`（Sierra Research，MIT）的 telecom/retail 任务数据与政策，
  案例与预设来自 EditKit 1.0（`kit/catalog.json` 的 20 条 tau2 记录）。只包含这 20 道带编辑维度的题，不含旧版 airline/telecom 100 题，历史成绩不与旧 tau2bench 可比。
- **可调维度与预设**：
  - `TAU-A01…A05`（telecom，initial_state）：`initial_state.initialization_actions`，在初始化动作末尾追加一次用户设备动作（不改为默认值与 `control` 对照）；
  - `TAU-B01…B05`（telecom，interaction）：`location_disclosure`（`opening` / `on_question`），位置开场主动披露还是被问到才说；
  - `TAU-C01…C05`（retail，interaction）：`authorization_scope`（A/B/C），同一订单改址与换商品的授权次序，`address_first` 为先授权地址的补充配置；
  - `TAU-D01…D03`（retail）：`address_acknowledgment`（neutral / detail）；`TAU-D04…D05`（telecom）：`post_change_feedback`（explicit / icon）；
  - 每题另有 `seed` 维度：A 组 42/43/44，B/D 组 201/202/203，C 组 301/302/303；对照两侧必须同种子。
  - 预设：`control`（原题对照）与 `branch`，C 组另有 `address_first`；B/C/D 组必须用 `control` 作对照（不能用 `native`，否则开场、已完成操作与剩余预算不同）。
  - C/D 组有 `forced_history` 固定前缀：按顺序回放工具动作与回执并从剩余步数接手，不重置步数；回放过程逐句核对前缀。
- **预算**：A 组 40 个 orchestrator steps，B/C/D 组 80 个（含固定前缀已用步数）；单题默认时限 900 秒，最多重复 3 次，最多并发 2（`config.json`）。

## 目录与运行环境

```text
benchmarks/tau2bench/
├── config.json                    钉住的上游提交、模型角色与预算默认值
├── kit/                           EditKit 1.0 的 envkit.py、catalog.json（20 条）与 20 个案例 JSON（评测端专用）
├── upstream/                      tau2 源码、telecom/retail 数据与 requirements-tested.txt（不进 Git）
├── .venv-tau2/                    评测自己的 Python 3.13 虚拟环境（不进 Git）
├── task-packages/tasks/<题号>/     manifest.json（统一协议 v1）与 instruction.md
├── scripts/build_task_packages.py  从 kit 案例生成 20 个题包的脚本
├── scripts/create_baseline_branches.py  给 20 道题建 <题号>-base 基线分支并验收
├── run.sh                         设好 tau2 源码/数据路径后执行给定命令（例：探针）
└── output/                        分支与运行产物（不进 Git）
```

运行环境（`requirements-tested.txt` 不含 tau2 包本身，靠适配器把 `upstream/src` 加入 `sys.path`）：

```bash
# 在项目根目录执行
uv venv --python 3.13 benchmarks/tau2bench/.venv-tau2
# 走清华 PyPI 镜像
uv pip install --python benchmarks/tau2bench/.venv-tau2/bin/python \
  -r benchmarks/tau2bench/upstream/requirements-tested.txt \
  --default-index https://pypi.tuna.tsinghua.edu.cn/simple
```

模型与凭据不写在评测配置里：`config.json` 的两个模型块各指向 `envscaler/shared/llm.yaml` 的一个角色（都是 `workbuddy_solver`），
通道、接口地址、凭据的环境变量名和代理都取自那里。要临时换通道就设 `TEST_SOLVER`（选通道的规则见 `tools/model_channels.py`），评测配置和源码里不出现任何地址。
本机的地址、代理和网段另见 `configs/machine.toml`（模板 `configs/machine.example.toml`）。

## 统一接口中的用法

适配器在 `env_interface/adapters/tau2bench/`，登记在 `env_interface/registry.py` 的 `BUILTIN`（标识 `tau2bench`，展示名 `τ-bench 2.0`）。

```bash
# 在项目根目录执行
env_studio/.venv/bin/python -B -m env_interface list --benchmark tau2bench
env_studio/.venv/bin/python -B -m env_interface describe tau2bench TAU-C05
env_studio/.venv/bin/python -B -m env_interface preview tau2bench TAU-C05 --set authorization_scope=B --set seed=303

# 基线分支与验收（或直接运行 scripts/create_baseline_branches.py 一次建完 20 条）
env_studio/.venv/bin/python -B -m env_interface create tau2bench TAU-C05 --preset control --as base
env_studio/.venv/bin/python -B -m env_interface acceptance tau2bench TAU-C05-base
env_studio/.venv/bin/python -B -m env_interface run tau2bench TAU-C05-base --config '{"dry_run": true}'
env_studio/.venv/bin/python -B -m env_interface status tau2bench '<run_id>'
```

发布题集 `BranchBench-20-baseline` 由适配器的 `suites()` 给出：每道题配它的 `<题号>-base` 分支，分组 `control`。
正式评测请走评测中心的评测卡（`adam_get_evaluation_options` → `adam_prepare_evaluation`）；命令行 `run` 只用于冒烟。

一次正式运行写到 `benchmarks/tau2bench/output/runs/<run_id>/`：

```text
run.json                           运行记录：分支、参数、配置、results 与 summary
plan.json                          提交时冻结的 envkit.prepare 封套
launch.log                         worker 与模型的输出
native/results.json                每条模拟的 SimulationRun + reward_info（simulations[]）
native/trials/<题号>-trial-<i>/trial.json  效率指标采集用的试次指针
native/trials/<题号>-trial-<i>/metrics.json  四项 token、工具调用、步骤与美元成本
```

## 可见性边界与来源

- `kit/cases/tau2/*.json` 与分支里的 `prepared.json` 是评测端材料，含隐藏业务数据、参考动作、用户私有信息、判分条件与固定前缀；
  求解 Agent 只能拿到领域政策、工具定义与对话中实际出现的消息。
- 模拟环境与工具回执只在本地运行，不发起真实业务网络请求；被测模型与用户模拟器模型会走各自的模型接口。
- 上游 τ²-Bench 采用 Sierra Research 的 MIT 许可（见 `upstream/LICENSE`）；EditKit 1.0 的项目自有数据和适配器对外再分发需另行确认。
