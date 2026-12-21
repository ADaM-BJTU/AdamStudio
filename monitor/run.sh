#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

python=env_studio/.venv/bin/python
if [[ ! -x "$python" ]]; then
    echo "缺少运行环境：$python，请先运行 ./env_studio/run.sh 初始化 Python 依赖。" >&2
    exit 1
fi

port="${OBSERVATORY_PORT:-8788}"
host="${OBSERVATORY_HOST:-127.0.0.1}"
exec "$python" -B -m uvicorn monitor.server:app --host "$host" --port "$port" --timeout-graceful-shutdown 3
