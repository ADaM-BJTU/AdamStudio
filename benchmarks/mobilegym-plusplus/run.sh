#!/usr/bin/env bash
set -euo pipefail

# 上游脚本在此版本中可用 Bash 执行。
benchmark="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
export PY="$benchmark/.venv/bin/python"
export PATH="$benchmark/runtime/node/bin:$PATH"
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$benchmark/runtime/chromium}"
export PLAYWRIGHT_HOST_PLATFORM_OVERRIDE="${PLAYWRIGHT_HOST_PLATFORM_OVERRIDE:-ubuntu22.04-x64}"
cd "$benchmark/upstream"
# 上游接收 --output-dir。为每次原生执行准备独立默认目录，用户可显式给出路径。
stamp="$(date -u +%Y%m%dT%H%M%S.%NZ)"
exec bash bench_env/benchmark/run.sh --output-dir "$benchmark/output/native/$stamp" "$@"
