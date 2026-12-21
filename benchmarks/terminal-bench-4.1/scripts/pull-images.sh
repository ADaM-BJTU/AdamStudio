#!/usr/bin/env bash
set -eu

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd -P)"
DOCKER_HOST="unix://$root/runtime/docker/terminal-bench-4.1/socket/docker.sock"
MANIFEST="${1:-output/image-pull/manifest.txt}"
LOG="${2:-output/image-pull/pull.log}"
PULL_TIMEOUT="${TB41_PULL_TIMEOUT:-15m}"
# 补拉批次可以单独设置并发。
PULL_CONCURRENCY="${TB41_PULL_CONCURRENCY:-8}"
IMAGE_LOG_DIR="${TB41_PULL_IMAGE_LOG_DIR:-}"
mkdir -p "$(dirname "$LOG")"
if [[ -n "$IMAGE_LOG_DIR" ]]; then
  mkdir -p "$IMAGE_LOG_DIR"
fi
: > "$LOG"
BENCH="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
PYTHON="$BENCH/../../.venvs/harbor/bin/python"
export DOCKER_HOST LOG PULL_TIMEOUT IMAGE_LOG_DIR BENCH PYTHON

pull_one() {
  local image="$1" image_log="$LOG" attempt exit_code
  # 补拉时保留各镜像的独立日志，便于定位超时或仓库错误。
  if [[ -n "$IMAGE_LOG_DIR" ]]; then
    image_log="$IMAGE_LOG_DIR/${image##*/}.log"
  fi

  for attempt in 1 2 3; do
    printf '[%s] attempt=%s image=%s\n' "$(date -Is)" "$attempt" "$image" >> "$LOG"
    if timeout -k 30s "$PULL_TIMEOUT" "$PYTHON" "$BENCH/image_sources.py" "$image" >> "$image_log" 2>&1; then
      printf '[%s] success image=%s\n' "$(date -Is)" "$image" >> "$LOG"
      return 0
    else
      exit_code=$?
      printf '[%s] attempt_error=%d image=%s\n' "$(date -Is)" "$exit_code" "$image" >> "$LOG"
    fi
    if (( attempt < 3 )); then
      sleep "$((attempt * 5))"
    fi
  done
  printf '[%s] failed image=%s\n' "$(date -Is)" "$image" >> "$LOG"
  return 1
}

export -f pull_one
xargs -r -P "$PULL_CONCURRENCY" -I{} bash -c 'pull_one "$1"' _ {} < "$MANIFEST"
