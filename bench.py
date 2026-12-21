#!/usr/bin/env python3
"""Run directly from a checkout without installing the small orchestration package."""
import os
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root / "src"))
from baseline.cli import main

if __name__ == "__main__":
    # Use the same root environment when launched as a Python script.
    if not os.environ.get("OPENCODE_EVAL_ENV_LOADED"):
        os.execv("/bin/bash", ["bash", str(root / "bench.sh"), *sys.argv[1:]])
    main()
