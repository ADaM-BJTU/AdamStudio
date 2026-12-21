"""AutomationBench 的离线探针：在评测自己的虚拟环境里起一次模拟世界，不调用模型。

由 AutomationBenchTask.acceptance 以子进程运行：
    python -B -m env_interface.adapters.automationbench.probe <分支目录>

读取分支里的 prepared.json，初始化世界，检查题面与工具非空、grade() 可调用；I 预设还会按案例登记执行 probe_requests 并确认触发了事件。
结果以一行 JSON 写到 stdout，passed 为真时退出码 0，否则 1。
例：AB-28 的 I 预设分支探针输出 {"passed": true, "checks": {...}, "variant": "I", "events": 1, "responses": 2}。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys

from tools.records import read_json

from .environment import from_prepared


async def check(plan: dict) -> dict:
    session = await from_prepared(plan)
    checks = {
        "prompt": bool(session.prompt),
        "tools": bool(session.tools),
    }
    grade = session.grade()
    checks["grade"] = isinstance(grade.get("partial_credit"), float) and isinstance(grade.get("passed"), bool)
    outcome: dict = {"variant": plan.get("variant"), "checks": checks}
    if plan.get("variant") == "I":
        requests = plan["runtime"].get("probe_requests") or []
        responses = [session.call("api_fetch", item) for item in requests]
        checks["probe_requests"] = len(responses) == len(requests) and len(session.events) >= 1
        outcome["events"] = len(session.events)
        outcome["responses"] = len(responses)
    outcome["passed"] = all(checks.values())
    if not outcome["passed"]:
        outcome["reason"] = "探针检查未通过：" + ", ".join(name for name, value in checks.items() if not value)
    return outcome


def main(directory: Path) -> None:
    plan = read_json(directory / "prepared.json")
    outcome = asyncio.run(check(plan))
    print(json.dumps(outcome, ensure_ascii=False))
    raise SystemExit(0 if outcome["passed"] else 1)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
