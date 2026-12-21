#!/usr/bin/env python3
"""Summarize scores separately from agent and verifier setup failures."""
import argparse
import collections
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tb21_acp.verifier import verifier_state as inspect_verifier


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    rows = []
    for result_path in sorted(args.run.glob("batch-*/native/*/result.json")):
        text_result = re.sub(
            r'([:\[,]\s*)\[REDACTED\](?=\s*[,}\]])',
            r'\1null', result_path.read_text(),
        )
        result = json.loads(text_result, parse_constant=lambda _: None)
        exception = result.get("exception_info") or {}
        rewards = (result.get("verifier_result") or {}).get("rewards") or {}
        trial = result_path.parent
        state = inspect_verifier(trial)
        rows.append({
            "task": result.get("task_name", "").rsplit("/", 1)[-1],
            "reward": rewards.get("reward"),
            "agent_exception": exception.get("exception_type"),
            "verifier_state": state["status"],
            "tests_started": state["tests_started"],
            "setup_command_failures": state["command_failures"],
            "test_summary": state["test_summary"],
            "trial": str(trial),
        })
    counts = collections.Counter(row["reward"] for row in rows)
    verifier_counts = collections.Counter(row["verifier_state"] for row in rows)
    report = {
        "results": rows,
        "counts": {
            "total": len(rows), "passed": counts[1], "zero": counts[0],
            "missing_reward": counts[None], "verifier_states": dict(verifier_counts),
        },
    }
    path = args.run / "failure-analysis.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(report["counts"], indent=2, ensure_ascii=False))
    print(path)


if __name__ == "__main__":
    main()
