#!/usr/bin/env bash
set -euo pipefail

# Each caller provides its own Harbor Python environment.
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
export PYTHONPATH="$root/src${PYTHONPATH:+:$PYTHONPATH}"
exec "${OPENCODE_EVAL_HARBOR_PYTHON:?}" -m baseline.native_cli harbor "$@"

