"""Compile a baseline request into commands for each upstream runtime."""
import os
from pathlib import Path
from .core import harbor_config, opencode_config, agent_env, write_json


def make_plan(suite, name, run, tasks=None, skill_mode=None, split=None, max_steps=None, *, agent=None):
    # 统一入口只生成配置和命令，任务环境与评分交给各 benchmark 的 runner。
    spec = suite.benchmarks[name]
    run = Path(run).resolve()
    runner = spec["runner"]
    config_path = run / "native-config.json"
    cwd = suite.root
    entry = suite.root / "benchmarks" / spec.get("entry", name) / "run.sh"
    command = ["bash", str(entry)]
    plan = {"benchmark": name, "runner": runner, "run_dir": str(run),
            "score_protocol": spec["score"], "selected_task_ids": tasks,
            "config_files": {},
            "source": suite.sources.get(spec.get("source"), {})}
    if name == "swe-bench-pro-v2":
        from .swepro import configure
        return configure(suite, plan, entry, agent or "deepseek", split or "test")
    if runner == "workbuddy":
        # 包装器把选题写进一个原生 job (WorkBuddy scripts/run.sh 通过 job 名加载)。
        plan["model"] = {"model_id": os.environ["WB_SOLVER_MODEL_ID"],
                         "reasoning_effort": os.environ["WB_SOLVER_REASONING_EFFORT"],
                         "max_output_tokens": int(os.environ["WB_SOLVER_MAX_OUTPUT_TOKENS"])}
        if spec["subset"] == "web":
            plan["judge"] = {"model": os.environ["WB_JUDGE_MODEL_ID"],
                             "max_output_tokens": int(os.environ["WB_JUDGE_MAX_OUTPUT_TOKENS"]),
                             "reasoning_effort": os.environ["WB_JUDGE_REASONING_EFFORT"]}
        selection=run/'selected-tasks.json'
        plan['config_files'][str(selection)]=tasks or []
        command = [str(suite.python("control")), "-m", "baseline.workbuddy_runner"]
        arguments = [str(run), spec["subset"], str(suite.workbuddy), str(selection)]
    elif runner == "mobile":
        # OpenCode 的截图和动作接入在适配器完成，工作目录使用上游模拟器。
        from .mobile_opencode import model_profile
        plan["model"] = model_profile() | {"agent": "opencode",
                                          "opencode_version": suite.sources["runtimes"]["opencode"]}
        plan["config_files"][str(config_path)] = {
            "split": split or spec["split"], "max_steps": max_steps, "parallel": 1,
            "interaction": "gui_only" if name == "mobilegym-plusplus" else "screenshot",
            "judge": "state", "observation": "screenshot_and_action_history",
        }
        cwd = suite.source_root(name)
        command = [str(suite.python(name)), "-m", "baseline.mobile_runner"]
        arguments = [str(run)]
    elif runner == "benchflow":
        # 在 BenchFlow 所在的 Python 进程注册本地 OpenCode 和 provider，再进入原生评测。
        plan["model"] = suite.model
        mode = skill_mode or spec["skill_mode"]
        if mode not in ("no-skill", "with-skill"):
            raise ValueError("skill_mode must be no-skill or with-skill")
        config = {"tasks_dir": str(suite.task_root(name)), "jobs_dir": str(run / "native"),
                  "agent": "opencode", "model": "baseline/solver", "reasoning_effort": suite.model["variant"],
                  "environment": "docker", "concurrency": suite.model["workers"], "max_retries": 0,
                  "skill_mode": mode, "loop_strategy": "single-shot", "agent_env": agent_env(suite.model)}
        if tasks:
            config["include"] = tasks
        plan["skill_mode"] = mode
        plan["config_files"][str(config_path)] = config
        plan["config_files"][str(run / "opencode.json")] = opencode_config(suite.model)
        command = [str(suite.python(name)), "-m", "baseline.skills_runner"]
        arguments = [str(config_path), str(run / "opencode.json"), suite.model["opencode_version"]]
    else:
        plan["model"] = suite.model
        plan["config_files"][str(config_path)] = harbor_config(suite, name, run, tasks)
        arguments = ["--config", str(config_path), "-y"]
        if name == "livecodebench":
            # OpenCode 生成代码的实验使用 Harbor，官方 CLI 用于上游运行方式。
            command = [str(suite.python(name).with_name("harbor")), "run"]
        if runner == "jobbench":
            # 官方脚本负责 Main 选题、过滤器和原生 rubric 验证。
            plan["judge"] = suite.jobbench_judge
            arguments = ["--split", spec["split"], *arguments]
            for task in tasks or []:
                arguments += ["-i", task]
    if runner != "mobile":
        # The same benchmark ID selects the engine for native and unified runs.
        command = ["bash", str(suite.root / "scripts/with-benchmark-docker.sh"), name, *command]
    plan["commands"] = [{"argv": [*command, *arguments], "cwd": str(cwd)}]
    return plan


def save_plan(plan):
    run = Path(plan["run_dir"])
    # Each native job is isolated, and an earlier run is never overwritten.
    run.mkdir(parents=True, exist_ok=False)
    for path, contents in plan["config_files"].items():
        write_json(path, contents)
    write_json(run / "plan.json", plan)
