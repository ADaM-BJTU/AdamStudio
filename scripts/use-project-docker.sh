# Keep the project Docker CLI available to both new launchers and maintenance commands.
export PATH="$root/runtime/bin:$PATH"
export DOCKER_HOST="${DOCKER_HOST:-unix://$root/runtime/docker/socket/docker.sock}"
export DOCKER_CONFIG="${DOCKER_CONFIG:-$root/runtime/docker}"

set_project_docker() {
  local scope="$1" directory
  directory="$root/runtime/docker${scope:+/$scope}"
  unset DOCKER_CONTEXT
  export DOCKER_HOST="unix://$directory/socket/docker.sock" DOCKER_CONFIG="$directory"
}

workbuddy_proxy_port() {
  case "$1" in
    workbuddy-code) echo 24756 ;;
    workbuddy-office) echo 24856 ;;
    workbuddy-web) echo 24956 ;;
    *) return 1 ;;
  esac
}

benchmark_docker_preview() {
  local arg
  for arg in "$@"; do
    case "$arg" in
      -h|--help|--dry-run|--print-config|--list|--version) return 0 ;;
    esac
  done
  return 1
}

use_benchmark_docker() {
  local scope="$1"
  shift
  [[ "$scope" =~ ^[a-z0-9][a-z0-9.-]*$ ]] || return 2
  set_project_docker "$scope"
  if benchmark_docker_preview "$@" || [[ "$scope" == workbuddy-* && "${DRY_RUN:-0}" == 1 ]]; then
    return 0
  fi
  # The unified command can enter a native launcher after starting this same engine.
  if [[ "${OPENCODE_EVAL_DOCKER_READY:-}" != "$DOCKER_HOST" ]] || ! docker info >/dev/null 2>&1; then
    "$root/scripts/docker-local.sh" start "$scope" >&2
    export OPENCODE_EVAL_DOCKER_READY="$DOCKER_HOST"
  fi
}

