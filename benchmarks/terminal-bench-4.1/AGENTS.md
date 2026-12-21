# Terminal-Bench 4.1

- 官方题库为 Harbor Hub 的 `terminal-bench/terminal-bench@5`，对应 4.1.0，共 66 道原题。
- 在本目录运行 `./scripts/fetch-dataset.sh`。下载暂存在 `.download/`，核对完整后放入 `datasets/tasks/`。需要代理时通过 `TB41_DOWNLOAD_PROXY` 传入代理地址。
- 运行 `./run.sh --task vf2-speedup-networkx` 验证 DeepSeek ACP。默认模型为 `deepseek-v4.1-flash-workbuddy`，接口凭据使用 `TB41_API_KEY` 环境变量。网络或依赖下载失败时，使用 `--mirror` 选择备用下载源。
- Harbor 使用每道原题自己的容器配置、时限和评分器。原题指定独立评分环境时，Harbor 启动独立评分容器。任务结束后立即回收该次评测容器。
- 启动时打印 `RUN_DIR`。该目录位于 `output/`，其下的 `native/` 保存 Harbor 原生结果、Agent 轨迹及评分日志。

## Codex ACP

在当前终端设置 上游网关 凭据环境变量 TB21_CODEX_API_KEY，然后从本目录启动。

```bash
./run.sh --agent codex-acp --task vf2-speedup-networkx
```

默认使用 gpt-6.2-sol、high 推理、131072 Token 上下文预算，关闭上下文压缩。题库暂存期间，可用 --task-root output/staged-smoke 指向已下载的验证题。

本次 RUN_DIR 下的 native 单题目录保存 agent/acp-events.jsonl、agent/codex-context.jsonl、result.json 和 verifier/。模型网关状态记录在 RUN_DIR 下的 codex-relay.jsonl。

## 镜像下载与续跑

- 4.1 专用 Docker 引擎的守护进程配置由 `../../scripts/docker-local.sh` 按本机设置生成（`configs/docker-daemon-benchmark.json`，是本机产物，不进 Git）：出网代理和镜像站（`docker.registry_mirrors`）在项目根的 `configs/machine.toml` 里填，每一项的含义见 `configs/machine.example.toml`。Docker Hub 的运行时拉取和基础镜像构建经其中的代理和镜像站。
- `config.acp.json` 里的模型中继地址和容器代理写成 `${network.model_relay_url}`、`${network.container_proxy}`，由 `run.py` 读取时展开，同样来自 `configs/machine.toml`。
- configs/image-sources.json 保存 Docker Hub、GHCR、Quay 的仓库替换规则，任务和独立评分环境通过 image_sources.MirrorDockerEnvironment 补拉缺少的镜像。
- 启动批量任务前预构建 Harbor 的网络控制辅助镜像，执行一次独立评分环境启动检查。
- 评分成功以完整试验结果和 verifier/reward.json 为依据，下载失败、Agent 异常和运行中断分别记录。
- 每次任务结束立即回收对应容器，异常残留由派发脚本按本次运行目录清理，缓存镜像保留供后续复用。

## 运行结果状态规范

- `scored` 表示评分器已写出 `reward.json` 或 `reward.txt`，结果可以计入统计。
- `agent_failed` 表示 Agent 会话返回错误，评分器没有完成有效评分。
- `verifier_failed` 表示评分器未写出评分文件，或评分环境执行失败。
- `result_invalid` 表示 Harbor 结果文件无法解析。
- `no_result` 表示运行没有产生完整试验结果。
- `launcher_failed` 表示启动器自身异常，和 Agent 解题失败分开记录。
- `post_score_collection_error` 作为评分警告保留在 `harness_warning`，已有评分仍计入统计。
- 统计通过率时只使用 `scored` 记录，其他状态单独列为运行异常。
