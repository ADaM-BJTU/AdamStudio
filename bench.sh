#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$root"
# Load the shared model profiles and private API keys before planning a job.
source "$root/envscaler/load-model-env.sh"
exec "$root/.venvs/control/bin/python" "$root/bench.py" "$@"
