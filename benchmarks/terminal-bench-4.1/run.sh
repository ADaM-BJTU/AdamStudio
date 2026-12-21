#!/usr/bin/env bash
set -euo pipefail

benchmark="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
root="$(cd "$benchmark/../.." && pwd -P)"
export PYTHONPATH="$root/benchmarks/terminal-bench-2.1${PYTHONPATH:+:$PYTHONPATH}"

# 只读取 4.1 私有凭据文件，避免影响其他 benchmark。
if [[ -f "$benchmark/.env.local" ]]; then
    set -a
    source "$benchmark/.env.local"
    set +a
fi

# 复用项目的评测专用 Docker 与已有 DeepSeek ACP 运行时。
source "$root/scripts/use-project-docker.sh"
use_benchmark_docker terminal-bench-4.1 "$@"
# 统一入口传入 Harbor 原生配置，单题 ACP 入口继续接收 --task。
if [[ "${1:-}" == "--config" ]]; then
    export OPENCODE_EVAL_HARBOR_PYTHON="$root/.venvs/harbor/bin/python"
    export LITELLM_LOCAL_MODEL_COST_MAP="${LITELLM_LOCAL_MODEL_COST_MAP:-True}"
    cd "$root"
    exec bash "$root/scripts/harbor-native.sh" run "$@"
fi
exec "$root/.venvs/harbor/bin/python" -B "$benchmark/run.py" "$@"
