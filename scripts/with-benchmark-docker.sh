#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
source "$root/scripts/use-project-docker.sh"
use_benchmark_docker "$1"
shift
exec "$@"

