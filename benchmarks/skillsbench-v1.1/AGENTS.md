# SkillsBench v1.1

## 1. 入口与身份

所有命令从本目录执行。

```bash
cd benchmarks/skillsbench-v1.1
# 请先在当前环境设置 CLI_PROXY_API_KEY。
./run_skillbench serve                                                   # 启动专用引擎和三个桥接服务
./run_skillbench oracle <branch-id> --jobs-dir <dir> [--concurrency N]   # 验收：Oracle 跑一个任务分支
./run_skillbench <身份> <task-id> [<task-id> ... | @list] --jobs-dir <dir> [--concurrency N]   # 评测：模型跑原题或分支
```

- **运行者身份。** 验收和评测开始前先询问运行者是谁：评测把身份作为第一个参数，环境接口用 `SKILLSBENCH_IDENTITY` 传入。结果写入 `output/<身份>/`。
- **引擎。** 桥接服务挂在宿主机引擎上；专用引擎重启后会换新的网络空间，`serve` 发现两个桥接容器还挂在旧的网络空间时会把它们重启。
- **统一入口。** 评测和验收都走 `run_skillbench`，引擎和容器的网络变量由它从本机设置里取出来再注入（项目根的 `configs/machine.toml`，经 `scripts/machine-env.sh` 导出成 `MACHINE_*` 变量）；直接调用 `bench eval run` 会丢失环境、模型和并发配置。
- `@list` 是每行一个题号的文件，`run_skillbench` 按同名目录在原题和分支中查找。
- `--concurrency` 同时设定题目并行和 Docker 构建并行，评测用 4。
- 模型默认 `glm-5.3-flash-workbuddy`（`run_skillbench` 里的选择表第 4 项）；context、reasoning、thinking、skill mode 的默认值依次为 80000、262144、high、enabled、with-skill。
- 输出目录放在项目目录内，专用引擎只挂载项目内的路径。

## 2. 运行

### 2.1 评测

多个题目交给 `bench eval run` 的并发池调度，结束一个补一个。

```bash
./run_skillbench <身份> @<清单> --jobs-dir <dir> --concurrency 4
```

**多次采样。** `bench eval run` 按题号去重，同一道题采样多次时每轮各起一个题目池，各用独立的 `--jobs-dir`。

```bash
for round in 1 2 3 4; do
  ./run_skillbench <身份> @<清单> --jobs-dir output/<身份>/<日期>/<批次>/pool-r$round --concurrency 4
done
```

### 2.2 验收

任务分支先用 Oracle 验收，reward 1 才进入模型评测。验收按分支逐个启动，每个分支一个 `--jobs-dir`。

### 2.3 后台运行与监控

评测和验收放后台跑，同时挂一个 Monitor 盯输出目录：每结束一次运行报一行（分支、reward、通过项数、Agent 用时），引擎无响应时告警，进程全部结束时退出。Monitor 单期 30 分钟，到期续挂。

```bash
./run_skillbench <身份> @<清单> --jobs-dir <dir> --concurrency 4 &    # 评测放后台
```

关闭评测用 PID 精确结束；`pkill -f 'bench eval run'` 会连带结束当前 shell。

### 2.4 结果目录

```text
output/<身份>/YYYY-MM-DD/<batch>/<task-id>/<job-timestamp>/<task-id>__<digest>/
```

| 文件 | 内容 |
|---|---|
| `result.json` | 运行是否结束；`error_category`、`agent_timeout_info` |
| `verifier/reward.txt` | reward |
| `verifier/ctrf.json` | 各测试项结果 |
| `verifier/test-stdout.txt` | verifier 的完整输出，含失败断言里的数值 |
| `timing.json` | 各阶段用时 |
| `trajectory/*.jsonl` | ACP 轨迹 |

有效结果同时具备非空轨迹和 `verifier/reward.txt`。reward 0 的运行保留轨迹和 verifier 证据。没有 `ctrf.json` 的运行说明 verifier 没跑起来，记为无效样本，补跑后再计入。

每批使用独立的 `--jobs-dir`，补跑只提交未完成或无效的题目。

## 3. 任务包

每题的任务包与跨题配方放在本目录，`env_interface/` 统一承载协议（`spec/`）、组合编辑器（`editor/`）、四层装配（`layers/`）、通用运行时（`runtime/`）与适配器（`adapters/skillsbench/`）。

```text
task-packages/
  README.md           # 题包索引：题号、维度数、覆盖层、分支数、状态
  tasks/<题号>/        # 任务包源码
    manifest.json     # 统一协议 v1：维度、取值、预设、约束、评分
    task.py           # 该题的 generate：只写本题与默认流程不同的部分
    NOTES.md          # 修改依据
    plugin.ts         # 容器内 OpenCode 插件规则
    rules.py          # 容器外执行器规则（probe / stale / revise / disturb）
    notify.txt        # 改坏后留在交付物旁的说明模板
  branches/<分支>/     # 编辑器生成的产物，带 branch.json（含 layers/comparability）和 acceptance.json
```

**流程。** 查询可改条件 → 组合/预览 → 生成分支 → Oracle 验收 → 模型评测。

```bash
# 在项目根目录执行
export SKILLSBENCH_IDENTITY="<身份>"
python3 -B -m env_interface describe skillsbench-v1.1 <题号>                               # 查询可改条件
python3 -B -m env_interface compose skillsbench-v1.1 <题号> --preset hard-final            # 组合校验与可比性检查
python3 -B -m env_interface create skillsbench-v1.1 <题号> --preset hard-final --as <名字> # 生成任务分支
python3 -B -m env_interface acceptance skillsbench-v1.1 <分支>                              # 验收：内部调用 run_skillbench oracle
python3 -B -m env_interface run skillsbench-v1.1 <分支>                                    # 提交评测，返回 run_id
```

分支名是 `<题号>-<名字>`。验收和运行的记录写入 `output/runs/`：`oracle-*/` 是验收输出，`run-*/` 是运行记录和轨迹。

**文档。**

| 文档 | 内容 |
|---|---|
| [docs/env-packages.md](docs/env-packages.md) | 环境包总览与设计 |
| [docs/task-branching.md](docs/task-branching.md) | 分支方案、每题的修改点和模型评测结果 |
| [docs/plan.md](docs/plan.md) | 批量制作计划 |
| [docs/hard-final-2026-12-01.md](docs/hard-final-2026-12-01.md) | 终版加难分支汇总 |

## 4. 网络链路

题目容器的网络变量由 `run_skillbench` 的 `load_container_env` 统一生成，评测和验收都调用它。Compose build args、容器 environment 和 `DockerSandbox.exec` 注入同一套代理、PIP、UV、NO_PROXY、PATH，Agent 和 Verifier 用相同的网络配置。

地址只有一份，在项目根的 `configs/machine.toml`（不进 Git，每一项的含义见 `configs/machine.example.toml`）：容器网关 `network.container_gateway`、容器代理 `network.container_proxy`、宿主机代理 `network.host_proxy`、模型中继端口 `network.model_relay_port`、引擎的网桥和地址池 `docker.bridge`、`docker.address_pool`。`run_skillbench` 用 `source ../../scripts/machine-env.sh` 把它们导出成 `MACHINE_*` 变量，`docker-compose.yaml` 里写的是这些变量；手工执行 compose 之前也要先 source 它。下表和 `docker-compose.yaml` 里的 `proxy-7897`、`model-relay-8317-bridge` 是沿用下来的服务名，实际端口来自本机设置。

| 请求 | 统一入口 | 实际出口 |
|---|---|---|
| 模型 API | `${network.model_relay_url}`（`model-relay-8317-bridge`） | 宿主 CLI Proxy |
| Ubuntu、Debian APT | `${network.container_proxy}` | 改写到清华 TUNA，经 `${network.host_proxy}` |
| PyPI、uv | `${network.container_proxy}` | `pypi.tuna.tsinghua.edu.cn`，经 `${network.host_proxy}` |
| Apache 下载 | `${network.container_proxy}` | 临时任务副本里改写为清华镜像；清华没有归档时用原 URL，仍经 `${network.host_proxy}` |
| GitHub、Arxiv、HuggingFace、自定义源 | `${network.container_proxy}` | 对应原站，经 `${network.host_proxy}` |

- `proxy-7897` 在宿主机网络命名空间中运行，题目容器的下载请求统一转发到本机设置的宿主机代理（`network.host_proxy`）。
- uv 使用 `UV_INSECURE_HOST=pypi.tuna.tsinghua.edu.cn`，适配题目镜像中的证书链。
- uv 只用清华源，不挂 `download.pytorch.org` 额外源。各分支的 Dockerfile、oracle、verifier 都没有 torch 一类的专属包；挂了额外源后 uv 会为每个包去该站再查一遍候选版本，该站不通时整次安装失败。
- OpenCode 用只读挂载的本地源码和 Bun 启动；日志出现 `Using pre-mounted opencode runtime in sandbox` 表示复用本地运行时。

**链路检查。** 启动题目前做一次。

```bash
source ../../scripts/machine-env.sh          # 导出 MACHINE_* 变量；缺的项用 ../../.venvs/control/bin/python ../../tools/machine_config.py check 看
docker info --format 'engine={{.ServerVersion}} containers={{.Containers}}'
curl --silent --fail \
  -H "Authorization: Bearer $CLI_PROXY_API_KEY" \
  "http://127.0.0.1:$MACHINE_MODEL_RELAY_PORT/v1/models" >/dev/null
```

出现 502、401 或 ECONNREFUSED 时重启对应的桥接服务后重做检查：APT 和下载问题重启 `proxy-7897`、`proxy-7897-bridge`，模型问题重启 `model-relay-8317-bridge`。

## 5. 故障排查

| 现象 | 处理 |
|---|---|
| Agent 到时限被切断，没有交付物 | 按结果记录；要放大时限时建 `agent_timeout_sec` 分支 |
| Verifier 超时 | 只重跑缺少完整 verifier 的题目，用新的 `--jobs-dir` |
| 没有 `ctrf.json`（verifier 装依赖时下载失败） | 记为无效样本，补跑 |
| APT 502、PyPI EOF、uv 下载失败 | 重启 `proxy-7897`、`proxy-7897-bridge`，重做 APT、PyPI、uv 探测 |
| 模型请求 502、401、ECONNREFUSED | 重启 `model-relay-8317-bridge` |
| `ACP error -32000: Authentication required: provider authentication required`，0 次工具调用，题目池自动重试 3 次都一样 | key 没有作为环境变量进容器：`run_skillbench` 的 opencode 分支要用 `--agent-env CLI_PROXY_API_KEY=…` 传进去（配置里的 `apiKey` 是 `{env:CLI_PROXY_API_KEY}`）。先跑一条样本确认模型开始调用工具，再放全量 |
| `Process closed stdout (rc=1)`，`server exited unexpectedly (signal SIGKILL)`：题目容器 OOM | 模型在容器里起后台并行计算，内存超过 `task.md` 的 `memory_mb`；题目池自动重试 3 次。用 `docker events --filter event=oom` 实时确认（事件缓冲区会被后续事件覆盖，事后查不到），再看 `docker stats` 和轨迹末尾的后台任务 |
| 日志里 `install_cmd` 为空 | OpenCode 通过本地源码和 Bun 启动，跳过安装；以容器内启动命令和挂载记录为准 |
| 磁盘写满或 Docker 无法写入 | 暂停新增题目，保留环境、镜像、轨迹和 verifier 日志；查看 `df -h /` |

## 附：轨迹导出

以 `example` 为例，实际使用运行者的身份。

```bash
evalscope service \
  --host 127.0.0.1 --port 9000 \
  --outputs benchmarks/skillsbench-v1.1/output/example/evalscope-live

skillsbench/.venv/bin/python evalscope_export.py \
  --source output/example --output output/example/evalscope-live --watch
```
