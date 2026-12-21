"""为一个运行里的每个试次建试次目录、写出效率指标（metrics.json）；协议、采集与计价在 tools/metrics.py。

tau2 把一次运行的全部试次写进同一个 results.json，没有逐试次的目录；
效率指标按试次目录工作（<试次目录>/metrics.json），所以 worker 在读回评分之后调用本模块，在原生输出旁边建目录：

    output/runs/<run_id>/native/
    ├── results.json                  原生输出：simulations[]，对话都在这里，不复制
    └── trials/
        └── TAU-C05-trial-0/          一个试次一个目录，名字是统一接口的试次标识
            ├── trial.json            指回 results.json 里这个试次的 simulation，并记下运行器、模型、得分和起止时间
            └── metrics.json           trial-metrics-v1：四项 token、工具调用、步骤、美元成本

tools/metrics.py 的 _collect_tau2 按 trial.json 找回 simulation，累加被测 Agent 每条回复带的用量；
python3 -B -m tools.metrics verify <试次目录> 对一个试次做验收。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from tools.metrics import TrialMetrics, record_trial
from tools.records import write_json

from . import results as native_results
from .service import HARNESS


def record_trials(run_dir: Path, record: dict[str, Any], rows: list[dict[str, Any]]) -> list[TrialMetrics]:
    """为一个运行里已读回的每个试次写出 trial.json 和 metrics.json，返回它们的效率指标（顺序同 rows）。"""
    path = native_results.results_path(run_dir / "native")
    if path is None:
        return []
    sources = native_results.simulation_sources(path)
    written: list[TrialMetrics] = []
    for source, index, simulation in sources:
        trial_index = simulation.get("trial")
        name = native_results.trial_name(record["task_id"], index if trial_index is None else int(trial_index))
        row = next((item for item in rows if item.get("trial") == name), None)
        if row is None:
            continue
        trial_dir = path.parent / "trials" / name
        write_json(trial_dir / "trial.json", {
            "runner": HARNESS,
            "model": record["config"]["model"],
            "results": os.path.relpath(source, trial_dir),
            "simulation": simulation.get("id"),
            "index": index,
            "trial": name,
            "task_id": record["task_id"],
            "reward": row.get("reward"),
            "error": row.get("error"),
            "started_at": row.get("started_at"),
            "finished_at": row.get("finished_at"),
        })
        written.append(record_trial(trial_dir, harness=HARNESS, model=record["config"]["model"]))
    return written
