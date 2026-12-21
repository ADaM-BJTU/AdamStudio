#!/usr/bin/env bash
set -euo pipefail

# 从 JobBench 根目录进入官方 evaluator，使用本评测的 Harbor 环境。
benchmark="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
root="$(cd "$benchmark/../.." && pwd -P)"
source "$root/scripts/use-project-docker.sh"
use_benchmark_docker "jobbench" "$@"
source "$root/scripts/use-native-jobs-dir.sh"
set_native_jobs_dir "$benchmark/output/native" "$@"
export OPENCODE_EVAL_HARBOR_PYTHON="$benchmark/upstream/harbor/.venv/bin/python"
export PYTHONPATH="$benchmark/upstream/harbor:$root/src${PYTHONPATH:+:$PYTHONPATH}"
cd "$benchmark/upstream"
exec "$OPENCODE_EVAL_HARBOR_PYTHON" -m baseline.native_cli jobbench "${native_jobs_args[@]}" "$@"
