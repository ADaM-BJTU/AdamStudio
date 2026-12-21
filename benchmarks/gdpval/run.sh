#!/usr/bin/env bash
set -euo pipefail

# 使用 Harbor 运行本项目转换的 GDPval 任务，交付物另走外部评分。
benchmark="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
root="$(cd "$benchmark/../.." && pwd -P)"
source "$root/scripts/use-project-docker.sh"
use_benchmark_docker "gdpval" "$@"
source "$root/scripts/use-native-jobs-dir.sh"
set_native_jobs_dir "$benchmark/output/native" "$@"
export LITELLM_LOCAL_MODEL_COST_MAP="${LITELLM_LOCAL_MODEL_COST_MAP:-True}"
export OPENCODE_EVAL_HARBOR_PYTHON="$benchmark/.venv/bin/python"
cd "$root"
exec bash "$root/scripts/harbor-native.sh" run "${native_jobs_args[@]}" "$@"
