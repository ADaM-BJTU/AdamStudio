"""给 AutomationBench 公开 30 题建基线分支 `<题号>-base` 并跑离线验收。

基线分支取默认参数（等价于 control 预设：两处状态不改、回执不拦截），验收调用统一环境接口的 acceptance：
结构校验通过后在 .venv-ab 里起一次模拟世界并跑探针（不调用模型）。

用法（在项目根目录）：
    env_studio/.venv/bin/python -B benchmarks/automationbench/scripts/create_baseline_branches.py
脚本幂等：已有且已验收的分支跳过；已有但未验收的补跑验收；不存在的新建。
最后在 stdout 打印一份 JSON 摘要：{"created": [...], "accepted": [...], "failed": [...]}。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from env_interface import api  # noqa: E402

BENCHMARK = "automationbench"


def main() -> int:
    tasks = api.list_tasks(BENCHMARK)
    existing = {row["branch_id"]: row for row in api.list_branches(BENCHMARK)}
    created: list[str] = []
    accepted: list[str] = []
    failed: list[dict] = []
    for row in tasks:
        task_id = row["task_id"]
        branch_id = f"{task_id}-base"
        if branch_id not in existing:
            api.materialize(BENCHMARK, task_id, preset="control", name="base")
            created.append(branch_id)
        if existing.get(branch_id, {}).get("accepted") is True:
            accepted.append(branch_id)
            continue
        report = api.acceptance(BENCHMARK, branch_id)
        if report.get("passed"):
            accepted.append(branch_id)
        else:
            failed.append({"branch_id": branch_id, "reason": report.get("reason")})
    print(json.dumps({"created": created, "accepted": accepted, "failed": failed}, ensure_ascii=False, indent=2))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
