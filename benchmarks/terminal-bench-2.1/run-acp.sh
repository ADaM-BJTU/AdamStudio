#!/usr/bin/env bash
set -eo pipefail

benchmark="$(cd "$(dirname "$BASH_SOURCE")" && pwd -P)"
root="$(cd "$benchmark/../.." && pwd -P)"

# Reuse shared model credentials and the project's Docker endpoint.
source "$root/envscaler/load-model-env.sh"
if printenv TB21_API_KEY >/dev/null; then
  export CLI_PROXY_API_KEY="$(printenv TB21_API_KEY)"
else
  export CLI_PROXY_API_KEY="$(printenv BENCH_MODEL_API_KEY)"
fi
export PYTHONPATH="$benchmark:$root/src:$PYTHONPATH"
export OPENCODE_EVAL_HARBOR_PYTHON="$root/.venvs/harbor/bin/python"

source "$root/scripts/use-project-docker.sh"
use_benchmark_docker "terminal-bench-2.1" "$@"

cd "$benchmark"
exec "$OPENCODE_EVAL_HARBOR_PYTHON" run-acp.py "$@"
