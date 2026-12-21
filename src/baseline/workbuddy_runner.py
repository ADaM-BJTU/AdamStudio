"""Run an isolated native WorkBuddy job with its own result directory."""
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path


def run(run_dir, subset, checkout, selection_path):
    root = Path(checkout)
    run_dir = Path(run_dir)
    # 以 WorkBuddy 自带的 Code / Office / Web 配置为模板，保留其任务和 verifier 设置。
    native_job = json.loads((root/"configs/jobs"/f"{subset}.yaml").read_text())
    harness_override = os.environ.get("WORKBUDDY_HARNESS", "").strip()
    if harness_override:
        native_job["harness"] = harness_override
    selected=json.loads(Path(selection_path).read_text())
    if selected:
        # Explicit subsets affect only this new job; the saved default list stays intact.
        native_job['task_selection']={'mode':'name','names':selected}
    native_job["jobs_dir"] = str(run_dir / "native")
    slug = "baseline-" + subset + "-" + uuid.uuid4().hex[:10]
    target = root / "configs/jobs" / f"{slug}.yaml"
    payload = json.dumps(native_job, indent=2) + "\n"
    # 原生脚本按文件名读取 job，正式结果目录也保留一份本次配置。
    (run_dir/"native-config.json").write_text(payload, encoding="utf-8")
    target.write_text(payload, encoding="utf-8")
    env = os.environ.copy()
    env["PATH"] = str(root/".venv/bin") + os.pathsep + env["PATH"]
    env["PYTHONPATH"] = str(root/"src")
    env.setdefault("PROXY_LOG_DIR", str(run_dir / "proxy-logs"))
    env.update(SHARED_PROXY="0", SHARDS="1", SHARD_CONCURRENCY="1")
    try:
        # 由 WorkBuddy 脚本启动自己的 Harbor 和 CompositeVerifier。
        subprocess.run(["bash", str(root/"run.sh"), "--job", slug], cwd=root, env=env, check=True)
    finally:
        target.unlink(missing_ok=True)


if __name__ == "__main__":
    run(*sys.argv[1:])
