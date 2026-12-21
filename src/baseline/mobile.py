"""Read pinned mobile task lists and check the project-local runtime."""
import os
import subprocess

from .core import read_json
from .mobile_opencode import MODEL_ENV_KEYS


def task_ids(suite, name, split=None):
    root = suite.source_root(name)
    if name == "mobilegym":
        lines = (root / "bench_env/splits" / f"{split or 'test'}.txt").read_text(encoding="utf-8")
        return [line.strip() for line in lines.splitlines() if line.strip() and not line.startswith("#")]
    return [item["task_id"] for item in read_json(root / "bench_env/benchmark/official.json")["tasks"]]


def doctor(suite, name):
    spec = suite.benchmarks[name]
    source = suite.source_root(name)
    runtime = source.parent / "runtime"
    expected = spec["expected_tasks"]
    missing = []
    detail = None
    counts = {}
    try:
        if name == "mobilegym":
            counts["train"] = len(task_ids(suite, name, "train"))
        counts[spec["split"]] = len(task_ids(suite, name))
    except (OSError, ValueError, KeyError) as error:
        detail = str(error)
        missing.append("tasks")
    count = counts.get(spec["split"], 0)
    if count != expected or (name == "mobilegym" and counts.get("train") != 160):
        missing.append("task_count")
    checks = {
        "node": (runtime / "node/bin/node").is_file(),
        "opencode": (suite.root / "runtime/opencode/opencode").is_file(),
        "node_modules": (source / "node_modules/vite/bin/vite.js").is_file(),
        "dataset": (source / "mobilegym-data").is_dir(),
        "chromium": any((runtime / "chromium").glob("chromium_headless_shell-*")),
        "python": suite.python(name).is_file(),
    }
    if checks["python"]:
        module = "bench_env.run" if name == "mobilegym" else "bench_env.hybrid_benchmark.runner"
        proc = subprocess.run([str(suite.python(name)), "-c", f"import {module}"],
                              cwd=source, capture_output=True, text=True, timeout=20)
        checks["native_runner"] = proc.returncode == 0
        if proc.returncode:
            detail = proc.stderr.strip().splitlines()[-1]
    missing.extend(key for key, present in checks.items() if not present)
    missing.extend(key for key in MODEL_ENV_KEYS if not os.environ.get(key))
    return {"benchmark": name, "task_count": count, "expected_tasks": expected,
            "task_splits": counts, "runtime_present": all(checks.values()),
            "missing": missing, "detail": detail, "score_protocol": spec["score"]}
