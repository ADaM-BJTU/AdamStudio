# SWE-Bench Pro v2

在 AdamHarness 根目录运行。官方公开集共 642 题，覆盖 11 个仓库；`hard51` 对应官方的 51 题清单。镜像按题从 GHCR 拉取，缓存在本项目的专用 Docker 引擎中。

```bash
./bench.sh doctor swe-bench-pro-v2
task=instance_ansible__ansible-0ea40e09d1b35bcb69ff4d9cecf3d0defa4b36e8-v30a923fb5c164d6cd18280c02422f75e611e8fb2
./bench.sh plan swe-bench-pro-v2 --agent codex --task "$task"
./bench.sh run swe-bench-pro-v2 --agent codex --task "$task"
./bench.sh run swe-bench-pro-v2 --agent deepseek --task "$task"
./bench.sh run swe-bench-pro-v2 --agent opencode --task "$task"
```

重复传 `--task` 可指定多题。使用 `--split hard51` 选困难集；省略题号和分集时运行全部 642 题。默认使用 DeepSeek，每题一次，并发沿用 WorkBuddy Code。

```bash
./bench.sh run swe-bench-pro-v2 --agent codex --split hard51
./bench.sh run swe-bench-pro-v2 --agent opencode --split hard51
./bench.sh run swe-bench-pro-v2 --agent deepseek
```

| 参数 | 执行方式 |
| --- | --- |
| `--agent deepseek` | WorkBuddy DeepSeek Harness，模型取 `swebench_solver` |
| `--agent opencode` | WorkBuddy OpenCode 2.3.0，模型取 `swebench_solver`，使用 Chat Completions |
| `--agent codex` | WorkBuddy Codex CLI，模型取 `gpt-6.2-sol-high` |
| `--agent oracle` | 官方参考补丁，预期 reward 1 |
| `--agent nop` | 空补丁，预期 reward 0 |

在 `envscaler/shared/llm.yaml` 中修改 `swebench_solver.default`，可独立设置 SWE-Bench 的 DeepSeek 和 OpenCode 默认模型。单次运行用 `SWEBENCH_SOLVER_MODEL` 指定该文件中的模型名，例如：

```bash
SWEBENCH_SOLVER_MODEL=glm-5.3-flash-ark1 ./bench.sh plan swe-bench-pro-v2 --agent opencode --task "$task"
```

密钥由宿主机从项目 `.env` 加载。解题期间 Harbor 执行官方断网策略，本地转发仅接受模型请求。每题 50 分钟，最后一分钟预留给补丁和轨迹收集。评分使用原始镜像重新建容器，由官方 `PatchReplayAgent` 应用补丁并运行测试。

每次运行结束打印输出目录。将其设为 `RUN`，使用 `./bench.sh summary "$RUN"` 查看结果。

- `output/<时间>/generate/<试次>/agent/`：轨迹 `trajectory.json`、提交 `model.patch` 和原始会话。
- `output/<时间>/native/<试次>/`：补丁应用记录 `agent/replay.json`、判分 `verifier/reward.txt` 和原生 `result.json`。
- `output/<时间>/execution-summary.json`：按完整题号汇总，`graded` 为成功评分数，`resolved` 为通过数。对照运行直接查看 `native` 的评分。

OpenCode 复用 WorkBuddy 的 `configs/harnesses/opencode/docker/v2/` 中的 `opencode` 和 `rg`，按只读方式挂载。原始事件写入每题的 `agent/oc-output.txt`。

在已有 WorkBuddy 运行资产的机器上重新部署：

```bash
# 出网用的代理是本机设置（configs/machine.toml 的 network.host_proxy），下载题库和依赖时要用。
source scripts/machine-env.sh && export HTTPS_PROXY="$MACHINE_HOST_PROXY" HTTP_PROXY="$MACHINE_HOST_PROXY"
bench=benchmarks/swe-bench-pro-v2
.venvs/control/bin/python scripts/fetch_sources.py swepro2
runtime/bin/uv venv --python runtime/python/bin/python3.12 "$bench/.venv"
runtime/bin/uv pip install --python "$bench/.venv/bin/python" harbor==0.22.0 aiohttp
./scripts/docker-local.sh start swe-bench-pro-v2
./bench.sh doctor swe-bench-pro-v2
```

原生 Harbor 参数用 `"$bench/run.sh" -p "$bench/datasets/v2/tasks" -a oracle -i "$task"`。参见 [ScaleAI v2 说明](https://github.com/scaleapi/SWE-bench_Pro-os/tree/66f92766bba642462d4bbe5479e83f91f9211862/v2)。

## 环境构建与评分修复

三道题（qutebrowser、flipt、protonmail drive）的任务包在 `task-packages/`。题库里的原题保持只读，任务包只声明相对原题改了什么，
经统一接口（`env_interface`）物化成可以直接交给 Harbor 的分支、在全新容器里验收、提交运行。
一共 9 个环境构建和 1 个评分修复；构建一览、阶梯关系、哪些分支会带来信息、验收结果和指标口径见 [task-packages/README.md](task-packages/README.md)。
