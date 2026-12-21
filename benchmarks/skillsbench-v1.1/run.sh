#!/usr/bin/env bash
set -euo pipefail

# 在评测目录运行原生 BenchFlow，使用同目录的 SkillsBench 任务包。
benchmark="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
root="$(cd "$benchmark/../.." && pwd -P)"
source "$root/scripts/use-project-docker.sh"
use_benchmark_docker "skillsbench-v1.1" "$@"
source "$root/scripts/use-native-jobs-dir.sh"
set_native_jobs_dir "$benchmark/output/native" "$@"
export PYTHONPATH="$root/src${PYTHONPATH:+:$PYTHONPATH}"
cd "$benchmark"
exec "$benchmark/skillsbench/.venv/bin/python" -m baseline.native_cli skillsbench eval run "${native_jobs_args[@]}" "$@"
