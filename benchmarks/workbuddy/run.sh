#!/usr/bin/env bash
set -euo pipefail

# WorkBuddy 从自己的 job 配置和 Python 环境启动。
workbuddy="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
root="$(cd "$workbuddy/../.." && pwd -P)"
source "$root/scripts/use-project-docker.sh"
# 容器网关来自本机设置（configs/machine.toml 的 network.container_gateway），导出成 MACHINE_CONTAINER_GATEWAY。
source "$root/scripts/machine-env.sh"
export PATH="$workbuddy/.venv/bin:$PATH"
cd "$workbuddy"

# 统一入口会创建临时 job，按实际题库选择 Code、Office 或 Web 的 Docker。
job=
for ((i=1; i < $#; i++)); do
  if [[ "${!i}" == --job ]]; then
    next=$((i + 1))
    job="${!next}"
  fi
done
job_config="$workbuddy/configs/jobs/$job.yaml"
if [[ -n "$job" && -f "$job_config" ]]; then
  scope="$("$workbuddy/.venv/bin/python" - "$job_config" <<'PY'
import re
import sys
from pathlib import Path
import yaml

dataset = yaml.safe_load(Path(sys.argv[1]).read_text()).get("dataset", "")
match = re.search(r"(?:^|/)wb-bench-(code|office|web)-v", str(dataset))
print("workbuddy-" + (match.group(1) if match else "code"))
PY
)"
  use_benchmark_docker "$scope" "$@"
  # 共享代理监听在引擎网桥上，题目容器经它出网；地址就是本机设置的容器网关。
  : "${MACHINE_CONTAINER_GATEWAY:?本机设置缺 network.container_gateway，见 configs/machine.toml}"
  export PROXY_HOST="${PROXY_HOST:-$MACHINE_CONTAINER_GATEWAY}" PROXY_PORT="$(workbuddy_proxy_port "$scope")"
  export PROXY_LOG_DIR="${PROXY_LOG_DIR:-$workbuddy/output/proxy-logs}"
  export SHARED_CONFIG="${SHARED_CONFIG:-$PROXY_LOG_DIR/$scope-shared-proxy.yaml}"

  # 仅锁定同一分集的本机代理端口，其余分集可同时运行。
  if ! benchmark_docker_preview "$@" && [[ "${DRY_RUN:-0}" != 1 ]]; then
    exec 8>"$DOCKER_CONFIG/workbuddy-job.lock"
    flock -n 8 || { echo "$scope already has a running job." >&2; exit 1; }
    if [[ "${SHARED_PROXY:-0}" != 1 ]] && fuser "$PROXY_PORT/tcp" >/dev/null 2>&1; then
      echo "$scope host proxy port $PROXY_PORT is already in use." >&2
      exit 1
    fi
  fi
fi
exec bash scripts/run.sh "$@"
