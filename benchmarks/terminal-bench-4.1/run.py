"""用 Harbor 和所选 ACP Agent 运行一条 4.1 原题。"""
import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

from harbor.job import Job
from harbor.models.job.config import JobConfig
from harbor.models.task.config import TaskConfig, VerifierEnvironmentMode
from harbor.models.task.verifier_mode import resolve_task_verifier_mode
from tb21_acp.config import codex_agent_config, deepseek_agent_config, load_settings
from tools.machine_config import load_json


BENCH = Path(__file__).resolve().parent
PROJECT = BENCH.parents[1]
NETWORK_FAILURE = re.compile(
    r"failed to (download|pull)|temporary failure resolving|i/o timeout|"
    r"failed to fetch|TLS handshake timeout|connection (reset|timed out)|"
    r"context deadline exceeded|network is unreachable", re.I
)


def docker_compose(settings, run, harness, relay_socket=None, branch_edit=None):
    """只读挂载已有 ACP 运行时及 APT 源设置脚本。"""
    runtime = settings.get(harness, settings["deepseek"])
    tb21 = BENCH.parent / "terminal-bench-2.1"
    mounts = [
        (runtime["root"], runtime["root"]),
        (runtime["node"], "/opt/tb21/node"),
        (tb21 / "runtime", tb21 / "runtime"),
        (tb21 / "scripts", "/opt/tb21/scripts"),
    ]
    if branch_edit is not None:
        mounts.append((branch_edit, "/app/branch-edit.json"))
    if relay_socket is not None:
        mounts.extend([
            (PROJECT / "env_interface/adapters/terminal_bench/terminal_mcp.py",
             "/opt/tb21/terminal_mcp.py"),
            (relay_socket, "/opt/tb21-budget/relay.sock"),
        ])
    compose = {"services": {"main": {
        "volumes": [f"{source}:{target}:ro" for source, target in mounts],
    }}}
    path = run / "compose.acp.json"
    path.write_text(json.dumps(compose, indent=2) + "\n")
    return path


async def run_task(args, settings, task, run, mirror):
    run.mkdir(parents=True)
    if args.agent in ("deepseek-acp", "oracle"):
        return await run_job(args, settings, task, run, mirror)

    # 复用 2.1 的预算转发器和宿主机中继，每次运行使用独立的 socket。
    sys.path.insert(0, str(PROJECT))
    from env_interface.adapters.terminal_bench.codex_relay import CodexResponsesRelay

    codex = settings["codex"]
    with TemporaryDirectory(prefix="relay-", dir=BENCH / "output") as directory:
        relay_socket = Path(directory) / "responses.sock"
        relay = CodexResponsesRelay(
            relay_socket,
            api_key=os.environ[codex["api_key_env"]],
            base_url=codex["base_url"],
            proxy_url=settings["host_download_proxy"],
            event_log=run / "codex-relay.jsonl",
        ).start()
        try:
            return await run_job(args, settings, task, run, mirror, relay_socket)
        finally:
            relay.close()


async def run_job(args, settings, task, run, mirror, relay_socket=None):
    # 原题定义独立评分环境时，Harbor 按 task.toml 创建并执行它。
    download = dict(settings)
    proxy = settings["container_proxy"] if mirror else ""
    download["download_proxy"] = proxy
    if not mirror:
        download.update(
            pypi_index_url="https://pypi.org/simple",
            apt_mirror="http://deb.debian.org/debian",
            apt_security_mirror="http://deb.debian.org/debian-security",
            ubuntu_mirror="http://archive.ubuntu.com/ubuntu",
        )
    else:
        download["pypi_index_url"] = settings["pypi_mirror"]

    task_config = TaskConfig.model_validate_toml((task / "task.toml").read_text())
    if args.agent == "oracle":
        agent = {"name": "oracle", "model_name": "terminal-bench-reference-solution"}
        harness = "oracle"
    elif args.agent == "codex-acp":
        codex = settings["codex"]
        agent = codex_agent_config(
            download, args.model,
            context_window=args.context_window or codex["context_window"],
            reasoning_effort=args.reasoning_effort or codex["reasoning_effort"],
            package=False,
        )
        # 首轮模型请求就携带终端工具定义。
        codex_config = json.loads(agent["env"]["CODEX_CONFIG"])
        codex_config.setdefault("features", {})["mcp_lazy_stdio_startup"] = False
        if args.unbounded:
            # 无限预算运行移除上下文窗口和自动压缩字段，让网关按实际会话记录用量。
            codex_config.pop("model_context_window", None)
            codex_config.pop("model_auto_compact_token_limit", None)
            agent["kwargs"].pop("context_window", None)
        else:
            agent["kwargs"]["output_tokens"] = args.output_tokens or settings["output_tokens"]
        agent["env"]["CODEX_CONFIG"] = json.dumps(codex_config)
        harness = "codex"
    else:
        output_tokens = args.output_tokens or settings["output_tokens"]
        # 复用 2.1 DSH 启动适配，并在 4.1 任务进程内设置本轮预算。
        agent = deepseek_agent_config(download, args.model, min(output_tokens, 65536))
        agent["import_path"] = "deepseek_agent:BudgetedDeepSeekACP"
        agent["kwargs"].update({
            "output_tokens": output_tokens,
            "context_window": args.context_window or 262144,
            "reasoning_effort": args.reasoning_effort or "high",
        })
        harness = "deepseek"
    verifier_env = {key: value for key, value in agent.get("env", {}).items()
                    if key.lower().endswith("_proxy") or key in
                    ("PIP_INDEX_URL", "UV_INDEX_URL")}
    branch_edit = task / "branch-edit.json"
    verifier = {"env": verifier_env}
    mode = resolve_task_verifier_mode(task_config)
    if mode == VerifierEnvironmentMode.SEPARATE:
        verifier.update(
            import_path="verifier_logs:RootOwnedLogsVerifier",
            kwargs={"separate": True},
        )
    job = {
        "jobs_dir": str(run),
        "job_name": "native",
        "n_concurrent_trials": 1,
        "retry": {"max_retries": 0},
        "environment": {"type": "docker", "import_path": "image_sources:MirrorDockerEnvironment", "delete": True,
                        "extra_docker_compose": [str(docker_compose(download, run, harness, relay_socket,
                                                                  branch_edit if branch_edit.is_file() else None))]},
        "agents": [agent],
        "verifier": verifier,
        "tasks": [{"path": str(task)}],
    }
    # Job 日志由 Harbor 写入原生结果目录。
    result = await (await Job.create(JobConfig.model_validate(job))).run()
    return result


def connection_failed(run):
    """从完整异常日志识别下载失败，兼容评分结果 JSON 不完整的运行。"""
    for path in run.glob("native/*/exception.txt"):
        if NETWORK_FAILURE.search(path.read_text(errors="replace")):
            return True
    for path in run.glob("native/*/result.json"):
        try:
            trial = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if NETWORK_FAILURE.search(str(trial.get("exception_info") or {})):
            return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", required=True, help="官方原题 ID")
    parser.add_argument("--task-root", type=Path, default=BENCH / "datasets/tasks",
                        help="官方原题所在目录，默认使用已验收题库")
    parser.add_argument("--agent", choices=("deepseek-acp", "codex-acp", "oracle"),
                        default="deepseek-acp", help="选择题目容器内的 ACP Agent")
    parser.add_argument("--model")
    parser.add_argument("--context-window", type=int, help="会话上下文窗口")
    parser.add_argument("--output-tokens", type=int, help="单次回复输出上限")
    parser.add_argument("--reasoning-effort", choices=("low", "medium", "high", "xhigh"))
    parser.add_argument("--run-dir", type=Path, help="指定本次运行结果目录")
    parser.add_argument("--mirror", action="store_true", help="直接使用备用依赖源和代理")
    parser.add_argument("--unbounded", action="store_true", help="关闭上下文窗口和单次输出预算")
    args = parser.parse_args()
    task = args.task_root.resolve() / args.task
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", args.task) or not (task / "task.toml").is_file():
        parser.error(f"题库中找不到 {args.task}")
    settings = load_settings()
    # 本机设置在 config.acp.json 里写成 ${键}，由 tools/machine_config.py 展开。
    local = load_json(BENCH / "config.acp.json")
    settings.update({key: value for key, value in local.items() if key != "codex"})
    settings["codex"].update(local["codex"])
    settings["deepseek"]["base_url"] = local["base_url"]
    if args.agent == "codex-acp":
        codex = settings["codex"]
        args.model = args.model or codex["model"]
        if not os.environ.get(codex["api_key_env"]):
            parser.error(f"缺少模型凭据 {codex['api_key_env']}")
    elif args.agent == "deepseek-acp":
        args.model = args.model or local["model"]
        key = os.environ.get("TB41_API_KEY") or os.environ.get(settings["api_key_env"])
        if not key:
            parser.error("缺少模型凭据 TB41_API_KEY")
        os.environ[settings["api_key_env"]] = key
    else:
        args.model = "terminal-bench-reference-solution"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    run = args.run_dir.resolve() if args.run_dir else BENCH / "output" / f"acp-{stamp}-{args.task}"
    print(f"RUN_DIR={run}", flush=True)
    from run_results import collect_result

    active = run
    try:
        asyncio.run(run_task(args, settings, task, run, args.mirror))
        if not args.mirror and connection_failed(run):
            print("下载连接失败，使用备用依赖源和代理重试一次", flush=True)
            active = run / "mirror"
            asyncio.run(run_task(args, settings, task, active, True))
        status = collect_result(active)
    except Exception as error:
        status = {"status": "environment_failed", "error": str(error)}
    run.mkdir(parents=True, exist_ok=True)
    status["active_run_dir"] = str(active)
    (run / "run-status.json").write_text(json.dumps(status, indent=2) + "\n")
    print("RUN_STATUS=" + json.dumps(status), flush=True)
    if status["status"] != "scored":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
