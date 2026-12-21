# Source this from the project launcher and the native WorkBuddy scripts.

# Machine settings (container gateway, proxies, Docker subnets) come from one
# local file and arrive here as MACHINE_* variables.
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/../scripts" && pwd -P)/machine-env.sh"

# Keep local model and Docker relay addresses out of the user's HTTP proxy.
# External downloads still use the configured proxy, while requests to the
# model relay ports and the host-side relay stay on the local network path.
# The list is computed by tools/machine_config.py from the machine settings:
# loopback, the container gateway, the bridge subnet and the address pool.
configure_opencode_eval_no_proxy() {
  local defaults existing
  defaults="$MACHINE_NO_PROXY"
  existing="${NO_PROXY:-}"
  if [[ -n "${no_proxy:-}" && "${no_proxy:-}" != "$existing" ]]; then
    existing="${existing:+$existing,}${no_proxy}"
  fi
  export NO_PROXY="$defaults${existing:+,$existing}"
  export no_proxy="$NO_PROXY"
}

configure_opencode_eval_no_proxy

load_opencode_eval_models() {
  local model_root model_exports
  model_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)" || return 1
  if [[ -f "$model_root/.env" ]]; then
    set -a
    source "$model_root/.env" || return 1
    set +a
  fi
  model_exports="$("$model_root/.venvs/control/bin/python" "$model_root/tools/llm_config.py" \
    "$model_root/envscaler/shared/llm.yaml")" || return 1
  eval "$model_exports"
  export OPENCODE_EVAL_ENV_LOADED=1
}

load_opencode_eval_models
