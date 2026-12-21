"""把 WorkBuddy 的本地 Harness 和官方 SWE-Bench Pro v2 题包交给 Harbor。"""
import os
from pathlib import Path

import yaml

from .core import read_json

NAME = "swe-bench-pro-v2"


def hard_ids(suite):
    path = suite.task_root(NAME).parent / "hard51_ids.txt"
    return path.read_text().split() if path.is_file() else []


def opencode_bins(suite):
    directory = suite.workbuddy / "configs/harnesses/opencode/docker/v2"
    return [directory / name for name in ("opencode", "rg")]


def model_config(suite, agent):
    # Codex 使用 Sol High；DeepSeek 和 OpenCode 可按次覆盖 SWE-Bench 的默认模型。
    shared = yaml.safe_load((suite.root / "envscaler/shared/llm.yaml").read_text())
    profile = "gpt-6.2-sol-high" if agent == "codex" else (
        os.getenv("SWEBENCH_SOLVER_MODEL", "").strip() or shared["swebench_solver"]["default"]
    )
    return shared["models"][profile]


def configure(suite, plan, entry, agent, split):
    run = Path(plan["run_dir"])
    tasks = plan["selected_task_ids"]
    job = read_json(suite.workbuddy / "configs/jobs/code.yaml")
    common = {
        "jobs_dir": str(run), "n_attempts": 1,
        "n_concurrent_trials": job["orchestrator_override"]["n_concurrent_trials"],
        "datasets": [{"path": str(suite.task_root(NAME)), "task_names": tasks}],
        "environment": {"type": "docker", "delete": True},
    }
    plan.update(agent=agent, split=split)
    configs = plan["config_files"]
    native = run / "native-config.json"
    if agent in ("oracle", "nop"):
        # 官方正、负对照直接跑原生 verifier。
        scorer = {"name": agent}
        args = ["--config", str(native), "-y"]
    else:
        model = model_config(suite, agent)
        # DSH 优先读取本次运行的预算，计划和 Harbor 配置也记录同一组值。
        if agent == "deepseek":
            model["context_window"] = int(os.getenv("DSH_CONTEXT_WINDOW") or model["context_window"])
            model["max_tokens"] = int(os.getenv("DSH_MAX_TOKENS") or model["max_tokens"])
        plan["model"] = {k: model[k] for k in ("model", "reasoning_effort", "max_tokens", "context_window")}
        family = "deepseek-harness" if agent == "deepseek" else agent
        defaults = suite.workbuddy / "configs/harnesses" / family / "_defaults.yaml"
        harness = yaml.safe_load(defaults.read_text())["harness"]
        params = dict(harness["params"])
        env = {}
        if agent == "opencode":
            # 复用 WorkBuddy 的版本、工具权限和本地二进制，模型请求走本题的回环转发。
            version = suite.sources["runtimes"]["opencode"]
            preset = yaml.safe_load((defaults.parent / f"versions/{version}.yaml").read_text())["harness"]
            env = preset["env"]
            harness["bind_mounts"] = [
                {"source": str(path), "target": f"/usr/local/bin/{path.name}", "read_only": True}
                for path in opencode_bins(suite)
            ]
            params.update(preset["params"], OPENCODE_VARIANT=model["reasoning_effort"],
                          settings_preset=read_json(suite.workbuddy / preset["settings_file"]),
                          context_window=model["context_window"],
                          model_params={"max_output_tokens": model["max_tokens"]},
                          connection={"mode": "local_proxy", "proxy_url": "http://127.0.0.1:8317/v1"})
        elif agent == "codex":
            params.update(CODEX_AUTH_MODE="api_key", CODEX_REASONING_EFFORT=model["reasoning_effort"],
                          CODEX_BASE_URL="http://127.0.0.1:8317/v1", CODEX_MODEL=model["model"])
        else:
            params.update(DSH_MAX_TOKENS=model["max_tokens"], DSH_CONTEXT_WINDOW=model["context_window"],
                          DSH_REASONING_EFFORT=model["reasoning_effort"])
        generate = run / "generate-config.json"
        configs[str(generate)] = dict(common, job_name="generate", verifier={"disable": True},
            environment={"type": "docker", "delete": True,
                         "mounts": [dict(m, type="bind") for m in harness["bind_mounts"]],
                         "extra_docker_compose": [str(entry.parent / "model.yaml")]},
            agents=[{"import_path": "swe_agents:" + {"deepseek": "DeepSeek", "codex": "Codex",
                                                      "opencode": "OpenCode"}[agent],
                     "model_name": model["model"], "env": env, "kwargs": params}])
        # 复评容器只接收补丁，评分材料由官方 verifier 在复评阶段注入。
        scorer = {"import_path": "patch_replay:PatchReplayAgent", "model_name": "replay",
                  "kwargs": {"source_job": str(run / "generate")}}
        args = ["--generate", str(generate), "--config", str(native)]
    configs[str(native)] = dict(common, job_name="native", agents=[scorer])
    plan["commands"] = [{"argv": ["bash", str(entry), *args], "cwd": str(suite.root)}]
    return plan


def summarize_replay(ids, generated, replayed):
    # 用完整 instance_id 配对两个 Harbor 作业，汇总只计复评的 reward。
    rows = []
    for name in ids:
        source = generated.get(name)
        grade = replayed.get(name)
        row = {"task_id": name, "state": "execution_error", "rewards": None}
        if source:
            row["agent_path"] = str(source["root"] / "agent")
        if grade:
            row["path"] = str(grade["root"])
            row["rewards"] = (grade["result"].get("verifier_result") or {}).get("rewards")
        if source and grade and not (source["error"] or grade["error"]) and row["rewards"] is not None:
            patch = source["root"] / "agent/model.patch"
            replay = grade["root"] / "agent/replay.json"
            if patch.exists() and replay.exists():
                applied = read_json(replay)
                if not patch.stat().st_size or applied.get("apply_rc") == 0:
                    row["state"] = "graded"
        rows.append(row)
    graded = [row for row in rows if row["state"] == "graded"]
    return {"trial_count": len(rows), "graded": len(graded),
            "resolved": sum(row["rewards"].get("reward") == 1 for row in graded), "trials": rows}
