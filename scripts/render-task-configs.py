#!/usr/bin/env python3
"""Re-render our generated task TOMLs after updating the task template."""
import sys
from pathlib import Path

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/"src"))
from baseline.core import Suite, read_json
from baseline.prepare import write_task_config

suite = Suite(root)
for name, spec in suite.benchmarks.items():
    if spec.get("generated"):
        tasks = suite.task_root(name)
        manifest = tasks / "manifest.json"
        if manifest.is_file():
            for record in read_json(manifest)["tasks"]:
                write_task_config(tasks / record["task_id"], record["task_id"], record["source_id"])
