#!/usr/bin/env python3
"""Print shell exports from the benchmark's shared download settings."""
from pathlib import Path
import shlex
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tb21_acp.config import download_env, load_settings

for key, value in download_env(load_settings()).items():
    print(f"export {key}={shlex.quote(value)}")
