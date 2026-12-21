#!/usr/bin/env bash
set -euo pipefail
bench="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
root="$(cd "$bench/../.." && pwd -P)"
source "$root/scripts/use-project-docker.sh"
use_benchmark_docker swe-bench-pro-v2 "$@"
export PYTHONPATH="$bench:$bench/datasets/v2/tooling:$root/src:$root/benchmarks/workbuddy/src"
export LITELLM_LOCAL_MODEL_COST_MAP=True HARBOR_TELEMETRY=0
export OPENCODE_EVAL_HARBOR_PYTHON="$bench/.venv/bin/python"

# 统一入口生成补丁并复评；原生入口保留 Harbor 的 oracle、nop 等参数。
if [[ "${1:-}" == --generate ]]; then
  source "$root/envscaler/load-model-env.sh"
  docker image inspect alpine/socat:1.8.0.3 >/dev/null 2>&1 ||
    docker load -i "$root/runtime/images/download-relay.tar"
  exec "$OPENCODE_EVAL_HARBOR_PYTHON" "$bench/evaluate.py" "$@"
fi
source "$root/scripts/use-native-jobs-dir.sh"
set_native_jobs_dir "$bench/output/native" "$@"
exec bash "$root/scripts/harbor-native.sh" run "${native_jobs_args[@]}" "$@"
