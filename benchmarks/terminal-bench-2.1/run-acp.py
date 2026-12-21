#!/usr/bin/env python3
"""通过 Harbor ACP 运行 Terminal-Bench 原题。"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import tomllib

from tb21_acp.config import (
    BENCH, codex_agent_config, deepseek_agent_config, download_env, execution_env, load_settings,
)


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", action="append", default=[], help="Task name; repeatable")
    parser.add_argument("--tasks-file", type=Path, help="One task name per line")
    parser.add_argument("--all", action="store_true", help="Run every task in the local dataset")
    parser.add_argument("--agent", choices=("deepseek-harness", "codex-acp"),
                        default="deepseek-harness")
    parser.add_argument("--model", help="Model ID for the selected agent")
    parser.add_argument("--output-tokens", type=int,
                        help="Override the DeepSeek model output budget for this run")
    parser.add_argument("--batch-size", type=int, default=2)
    parser.add_argument("--workers", type=int, help="Maximum parallel Harbor trials per batch")
    parser.add_argument("--output", type=Path, help="Output directory")
    parser.add_argument("--skip-pull", action="store_true", help="Require cached task images")
    parser.add_argument("--network-preflight", action="store_true",
                        help="Prepare each task's dependencies before its model attempt")
    return parser.parse_args()


def task_selection(args):
    tasks = list(args.task)
    if args.tasks_file:
        tasks.extend(line.strip() for line in args.tasks_file.read_text().splitlines()
                     if line.strip() and not line.lstrip().startswith("#"))
    if args.all:
        tasks.extend(sorted(p.parent.name for p in (BENCH / "datasets/tasks").glob("*/task.toml")))
    tasks = list(dict.fromkeys(tasks))
    if not tasks:
        raise SystemExit("请传入 --task、--tasks-file 或 --all 选择题目。")
    for name in tasks:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
            raise SystemExit(f"非法任务名：{name}")
        if not (BENCH / "datasets/tasks" / name / "task.toml").is_file():
            raise SystemExit(f"题目不存在：{name}")
    return tasks


def render_compose(settings, run, *, deepseek=True, codex=False, host_agent=False):
    template = (BENCH / "compose.acp.yaml").read_text()
    values = {
        "DOWNLOAD_PROXY": settings["download_proxy"],
        "NO_PROXY": download_env(settings, container=True)["NO_PROXY"],
        "PYPI_INDEX": settings["pypi_index_url"],
        "UV_INDEX": settings["uv_index_url"],
        "APT_MIRROR": settings["apt_mirror"],
        "APT_SECURITY_MIRROR": settings["apt_security_mirror"],
        "UBUNTU_MIRROR": settings["ubuntu_mirror"],
        "BULLSEYE_SNAPSHOT": settings["bullseye_snapshot"],
        "BULLSEYE_SNAPSHOT_BASE": settings["bullseye_snapshot_base"],
        "ACP_PYTHON": settings["acp_python"],
        "UV_VERSION": settings["uv_version"],
        "OPENCODE_ROOT": settings["opencode_root"],
        "BUN_ROOT": str(Path(settings["bun"]).parent.parent),
        "RUNTIME_ROOT": str(BENCH / "runtime"),
        "BENCH_ROOT": str(BENCH),
        "UV": settings["uv"],
    }
    if host_agent:
        # Terminus-2 在宿主机运行，但会在题目容器中启动 tmux 和终端录制。
        tools = BENCH / "runtime/rrsi-terminal"
        python = Path(settings["uv_python"])
        for path in (tools / "bin/tmux", tools / "bin/asciinema", tools / "tmux",
                     tools / "lib/ld-linux-x86-64.so.2", python / "bin/python3"):
            if not path.is_file() or not os.access(path, os.X_OK):
                raise ValueError(f"缺少 RRSI 终端依赖：{path.name}，请检查运行环境并执行 scripts/prepare-rrsi-terminal.sh")
        mounts = [
            (tools, "/opt/rrsi-terminal-tools"),
            (python, "/opt/rrsi-python"),
            (tools / "bin/tmux", "/usr/local/bin/tmux"),
            (tools / "bin/asciinema", "/usr/local/bin/asciinema"),
        ]
        values["HARNESS_MOUNTS"] = "\n".join(
            f"      - {json.dumps(f'{source}:{target}:ro')}" for source, target in mounts
        )
    elif codex:
        # CLI 和 Node 由宿主机按原有路径只读挂载。
        codex_root = settings["codex"]["root"]
        node = settings["codex"]["node"]
        values["HARNESS_MOUNTS"] = (
            f"      - {json.dumps(f'{codex_root}:{codex_root}:ro')}\n"
            f"      - {json.dumps(f'{node}:/opt/tb21/node:ro')}"
        )
    elif deepseek:
        # Docker 引擎通过宿主机的绝对路径读取共享运行时。
        deepseek_root = settings["deepseek"]["root"]
        node = settings["deepseek"]["node"]
        values["HARNESS_MOUNTS"] = (
            f"      - {json.dumps(f'{deepseek_root}:{deepseek_root}:ro')}\n"
            f"      - {json.dumps(f'{node}:/opt/tb21/node:ro')}"
        )
    else:
        values["HARNESS_MOUNTS"] = (
            f'      - "{values["OPENCODE_ROOT"]}:{values["OPENCODE_ROOT"]}:ro"\n'
            f'      - "{values["BUN_ROOT"]}:{values["BUN_ROOT"]}:ro"'
        )
    for key, value in values.items():
        template = template.replace("__TB21_" + key + "__", value)
    if "__TB21_" in template:
        raise ValueError("Compose template has an unresolved path")
    path = run / "compose.acp.yaml"
    path.write_text(template)
    return path


def image_for(task):
    config = tomllib.loads((BENCH / "datasets/tasks" / task / "task.toml").read_text())
    return config["environment"]["docker_image"]


def pull_images(batch, run, settings, skip_pull):
    docker = settings["docker_bin"]
    env = execution_env(settings)
    for task in batch:
        image = image_for(task)
        present = subprocess.run([docker, "image", "inspect", image], env=env,
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL).returncode == 0
        if present:
            continue
        if skip_pull:
            raise RuntimeError(f"镜像未缓存：{image}")
        log = run / ("pull-" + task + ".log")
        for attempt in range(1, 4):
            # Retry image transport only; retain one model attempt per task.
            with log.open("a") as stream:
                stream.write(time.strftime("%Y-%m-%d %H:%M:%S ") +
                             f"pull attempt {attempt}/3: {image}\n")
                stream.flush()
                try:
                    result = subprocess.run([docker, "pull", image], env=env,
                                            stdout=stream, stderr=subprocess.STDOUT,
                                            timeout=1800)
                    code = result.returncode
                except subprocess.TimeoutExpired:
                    code = 124
                    stream.write("Image transport timed out after 1800 seconds\n")
            if code == 0:
                break
            if attempt == 3:
                raise RuntimeError(f"Image pull failed after 3 attempts: {task}; see {log}")
            print(f"Image transport failed for {task}; retrying in 15 seconds", flush=True)
            time.sleep(15)


# Reuse the same verifier classification in live and post-run summaries.
from tb21_acp.verifier import verifier_state


def load_trial(path, read_json):
    result = read_json(path)
    error = result.get("exception_info") or {}
    reward = (result.get("verifier_result") or {}).get("rewards") or {}
    return {
        "task": result.get("task_name", "").rsplit("/", 1)[-1],
        "trial": path.parent.name, "reward": reward.get("reward"),
        "exception_type": error.get("exception_type"),
        "exception_message": error.get("exception_message"),
        "verifier": verifier_state(path.parent),
    }


async def run_job(config):
    from harbor.job import Job
    from harbor.models.job.config import JobConfig
    job = await Job.create(JobConfig.model_validate(config))
    return await job.run()


def main():
    args = arguments()
    if args.batch_size < 1:
        raise SystemExit("--batch-size 必须大于 0")
    settings = load_settings()
    if args.workers is not None:
        if args.workers < 1:
            raise SystemExit("--workers 必须大于 0")
        settings["workers"] = args.workers
    use_codex = args.agent == "codex-acp"
    if use_codex:
        if args.output_tokens is not None:
            raise SystemExit("--output-tokens 用于 DeepSeek Harness。")
        codex = settings["codex"]
        model = args.model or codex["model"]
        output_tokens = None
        credential = codex["api_key_env"]
        agent = codex_agent_config(settings, model)
    else:
        model = args.model or settings["deepseek"]["models"][0]
        output_tokens = (settings["deepseek"]["output_tokens"] if args.output_tokens is None
                         else args.output_tokens)
        credential = settings["api_key_env"]
        agent = deepseek_agent_config(settings, model, output_tokens)
    tasks = task_selection(args)
    if not os.environ.get(credential):
        raise SystemExit(f"缺少模型凭据：{credential}")

    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    run = (args.output or BENCH / "output" / ("acp-" + stamp)).resolve()
    run.mkdir(parents=True, exist_ok=False)
    (run / "selected-tasks.json").write_text(json.dumps(tasks, indent=2) + "\n")
    # Follow SkillsBench: stage only selected tasks and retain the source changes.
    import importlib.util
    source_spec = importlib.util.spec_from_file_location(
        "tb21_tuna_sources", BENCH / "scripts/prepare-tuna-sources.py")
    source_module = importlib.util.module_from_spec(source_spec)
    source_spec.loader.exec_module(source_module)
    staged_tasks = run / "tasks"
    changed = source_module.prepare_tasks(BENCH / "datasets/tasks", staged_tasks, tasks, settings)
    (run / "download-settings.json").write_text(json.dumps({
        "host": download_env(settings), "container": download_env(settings, container=True),
        "task_source_changes": changed,
    }, indent=2, ensure_ascii=False) + "\n")
    (run / "run-settings.json").write_text(json.dumps({
        "harness": args.agent, "model": model,
        "workers": settings["workers"], "attempts": settings["attempts"],
        "acp_message_limit": settings["acp_message_limit"],
        "output_limit": output_tokens,
        "batch_size": args.batch_size, "verifier": "original Terminal-Bench tests",
    }, indent=2, ensure_ascii=False) + "\n")
    compose = render_compose(settings, run, codex=use_codex)
    if args.network_preflight:
        # Reuse the standalone check immediately before each task is submitted.
        import shutil
        check_spec = importlib.util.spec_from_file_location(
            "tb21_retry_preflight", BENCH / "scripts/validate-network-retry.py")
        checker = importlib.util.module_from_spec(check_spec)
        check_spec.loader.exec_module(checker)
        shutil.copyfile("/etc/ssl/certs/ca-certificates.crt", BENCH / "cache/ca-certificates.crt")
        preflight_output = run / "preflight"
        preflight_output.mkdir()

    from baseline.core import Suite, harbor_config, read_json
    suite = Suite(BENCH.parents[1])
    batches = [tasks[i:i + args.batch_size] for i in range(0, len(tasks), args.batch_size)]
    all_results = []
    print("run:", run, flush=True)
    for index, batch in enumerate(batches, 1):
        target = run / f"batch-{index:02d}"
        state = {"batch": index, "tasks": batch, "status": "failed", "errors": [], "results": []}
        try:
            pull_images(batch, run, settings, args.skip_pull)
            if args.network_preflight:
                state["preflight"] = [checker.check_task(task, settings, preflight_output)
                                      for task in batch]
                if any(item["status"] != "passed" for item in state["preflight"]):
                    raise RuntimeError("Dependency preflight failed; see preflight logs")
            config = harbor_config(suite, "terminal-bench-2.1", target, batch)
            # 显式并发覆盖直接传递给 Harbor，批大小仍负责分组。
            if args.workers is not None:
                config["n_concurrent_trials"] = min(settings["workers"], len(batch))
            kwargs = config["environment"]["kwargs"]
            kwargs["extra_docker_compose"] = kwargs.pop("extra_docker_compose_paths")
            config["datasets"][0]["path"] = str(staged_tasks)
            config["datasets"][0]["task_names"] = batch
            config["environment"]["kwargs"]["extra_docker_compose"] = [str(compose)]
            config["agents"] = [agent]
            shared = execution_env(settings)
            agent["env"].update({
                "BASH_ENV": "/opt/tb21/scripts/verifier-observer.sh",
                "TB21_STAGE": "agent",
                "TB21_SETUP_LOG": "/logs/agent/tb21-command-events.tsv",
            })
            config["verifier"] = {"env": {
                "BASH_ENV": "/opt/tb21/scripts/verifier-observer.sh",
                "TB21_STAGE": "verifier",
                "TB21_SETUP_LOG": "/logs/verifier/tb21-setup-events.tsv",
                "HTTP_PROXY": settings["download_proxy"],
                "HTTPS_PROXY": settings["download_proxy"],
                "http_proxy": settings["download_proxy"],
                "https_proxy": settings["download_proxy"],
                "ALL_PROXY": "", "all_proxy": "",
                "NO_PROXY": shared["NO_PROXY"], "no_proxy": shared["no_proxy"],
                "UV_CACHE_DIR": "/opt/tb21-cache/uv-cache",
                "UV_PYTHON_INSTALL_DIR": "/opt/tb21-cache/verifier-python",
            }}
            config["verifier"]["env"].update(download_env(settings, container=True))
            print(f"batch {index:02d}/{len(batches)} start: {', '.join(batch)}", flush=True)
            result = asyncio.run(run_job(config))
            state["harbor_stats"] = str(result.stats)
            records = list(target.glob("native/*/result.json"))
            present = set()
            for path in records:
                item = load_trial(path, read_json)
                state["results"].append(item)
                all_results.append(item)
                present.add(item["task"])
                if item["exception_type"]:
                    state["errors"].append(
                        f"{item['task']}: {item['exception_type']}"
                    )
                if item["verifier"]["command_failures"]:
                    state["errors"].append(
                        f"{item['task']}: verifier setup command failed"
                    )
                print(json.dumps(item, ensure_ascii=False), flush=True)
            missing = sorted(set(batch) - present)
            if missing:
                state["errors"].append("缺少结果：" + ", ".join(missing))
            if not state["errors"]:
                state["status"] = "completed"
        except Exception as exc:
            state["errors"].append(f"{type(exc).__name__}: {exc}")
            print(f"batch {index:02d} failed; continuing: {exc}", file=sys.stderr, flush=True)
        finally:
            state["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            (run / f"batch-{index:02d}-status.json").write_text(
                json.dumps(state, indent=2, ensure_ascii=False) + "\n"
            )
        print(f"batch {index:02d} status: {state['status']}", flush=True)

    summary = {
        "selected": len(tasks), "results": all_results,
        "passed": sum(item.get("reward") == 1 for item in all_results),
        "zero": sum(item.get("reward") == 0 for item in all_results),
        "missing_reward": sum(item.get("reward") is None for item in all_results),
    }
    (run / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    print("all batches dispatched:", run / "summary.json", flush=True)


if __name__ == "__main__":
    main()
