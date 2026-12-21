#!/usr/bin/env bash
set -euo pipefail

# Manage the project-owned role gateway. The gateway reads its route and
# upstream settings from envscaler/shared/llm.yaml.
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
pid_file="$root/cache/opencode-eval-gateway.pid"
log_file="$root/cache/opencode-eval-gateway.log"
python_bin="${PYTHON_BIN:-$root/.venvs/control/bin/python}"

health_ok() {
  curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:18817/health" >/dev/null 2>&1
}

case "${1:-}" in
  start)
    mkdir -p "$root/cache"
    if health_ok; then
      echo "OpenCode project gateway already running on :18817"
      exit 0
    fi
    nohup "$python_bin" "$root/scripts/model-gateway.py" \
      >>"$log_file" 2>&1 &
    echo $! >"$pid_file"
    for _ in $(seq 1 20); do
      health_ok && { echo "OpenCode project gateway started on :18817"; exit 0; }
      sleep 0.5
    done
    echo "Gateway did not become healthy. Check $log_file" >&2
    exit 1
    ;;
  stop)
    if [[ -f "$pid_file" ]] && kill -0 "$(cat "$pid_file")" 2>/dev/null; then
      kill "$(cat "$pid_file")"
      rm -f "$pid_file"
      echo "OpenCode project gateway stopped"
    else
      rm -f "$pid_file"
      echo "OpenCode project gateway is not running"
    fi
    ;;
  status)
    if health_ok; then
      echo "OpenCode project gateway is healthy"
      curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:18817/health"
    else
      echo "OpenCode project gateway is not responding"
      exit 1
    fi
    ;;
  *)
    echo "Usage: $0 {start|stop|status}" >&2
    exit 1
    ;;
esac

