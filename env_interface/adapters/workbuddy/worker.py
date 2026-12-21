"""WorkBuddy 评测的后台子进程：真正去跑原生 Harbor 作业，并把最终状态、评分和对照结果写回运行记录 run.json。

WorkBuddyService.run() 提交一个分支时启动本模块（python -B -m env_interface.adapters.workbuddy.worker <运行目录> <分支目录>）：
非 dry_run 用 submit() 把它放到后台，dry_run 则同步等它结束。
命令行只有这两个位置参数：运行目录里有 create_run() 写好的 run.json，分支目录里要有 branch_manifest.json。
运行记录的终态，以及下面这些字段，都由本进程写入：

    run.json
      status                              queued → running → completed | planned（dry_run）| error
      profile                             实际使用的模型配置，由 results.trial_profile 算出
      comparison                          与原题基线试次的对照，只在 config 里有 base_trial 时出现
      reward、tests_passed、tests_total   原生运行器给出的分数
      native                              原生运行器的完整结果（RunResult 转成的字典）
      error                               失败原因

真正执行的是原生包的 runner.run_branch：它读作业模板 configs/jobs/<subset>.yaml，把数据集换成这个分支的微数据集，
  再调用 benchmarks/workbuddy/run.sh。
上游是 core.runs.submit；下游是 workbuddy_bench.env_harness 的 run_branch 和 BranchHandle，以及 results.py。
"""
from __future__ import annotations

from contextlib import redirect_stdout
from dataclasses import asdict
import json
from pathlib import Path
import sys

from ...core.runs import finish
from .results import compare_trials, trial_profile
from .service import BENCH_DIR, ensure_workbuddy_src
from tools.records import read_json, write_json


def main(run_dir: Path, branch_dir: Path) -> None:
    """子进程入口：把 run.json 标成 running，调用原生 run_branch 跑完这个分支，再把结果写回 run.json。

    步骤：
    1. 读运行目录里的 run.json，status 改成 running 并落盘；
    2. 读分支的 branch_manifest.json。
       它记录的 content_id 必须等于提交时写进 run.json 的 content_id，否则抛 ValueError：分支在排队期间被 update 重建过，现在跑的就不是当初提交的那一版；
    3. 调用 run_branch(handle, harness, dry_run, output_dir=运行目录, repo_root)。
       试次的输出落在运行目录的 native/ 下；
    4. 试次留下了 result.json 时，把 trial_profile 的结果写进 record["profile"]；config 里有 base_trial、且本次没有异常时，
         再把 compare_trials 的结果写进 record["comparison"]；
    5. finish() 写终态：dry_run 是 planned，正常结束是 completed，
         原生运行器报告了异常是 error（此时 record["error"] 是异常名；有 base_trial 时 comparison 直接记 execution_error）。
    从第 2 步起，任何一步抛出的异常都会先把 run.json 写成 error 再重新抛出，调用方轮询 status 时不会一直看到 running。
    例：output/env_interface/run-20261203T072217-e9eb5ce4 是一次失败的 dry_run，status 是 error，error 里是原生启动器以非零状态退出的信息。
    """
    ensure_workbuddy_src(BENCH_DIR)
    from workbuddy_bench.env_harness.runner import run_branch
    from workbuddy_bench.env_harness.schema import BranchHandle

    record = read_json(run_dir / "run.json")
    config = record.get("config") or {}
    record["status"] = "running"
    write_json(run_dir / "run.json", record)

    try:
        manifest_path = branch_dir / "branch_manifest.json"
        manifest = read_json(manifest_path)
        # 排队期间分支可能被 update 重建，content_id 可能随之改变。
        # 对不上就拒绝执行，免得用新分支跑旧提交。
        if record.get("content_id") != manifest["content_id"]:
            raise ValueError("分支在排队期间已重建，请按当前版本重新提交")
        task_id = manifest["parent_task_id"]
        task_dir = Path(manifest["branch_dataset_tasks_dir"]) / task_id
        handle = BranchHandle(
            branch_id=branch_dir.name,
            task_id=task_id,
            subset=manifest["subset"],
            branch_dir=branch_dir,
            task_dir=task_dir,
            manifest_path=manifest_path,
            manifest=manifest,
        )
        with redirect_stdout(sys.stderr):
            result = run_branch(
                handle,
                harness=config.get("harness"),
                dry_run=bool(config.get("dry_run", False)),
                output_dir=run_dir,
                repo_root=BENCH_DIR,
            )
        # RunResult 是带 Path 字段的 dataclass；先转成可以 JSON 序列化的字典，作为 run.json 的 native 字段。
        native = json.loads(json.dumps(asdict(result), default=str))
        # 试次留下了 result.json，才能算出实际使用的模型配置。
        if result.trial_dir and (result.trial_dir / "result.json").is_file():
            trial = read_json(result.trial_dir / "result.json")
            record["profile"] = trial_profile(result.trial_dir, trial)
            if config.get("base_trial") and not result.exception:
                record["comparison"] = compare_trials(
                    result.trial_dir, Path(config["base_trial"]), manifest, profile=record["profile"]
                )
        # dry_run 只解析作业清单、不产生试次，所以终态是 planned 而不是 completed。
        status = "planned" if config.get("dry_run") else "completed"
        if result.exception:
            status = "error"
            record["error"] = result.exception
            if config.get("base_trial"):
                record["comparison"] = {"state": "execution_error"}
        finish(
            run_dir,
            record,
            status,
            benchmark="workbuddy",
            subset=handle.subset,
            task_id=handle.task_id,
            reward=native.get("reward"),
            tests_passed=native.get("tests_passed"),
            tests_total=native.get("tests_total"),
            native=native,
        )
    except Exception as exc:
        finish(run_dir, record, "error", error=str(exc))
        raise


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
