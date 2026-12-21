#!/usr/bin/env bash
set -euo pipefail

bench="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
root="$(cd "$bench/../.." && pwd -P)"
harbor="$root/.venvs/harbor/bin/harbor"
dataset="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["terminal41"]["dataset"])' "$root/configs/sources.lock.json")"
stage="$bench/.download"
mkdir -p "$stage" "$bench/datasets"

# 复用已下载的任务，连接失败时继续尝试同一修订。
if [[ -n "${TB41_DOWNLOAD_PROXY:-}" ]]; then
    https_proxy="$TB41_DOWNLOAD_PROXY" HTTPS_PROXY="$TB41_DOWNLOAD_PROXY" \
      http_proxy="$TB41_DOWNLOAD_PROXY" HTTP_PROXY="$TB41_DOWNLOAD_PROXY" \
      "$harbor" download "$dataset" -o "$stage" || true
fi
if [[ ! -d "$bench/datasets/tasks" ]]; then
    env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u http_proxy -u https_proxy -u all_proxy \
      "$harbor" download "$dataset" -o "$stage"
    python3 - "$stage/terminal-bench" <<'PY'
from pathlib import Path
import sys
tasks = sorted(Path(sys.argv[1]).glob("*/task.toml"))
assert len(tasks) == 66, f"题目数为 {len(tasks)}，预期 66"
for task in tasks:
    assert all((task.parent / name).exists() for name in ("instruction.md", "environment", "tests"))
print(f"已核对 {len(tasks)} 道官方原题")
PY
    mv -T "$stage/terminal-bench" "$bench/datasets/tasks"
fi
