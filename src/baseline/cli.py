"""Small orchestration CLI; native runners own task execution and scoring."""
import argparse
import datetime
import json
import os
import subprocess
from pathlib import Path
from .core import Suite, read_json, write_json, task_ids
from .plan import make_plan, save_plan
from .prepare import prepare_gdpval, prepare_lcb
from .export import export_run, summarize


def doctor(suite, name, agent=None):
    spec = suite.benchmarks[name]
    runner = spec["runner"]
    if runner == "mobile":
        from .mobile import doctor as mobile_doctor
        return mobile_doctor(suite, name)
    # Read the version from the same virtual environment the launcher uses.
    executable = suite.workbuddy / ".venv/bin/python" if runner == "workbuddy" else suite.python(name)
    package, expected_version = ("benchflow", "0.6.3") if runner == "benchflow" else ("harbor", "0.18.0" if runner == "workbuddy" else "0.22.0")
    installed_version = None
    if executable.is_file():
        try:
            check = subprocess.run([str(executable), "-c", "from importlib.metadata import version; print(version('" + package + "'))"], capture_output=True, text=True, timeout=15)
            if check.returncode == 0: installed_version = check.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        ids = task_ids(suite, name)
        error = None
    except (OSError, ValueError, KeyError) as exc:
        ids, error = [], str(exc)
    expected = spec.get("expected_tasks")
    missing = []
    if installed_version != expected_version: missing.append("runtime")
    if not ids: missing.append("tasks")
    if expected is not None and len(ids) != expected: missing.append("task_count")
    if name == "swe-bench-pro-v2":
        from .swepro import hard_ids, model_config, opencode_bins
        hard = hard_ids(suite)
        if len(set(hard)) != 51 or set(hard) - set(ids):
            missing.append("hard51")
        if agent in (None, "opencode"):
            missing.extend(str(path) for path in opencode_bins(suite) if not os.access(path, os.X_OK))
        for harness in ("deepseek", "codex", "opencode"):
            if agent and agent != harness:
                continue
            profile = model_config(suite, harness)
            if not os.environ.get(profile["api_key_env"]):
                missing.append(harness + ": " + profile["api_key_env"])
        keys = []
    elif runner == "workbuddy":
        keys = ["WB_SOLVER_MODEL_ID", "WB_SOLVER_URL", "WB_SOLVER_API_KEY",
                "WB_SOLVER_REASONING_EFFORT", "WB_SOLVER_MAX_OUTPUT_TOKENS"]
        if name == "workbuddy-web":
            keys += ["WB_JUDGE_MODEL_ID", "WB_JUDGE_URL", "WB_JUDGE_API_KEY",
                     "WB_JUDGE_REASONING_EFFORT", "WB_JUDGE_MAX_OUTPUT_TOKENS"]
    else:
        keys = ["BASELINE_MODEL_ID", "BASELINE_MODEL_BASE_URL", "BASELINE_MODEL_API_KEY",
                "BASELINE_MODEL_REASONING_EFFORT", "BASELINE_MODEL_MAX_OUTPUT_TOKENS",
                "BASELINE_MODEL_CONTEXT_TOKENS", "BASELINE_ATTEMPTS", "BASELINE_WORKERS"]
        if name == "jobbench":
            keys += ["JUDGE_MODEL", "JUDGE_API_BASE", "JUDGE_API_KEY", "JUDGE_REASONING_EFFORT"]
    missing.extend(key for key in keys if not os.environ.get(key))
    return {"benchmark": name, "task_count": len(ids), "expected_tasks": expected,
            "runtime_present": installed_version == expected_version, "runtime_version": installed_version,
            "missing": missing, "detail": error,
            "score_protocol": spec["score"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list")
    d = sub.add_parser("doctor"); d.add_argument("benchmark", nargs="?")
    for action in ("plan", "run"):
        p = sub.add_parser(action)
        p.add_argument("benchmark")
        p.add_argument("--task", action="append", default=[])
        p.add_argument("--skill-mode", choices=("no-skill", "with-skill"))
        p.add_argument("--split", choices=("train", "test", "hard51"))
        p.add_argument("--agent", choices=("deepseek", "codex", "opencode", "oracle", "nop"),
                       help="SWE-Bench Pro v2: WorkBuddy harness or reference check")
        p.add_argument("--max-steps", type=int, help="Override the mobile task step limit")
        p.add_argument("--run-dir", type=Path)
    p = sub.add_parser("prepare")
    p.add_argument("benchmark", choices=("gdpval", "livecodebench"))
    p.add_argument("--input", type=Path, required=True)
    e = sub.add_parser("export")
    e.add_argument("benchmark", choices=("gdpval", "livecodebench")); e.add_argument("run_dir", type=Path)
    s = sub.add_parser("summary"); s.add_argument("run_dir", type=Path)
    args = parser.parse_args(argv)
    suite = Suite(args.root)
    if args.action == "list":
        if all(os.environ.get(key) for key in ("JUDGE_MODEL", "JUDGE_REASONING_EFFORT", "JUDGE_API_BASE")):
            suite.benchmarks["jobbench"]["judge"] = suite.jobbench_judge
        print(json.dumps(suite.benchmarks, ensure_ascii=False, indent=2)); return
    if args.action == "doctor":
        names = [args.benchmark] if args.benchmark else list(suite.benchmarks)
        print(json.dumps([doctor(suite,n) for n in names], ensure_ascii=False, indent=2)); return
    if args.action == "prepare":
        prepare = prepare_gdpval if args.benchmark == "gdpval" else prepare_lcb
        count = prepare(args.input, suite.task_root(args.benchmark))
        print(json.dumps({"benchmark": args.benchmark, "prepared_tasks": count})); return
    if args.action == "summary":
        print(json.dumps(summarize(args.run_dir), ensure_ascii=False, indent=2)); return
    if args.action == "export":
        plan = read_json(args.run_dir/"plan.json")
        if plan["benchmark"] != args.benchmark: raise ValueError("Benchmark does not match the saved run")
        print(export_run(suite,args.benchmark,args.run_dir,plan["selected_task_ids"])); return
    if args.benchmark not in suite.benchmarks:
        parser.error("Unknown benchmark")
    spec = suite.benchmarks[args.benchmark]
    swe = args.benchmark == "swe-bench-pro-v2"
    if args.agent and not swe:
        parser.error("--agent requires swe-bench-pro-v2")
    if swe:
        from .swepro import hard_ids
        if args.split == "train":
            parser.error("SWE-Bench Pro v2 uses --split test or hard51")
        pool = hard_ids(suite) if args.split == "hard51" else task_ids(suite, args.benchmark)
        if set(args.task) - set(pool) or len(set(args.task)) != len(args.task):
            parser.error("Choose distinct task IDs from the selected SWE-Bench Pro v2 split")
        args.task = args.task or pool
    elif args.split and (args.benchmark != "mobilegym" or args.split == "hard51"):
        parser.error("Use --split train/test for MobileGym or --split hard51 for SWE-Bench Pro v2")
    if args.max_steps is not None and (spec["runner"] != "mobile" or args.max_steps < 1):
        parser.error("--max-steps requires a mobile benchmark and a positive integer")
    if spec["runner"] == "mobile" and args.task:
        if set(args.task) - set(task_ids(suite, args.benchmark, args.split)):
            parser.error("Requested task IDs are absent from the selected split")
        if len(args.task) != len(set(args.task)):
            parser.error("Supply each mobile task ID once")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    run = args.run_dir or suite.output_dir(args.benchmark) / stamp
    if args.action == "run":
        readiness = doctor(suite, args.benchmark, (args.agent or "deepseek") if swe else None)
        if readiness["missing"]:
            parser.error("Missing prerequisites: " + ", ".join(readiness["missing"]))
    plan = make_plan(suite,args.benchmark,run,args.task,args.skill_mode,args.split,args.max_steps,agent=args.agent)
    if args.action == "plan":
        if spec["runner"] == "mobile" and not args.task:
            plan["selected_task_ids"] = task_ids(suite, args.benchmark, args.split)
        print(json.dumps(plan, ensure_ascii=False, indent=2)); return
    ids = task_ids(suite,args.benchmark,args.split)
    available=ids
    if suite.benchmarks[args.benchmark]['runner']=='workbuddy':
        available=[p.parent.name for p in suite.task_root(args.benchmark).glob('*/task.toml')]
    if set(args.task)-set(available): parser.error("Requested task IDs are absent from the pinned dataset")
    plan["selected_task_ids"] = args.task or ids
    save_plan(plan)
    # 保存实际题单后启动指定原生入口，子进程从环境读取本次模型配置。
    for index, command in enumerate(plan["commands"]):
        with (run/f"runner-{index}.log").open("w", encoding="utf-8") as log:
            completed = subprocess.run(command["argv"], cwd=command["cwd"], env=suite.env(), stdout=log, stderr=subprocess.STDOUT)
        if completed.returncode:
            raise SystemExit(f"Native runner exited {completed.returncode}; inspect {run}")
    # A successful process is not a claim that every task passed its verifier.
    write_json(run/"execution-summary.json",summarize(run))
    print(str(run))
