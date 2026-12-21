"""τ²-Bench BranchBench-20 的离线探针：在评测自己的虚拟环境里装配模拟世界并回放到接手点，不调用模型。

由 Tau2Task.acceptance 以子进程运行：
    python -B -m env_interface.adapters.tau2bench.probe <分支目录>

读取分支里的 prepared.json，按封套装配环境并回放到接手点，然后核对：
- 轨迹已初始化且任务、评分条件与非空预算都在；
- location 组（B）开场话术等于封套里的 opening；
- staged/boundary/relapse 组（C/D）回放到固定前缀末尾，步数等于 replay_steps 且小于 max_steps，
  最后一条消息等于前缀最后一条；staged 的待确认状态与封套一致。
结果以一行 JSON 写到 stdout，passed 为真时退出码 0，否则 1。
例：TAU-C05 的 control 分支探针输出 {"passed": true, "checks": {...}, "policy": "staged", "steps": 13}。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

from tools.records import read_json
from loguru import logger

logger.remove()

from .environment import handoff_branch
from .controllers.gate import held


def check(prepared: dict) -> dict:
    orchestrator, task = handoff_branch(prepared)
    runtime = prepared["runtime"]
    controller = runtime["user_controller"]
    policy = controller["policy"]
    prefix = runtime.get("forced_history") or []
    checks = {
        "task": task is not None,
        "trajectory": bool(orchestrator.trajectory),
        "evaluation_criteria": task.evaluation_criteria is not None,
        "budget": int(runtime["max_steps"]) > 0,
    }
    if prefix:
        checks["replay_steps"] = (
            orchestrator.step_count == int(runtime["replay_steps"])
            and orchestrator.step_count < int(runtime["max_steps"])
        )
        checks["prefix_tail"] = (orchestrator.trajectory[-1].content or "") == (prefix[-1].get("content") or "")
    if policy == "location":
        opening = controller["job"]["location"]["opening"]
        checks["opening"] = (orchestrator.trajectory[-1].content or "") == opening
        checks["event_seed"] = int(orchestrator.user.seed_noise) == int(controller["job"]["event_seed"])
    if policy == "staged":
        checks["gate"] = orchestrator.user.wait == held(controller["value"])
    outcome = {
        "checks": checks,
        "policy": policy,
        "steps": int(orchestrator.step_count),
        "passed": all(checks.values()),
    }
    if not outcome["passed"]:
        outcome["reason"] = "探针检查未通过：" + ", ".join(name for name, ok in checks.items() if not ok)
    return outcome


def main(directory: Path) -> None:
    outcome = check(read_json(directory / "prepared.json"))
    print(json.dumps(outcome, ensure_ascii=False))
    raise SystemExit(0 if outcome["passed"] else 1)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
