"""Terminal-Bench 任务包和运行目录。"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT.parent
PROJECT = BENCH.parents[1]
STORE = Path(os.environ.get("TB21_PACK_OUTPUT", BENCH / "output/task-packages"))
BRANCHES = Path(os.environ.get("TB21_PACK_BRANCHES", ROOT / "branches"))
