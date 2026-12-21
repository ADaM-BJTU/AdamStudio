#!/usr/bin/env bash
set -euo pipefail

# 用本评测的 Python、Node 和 Chromium 运行 MobileGym 原生 CLI。
benchmark="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
export PATH="$benchmark/runtime/node/bin:$PATH"
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$benchmark/runtime/chromium}"
export PLAYWRIGHT_HOST_PLATFORM_OVERRIDE="${PLAYWRIGHT_HOST_PLATFORM_OVERRIDE:-ubuntu22.04-x64}"
cd "$benchmark/upstream"
exec "$benchmark/.venv/bin/python" -m bench_env.run --runs-dir "$benchmark/output/native" "$@"
