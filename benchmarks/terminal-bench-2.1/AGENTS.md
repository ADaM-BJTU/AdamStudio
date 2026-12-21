# Terminal-Bench 2.1 通过 DeepSeek Harness 运行

新提交的原题和任务包默认使用 DeepSeek Harness，通过 ACP 把整道题交给 Agent。Harbor 创建题目容器、执行测试并保存评分和轨迹。默认模型为 `deepseek-v4.1-flash-workbuddy`，单次模型响应上限为 32,768 tokens，ACP 单条消息读取上限为 16 MiB。

## 准备

```bash
cd benchmarks/terminal-bench-2.1
../../scripts/docker-local.sh start terminal-bench-2.1
# 请先在当前环境设置 TB21_API_KEY。
```

`TB21_API_KEY` 从当前终端传给评测，题目容器通过 `DEEPSEEK_API_KEY` 读取。容器内的 Messages 网关地址由本机设置算出：`config.acp.json` 里写的是 `${network.model_relay_url}`（容器网关加模型中继端口），`tb21_acp/config.py` 读取时用 `tools/machine_config.py` 展开，值在项目根的 `configs/machine.toml` 里。DeepSeek CLI 和 Node 以只读方式挂载。下载路由和评分依赖按下方对应小节准备。

## 启动原题

```bash
./run-acp.sh --task regex-log --batch-size 1
./run-acp.sh --tasks-file selected-tasks.txt --batch-size 2
./run-acp.sh --tasks-file selected-tasks.txt --batch-size 4 --workers 4
```

任务清单每行写一个题目 ID。镜像已经缓存时可加 `--skip-pull`。用 `--model deepseek-v4.1-flash-workbuddy --output-tokens 32768` 显式指定模型与单次输出上限。各批的评分和异常写入 `output/acp-<UTC 时间>/batch-*-status.json`，整批汇总在同目录的 `summary.json`。

### 用 Codex ACP 跑原题

Codex ACP 使用 `harnesses/codex/upstream/` 下的 `codex-acp`，Node 复用 SkillsBench 的，通过 上游网关 Responses API 调用
`gpt-6.2-sol`。启动前将 上游网关 Key 注入当前终端的 `TB21_CODEX_API_KEY`。

```bash
./run-acp.sh --agent codex-acp --model gpt-6.2-sol \
  --task overfull-hbox --batch-size 1 --workers 1 --skip-pull
```

用单题目录中的 `agent/acp-events.jsonl` 查看工具调用，用 `result.json` 和
`verifier/` 查看原生评分。

### 使用 env_interface 跑 Codex ACP

任务包原题和已验收分支通过 env_interface 选择 Codex ACP。Codex 模型请求使用
SkillsBench 相同的 relay provider 和 API key ACP 初始化。Terminal-Bench adapter
在本地创建单次运行 Unix socket，将 Responses 请求转发到 上游网关。运行前在服务端
环境设置 TB21_CODEX_API_KEY。

启动示例

    ./.venvs/harbor/bin/python -B -m env_interface run terminal-bench-2.1 <branch-id> --config '{"harness":"codex-acp","model":"gpt-6.2-sol","reasoning_effort":"high","context_window":131072,"compaction":false}'

运行结果中的 codex_diagnostics 记录请求工具定义、响应类型、HTTP 状态和转发连接错误。
原始诊断事件保存在 codex-context.jsonl 与 codex-relay.jsonl，可从运行文件列表下载。

## 任务包统一接口 v1

从 AdamHarness 根目录使用项目的 Pydantic v2 Python 执行：

```bash
./.venvs/harbor/bin/python -B -m env_interface list --benchmark terminal-bench-2.1
./.venvs/harbor/bin/python -B -m env_interface compose terminal-bench-2.1 multi-source-data-merger --preset hard-suite-v2.1-combined
./.venvs/harbor/bin/python -B -m env_interface create terminal-bench-2.1 multi-source-data-merger --preset hard-suite-v2.1-combined --as demo
./.venvs/harbor/bin/python -B -m env_interface acceptance terminal-bench-2.1 multi-source-data-merger-demo
./.venvs/harbor/bin/python -B -m env_interface run terminal-bench-2.1 multi-source-data-merger-demo --config '{"dry_run":true}'
```

任务包索引在 [task-packages/README.md](task-packages/README.md)。清单采用公共四层协议，各题保留原生 Harbor 目录和评分规则。交互分支使用 `/app/submit_v2` 保留首轮通过后发布变化、再次提交的流程。

## 启动任务包分支

新建分支时，保留原题的全部评分检测点、覆盖范围和通过标准，并按新增条件增加检测点。详见 [任务包评分要求](task-packages/AGENT.md#新建分支的评分要求)和[困难分支设计与验收](task-packages/AGENT.md#困难分支的设计与验收)。

```bash
# 在项目根目录执行
# 请先在当前环境设置 TB21_API_KEY。
./.venvs/harbor/bin/python -B -m env_interface acceptance terminal-bench-2.1 raman-fitting-hard-suite-v1
./.venvs/harbor/bin/python -B -m env_interface run terminal-bench-2.1 raman-fitting-hard-suite-v1 --config '{"repeats":1,"timeout_sec":900,"output_tokens":32768}'
./.venvs/harbor/bin/python -B -m env_interface status terminal-bench-2.1 '<run-id>'
```

验收通过后才可提交。网页启动后，与 CLI 共用任务包后端和运行记录。

```bash
./.venvs/harbor/bin/python -B -m env_interface serve terminal-bench-2.1 --host 127.0.0.1 --port 9012
```

远程操作请用自己的 SSH 隧道转发本地端口，不要把服务直接暴露到公网。

## 容器回收

- 每次评测或容器验收在成功、失败、超时或取消后，都要及时停止并移除本次创建的容器，释放内存等资源。
- 先保存评测结果、日志和轨迹，再回收容器。结束前确认本次创建的容器已移除。

## 查看日志与轨迹

- 原题日志和轨迹在 `output/acp-<UTC 时间>/batch-*/native/<trial>/`。
- 任务包的运行状态在 `output/task-packages/runs/<run-id>/run.json`，单题文件在同目录的 `native/<trial>/`。
- `agent/acp-events.jsonl` 用于网页增量读取，`agent/trajectory.json` 是 Harbor 汇总的轨迹，`agent/acp-summary.json` 记录 ACP 会话信息。终端可用 `tail -f` 查看事件文件。
- `verifier/` 保存评分日志，`result.json` 保存本次评分与异常。每次尝试的 DeepSeek 状态在 `agent/dsh-home/`。

## 适配位置

`tb21_acp/deepseek_agent.py` 启动共享 CLI。`tb21_acp/config.py` 生成 Agent 配置，`compose.acp.yaml` 提供容器挂载，`run-acp.py` 负责原题批跑。任务包的评测入口在 `task-packages/task_framework/evaluation_runner.py`。参考 SkillsBench 的 `benchmarks/skillsbench-v1.1/run_skillbench`。

## Verifier setup repair (2026-11-23)

- uv uses the writable cache/verifier-python management parent. The independent
  ACP interpreter continues to use runtime/ via read-only mounts.
- prepare-verifier.sh seeds complete managed Python installations into that
  writable parent before execution.
- Local task tests/test.sh setup sections source verifier-bootstrap.sh and stop
  on dependency preparation failure. All native Python tests, test commands and
  reward conditions are retained; setup failure leaves reward unset and writes
  verifier/setup-status.json.
- tb21_acp/verifier.py classifies actual CTRF test results before uvx exit codes,
  so failed tests are reported as test failures.
- rerun-verifier-fixed.txt selects the six setup-failed and five unstarted tasks.
- output/verifier-fixed-current-run.txt and output/verifier-fixed-current-log.txt
  identify the current run. Historical output stays in its original directory.

## Download configuration (2026-11-24)

config.acp.json holds the PyPI/APT mirror URLs, direct hosts and proxy endpoints.
The addresses that differ per machine are written as `${network.…}` placeholders
(container gateway, host and container proxies, Codex API base, model relay URL);
tb21_acp/config.py expands them from the machine settings in configs/machine.toml
(see configs/machine.example.toml for each item) and injects the same settings into
preparation, Compose, Agent and Verifier processes. PIP uses TUNA; uv keeps the
existing CPU wheel index and uses TUNA for general packages. TUNA hosts bypass the
proxy with NO_PROXY. TLS certificate checks remain enabled.

Before the ACP Agent starts, scripts/setup-container-sources.sh configures Debian
or Ubuntu APT repositories inside that task container. It supports both .list
and deb822 .sources while preserving release names and repository options.
APT also receives an explicit DIRECT rule for the TUNA mirror host.

Each run stages selected tasks under output/acp-<timestamp>/tasks using
hardlinks. scripts/prepare-tuna-sources.py replaces edited setup files with
new inodes and records the edits in download-settings.json. Native Python
tests and reward commands retain their original content.

The dedicated Docker engine's download relay is started by
`../../scripts/docker-local.sh start terminal-bench-2.1` from the machine settings:
the host side reaches `network.host_proxy`, the bridge side offers
`network.container_proxy` on the container gateway. Fill both in
configs/machine.toml first (`python3 tools/machine_config.py check` lists what is
missing); on a laptop that forwards the proxy on another port, put the forwarded
address in `network.host_proxy`. `download_proxy` and `host_download_proxy` in
config.acp.json already point at `network.container_proxy` and `network.host_proxy`.
Then validate:

    ../../.venvs/harbor/bin/python -B scripts/preflight.py --downloads-only --pull-check

Container and daemon requests for other hosts use `network.container_proxy`
through that relay. The upstream proxy is an existing server-side endpoint; its
availability depends on whoever provides that endpoint.

Validation logs are written under output/download-validation-<timestamp>/.
DeepSeek model requests go to the model relay at `network.model_relay_url` and use /v1/messages.

## Verifier dependency configuration (2026-11-24)

- uv extra indexes have higher priority: UV_EXTRA_INDEX_URL selects the CPU
  wheel repository, and UV_INDEX_URL selects TUNA for general packages.
- MTEB verifier setup exports UV_CONSTRAINT pointing to
  /opt/tb21/scripts/mteb-verifier-constraints.txt. It selects CPU torch 2.7.1,
  torchvision 0.22.1 and transformers 4.48.3, matching the task Dockerfile.
- For containers without /etc/ssl/certs/ca-certificates.crt, source setup
  temporarily uses TUNA HTTP to install ca-certificates with APT signatures
  enabled, then restores HTTPS.
- Debian Bullseye containers use the original image snapshot date
  20251020T000000Z from config.acp.json. Check-Valid-Until is disabled only
  for the historical snapshot source; Debian archive signatures remain enabled.
- Validate dependency setup in disposable containers built from each actual
  task image. Keep the original tests and reward commands for scoring.

## Network retry preparation

General uv packages use TUNA only. MTEB's constraint file references the two
fixed Python 3.13 CPU wheels in /opt/tb21-cache/cpu-wheels; preparation downloads
them from their explicit PyTorch URLs before running the verifier requirements.

scripts/validate-network-retry.py --tasks-file <list> checks each task's actual
image, refreshes CA certificates through signed TUNA HTTP repositories before
restoring HTTPS, and prepares the original uvx verifier requirements. Bullseye
snapshot indexes and deb files persist under cache/apt/bullseye-<date>/.

The script writes per-task logs and a .passed.tasks file beside the input list.
Submit that passed list to run-acp.sh --batch-size 1 --skip-pull. Tasks whose
preparation failed remain listed in the preflight result for the next retry.

For sequential retries, run-acp.sh --network-preflight --batch-size 1 checks
each task immediately before its model attempt. A preparation failure is saved
in batch status, and dispatch continues with the next task. The run's preflight/
directory retains the check output, and the host CA bundle is seeded into cache/.
