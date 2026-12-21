#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
source "$root/scripts/use-project-docker.sh"
source "$root/scripts/machine-env.sh"
action="${1:-}"
scope="${2:-}"
case "$action" in
  start|load|relay|status|stop) ;;
  *) printf 'Usage: %s {start|load|relay|status|stop} [benchmark]\n' "$0" >&2; exit 2 ;;
esac
if [[ -n "$scope" ]]; then
  "$root/runtime/python/bin/python3.12" - "$root/configs/benchmarks.json" "$scope" <<'PY'
import json
import sys
from pathlib import Path

benchmarks = json.loads(Path(sys.argv[1]).read_text())
spec = benchmarks.get(sys.argv[2])
if not spec or spec["runner"] == "mobile":
    raise SystemExit(f"Unknown Docker benchmark: {sys.argv[2]}")
PY
fi
set_project_docker "$scope"
outer=(/usr/bin/docker -H unix:///var/run/docker.sock)
engine=(docker -H "$DOCKER_HOST")
# Scope Docker containers by the active project root so migrated benchmark
# runtimes never reuse a sibling checkout's engine state.
project_slug="$(basename "$root" | tr '[:upper:]_' '[:lower:]-')"
name="${project_slug}-docker${scope:+-$scope}"
relay_image=python:3.12-slim-bookworm
download_image=alpine/socat:1.8.0.3
download_dir="$DOCKER_CONFIG/download-relay"
# The engine's daemon.json is rendered from the machine settings (proxies, the
# no-proxy list, registry mirrors) into the path the engine container bind-mounts.
# It is rewritten in place, so an engine created earlier keeps seeing the file.
daemon_config="$root/configs/docker-daemon${scope:+-benchmark}.json"
render_daemon_config() {
  local kind="benchmark"
  [[ -n "$scope" ]] || kind="default"
  "$machine_settings_python" "$root/tools/machine_config.py" daemon-config "$kind" > "$daemon_config"
}

# Serialize lifecycle commands for one engine without locking other benchmarks.
if [[ "$action" != status ]]; then
  mkdir -p "$DOCKER_CONFIG"
  exec 9>"$DOCKER_CONFIG/lifecycle.lock"
  flock 9
fi

start_existing_relay() {
  local container="$1" network="$2"
  "${outer[@]}" container inspect "$container" >/dev/null 2>&1 || return 1
  # A running sandbox relay may still hold the previous engine's network namespace.
  if [[ "$network" != host && "$("${outer[@]}" inspect -f '{{.State.Running}}' "$container")" == true ]] &&
     [[ "$("${outer[@]}" exec "$container" readlink /proc/self/ns/net)" != "$("${outer[@]}" exec "$name" readlink /proc/self/ns/net)" ]]; then
    "${outer[@]}" restart "$container" >/dev/null || exit 1
  else
    "${outer[@]}" start "$container" >/dev/null || exit 1
  fi
}

start_download_relays() {
  local side container network listener destination address host_proxy_address container_proxy_port
  # The host relay forwards to the host proxy, the bridge relay offers the
  # container proxy on the engine gateway; both addresses are machine settings.
  # Without a host proxy there is nothing to relay.
  [[ -n "${MACHINE_HOST_PROXY:-}" ]] || return 0
  address="${MACHINE_HOST_PROXY#*://}"
  address="${address%%/*}"
  host_proxy_address="${address#*@}"
  container_proxy_port="${MACHINE_CONTAINER_PROXY##*:}"
  container_proxy_port="${container_proxy_port%%/*}"
  mkdir -p "$download_dir"
  "${outer[@]}" image inspect "$download_image" >/dev/null 2>&1 ||
    "${outer[@]}" load -i "$root/runtime/images/download-relay.tar"

  # The host relay reaches the existing loopback proxy. The bridge relay serves
  # the project engine and its containers from a private Unix socket.
  for side in host bridge; do
    container="$name-download-$side"
    if [[ "$side" == host ]]; then
      network=host
      listener=UNIX-LISTEN:/proxy/download.sock,fork,unlink-early,mode=0600
      destination="TCP4:$host_proxy_address"
    else
      network="container:$name"
      [[ -n "${MACHINE_CONTAINER_PROXY:-}" ]] || continue
      listener="TCP4-LISTEN:$container_proxy_port,bind=$MACHINE_CONTAINER_GATEWAY,reuseaddr,fork"
      destination=UNIX-CONNECT:/proxy/download.sock
    fi
    start_existing_relay "$container" "$network" && continue
    "${outer[@]}" run -d --pull never --restart unless-stopped --name "$container" \
      --user "$(id -u):$(id -g)" --network "$network" \
      --mount "type=bind,source=$download_dir,target=/proxy" \
      "$download_image" "$listener" "$destination" >/dev/null
  done

  # Docker injects this socket-specific profile into new builds and containers.
  "$root/runtime/python/bin/python3.12" - "$DOCKER_CONFIG/config.json" "$daemon_config" \
    "$DOCKER_HOST" "$root/runtime/docker/cli-plugins" <<'PY'
import json
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

client_path, daemon_path = map(Path, sys.argv[1:3])
daemon = json.loads(daemon_path.read_text())["proxies"]
client = json.loads(client_path.read_text()) if client_path.is_file() else {}
profiles = client.setdefault("proxies", {})
plugins = client.setdefault("cliPluginsExtraDirs", [])
profile = {client_key: daemon[daemon_key] for client_key, daemon_key in (
    ("httpProxy", "http-proxy"), ("httpsProxy", "https-proxy"), ("noProxy", "no-proxy"),
)}
if profiles.get(sys.argv[3]) != profile or sys.argv[4] not in plugins:
    profiles[sys.argv[3]] = profile
    if sys.argv[4] not in plugins:
        plugins.append(sys.argv[4])
    with NamedTemporaryFile(mode="w", dir=client_path.parent, delete=False) as staged:
        json.dump(client, staged, indent=2)
        staged.write("\n")
    Path(staged.name).replace(client_path)
PY
}

# 模型中继的 sandbox 一侧监听引擎网桥的地址，它是本机设置的容器网关。
# 创建容器时以 MODEL_RELAY_BIND 交给容器（见 scripts/model-relay.py）；脚本是挂进容器的，容器重启时会重新执行它，
# 所以记录的地址与当前设置不同的中继要先重建，否则重启后监听失败。
# 例：设置改过的中继容器里记着旧网关，下一次启动引擎时被删掉重建；没填容器网关时这里不重建任何容器。
stale_model_relay() {
  local container="$1" running netns engine_netns
  # 中继容器还没有时不算过期：下面照常创建一个新的。
  "${outer[@]}" container inspect "$container" >/dev/null 2>&1 || return 1
  [[ -n "${MACHINE_CONTAINER_GATEWAY:-}" ]] || return 1
  "${outer[@]}" inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$container" 2>/dev/null |
    grep -qx "MODEL_RELAY_BIND=$MACHINE_CONTAINER_GATEWAY" && return 1
  # 不在运行的中继直接重建。
  running="$("${outer[@]}" inspect -f '{{.State.Running}}' "$container" 2>/dev/null)"
  [[ "$running" == true ]] || return 0
  # 还在正常转发的中继先留着：它的进程沿用启动时的代码，重建会切断正在进行的模型请求；
  # 它还挂在旧的网络空间时下次启动就要重启，那时再重建。
  netns="$("${outer[@]}" exec "$container" readlink /proc/self/ns/net 2>/dev/null)"
  engine_netns="$("${outer[@]}" exec "$name" readlink /proc/self/ns/net 2>/dev/null)"
  [[ -n "$netns" && "$netns" == "$engine_netns" ]] && return 1
  return 0
}

start_model_relays() {
  local side relay_name network port
  local -a ports=() bind=()
  : "${MACHINE_CONTAINER_GATEWAY:?本机设置缺 network.container_gateway，见 configs/machine.toml}"
  mkdir -p "$DOCKER_CONFIG/relay"
  "${outer[@]}" image inspect "$relay_image" >/dev/null 2>&1 ||
    "${outer[@]}" load -i "$root/runtime/images/python-base.tar.gz"
  # 中继的端口：本机设置的模型中继端口，带用途启动时再加上各个上游网关的端口；旧的 WorkBuddy 网关（18681）不在其中。
  ports=("$MACHINE_MODEL_RELAY_PORT")
  if [[ -n "$scope" ]]; then
    ports+=(18817 18682 18797)
    if port="$(workbuddy_proxy_port "$scope")"; then ports+=("$port"); fi
  fi
  for side in host sandbox; do
    relay_name="$name-relay-$side"
    network=host
    bind=()
    [[ "$side" == host ]] || { network="container:$name"; bind=(-e "MODEL_RELAY_BIND=$MACHINE_CONTAINER_GATEWAY"); }
    if [[ "$side" == sandbox ]] && stale_model_relay "$relay_name"; then
      "${outer[@]}" rm -f "$relay_name" >/dev/null
    fi
    start_existing_relay "$relay_name" "$network" && continue
    "${outer[@]}" run -d --pull never --restart unless-stopped --name "$relay_name" \
      --user "$(id -u):$(id -g)" --network "$network" "${bind[@]}" \
      --mount "type=bind,source=$DOCKER_CONFIG/relay,target=/relay" \
      --mount "type=bind,source=$root/scripts/model-relay.py,target=/model-relay.py,readonly" \
      "$relay_image" python /model-relay.py "$side" "${ports[@]}" >/dev/null
  done
}

load_benchmark_images() {
  local version
  case "$scope" in
    workbuddy-*)
      version="$("$root/runtime/python/bin/python3.12" -c 'import json,sys; print(json.load(open(sys.argv[1]))["runtimes"]["opencode"])' "$root/configs/sources.lock.json")"
      "${engine[@]}" image inspect "workbuddy-bench/harness/opencode:$version" >/dev/null 2>&1 ||
        "${engine[@]}" load -i "$root/runtime/images/workbuddy-opencode.tar.gz"
      ;;
    livecodebench)
      "${engine[@]}" image inspect python:3.12-slim-bookworm >/dev/null 2>&1 ||
        "${engine[@]}" load -i "$root/runtime/images/python-base.tar.gz"
      ;;
  esac
}

case "$action" in
  start)
    if ! "${outer[@]}" container inspect "$name" >/dev/null 2>&1; then
      mkdir -p "$DOCKER_CONFIG/"{engine,containerd,socket}
      # A new engine needs its network layout and daemon config from the machine settings.
      : "${MACHINE_CONTAINER_GATEWAY:?本机设置缺 network.container_gateway，见 configs/machine.toml}"
      : "${MACHINE_DOCKER_BRIDGE:?本机设置缺 docker.bridge，见 configs/machine.toml}"
      : "${MACHINE_DOCKER_POOL:?本机设置缺 docker.address_pool，见 configs/machine.toml}"
      render_daemon_config
      "${outer[@]}" image inspect docker:29.9.3-dind >/dev/null 2>&1 ||
        "${outer[@]}" load -i "$root/runtime/images/docker-engine.tar"
      # The inner engine sees the same absolute project path as Harbor's host process.
      mounts=(
        --mount "type=bind,source=$root,target=$root"
      )
      "${outer[@]}" run -d --pull never --restart unless-stopped --privileged --name "$name" \
        "${mounts[@]}" \
        --mount "type=bind,source=$DOCKER_CONFIG/engine,target=/var/lib/docker" \
        --mount "type=bind,source=$DOCKER_CONFIG/containerd,target=/var/lib/containerd" \
        --mount "type=bind,source=$DOCKER_CONFIG/socket,target=/run/ocbench" \
        --mount "type=bind,source=$daemon_config,target=/etc/docker/daemon.json,readonly" \
        docker:29.9.3-dind --host=unix:///run/ocbench/docker.sock --group "$(id -g)" \
        --bip "$MACHINE_DOCKER_BRIDGE" --default-address-pool "base=$MACHINE_DOCKER_POOL,size=24" \
        --host-gateway-ip "$MACHINE_CONTAINER_GATEWAY" --feature containerd-snapshotter >/dev/null
    elif [[ "$("${outer[@]}" inspect --format '{{.State.Running}}' "$name")" != true ]]; then
      # An existing engine keeps its bridge layout; only the daemon file is refreshed,
      # and the daemon reads it the next time the container starts.
      render_daemon_config
      "${outer[@]}" start "$name" >/dev/null
    fi
    for ((i=0;i<30;i++)); do
      if "${engine[@]}" info >/dev/null 2>&1; then
        start_download_relays
        if [[ -n "$scope" ]]; then
          start_model_relays
          load_benchmark_images
        fi
        printf '%s\n' "Docker ready: $DOCKER_HOST"
        exit 0
      fi
      sleep 1
    done
    "${outer[@]}" logs --tail 20 "$name" >&2
    exit 1
    ;;
  load)
    if [[ -n "$scope" ]]; then
      load_benchmark_images
    else
      "${engine[@]}" load -i "$root/runtime/images/python-base.tar.gz"
      "${engine[@]}" load -i "$root/runtime/images/workbuddy-runtime.tar.gz"
      "${engine[@]}" load -i "$root/runtime/images/workbuddy-opencode.tar.gz"
    fi
    ;;
  relay) start_model_relays ;;
  status) "${engine[@]}" info --format 'Docker {{.ServerVersion}} · {{.DockerRootDir}}' ;;
  stop)
    for side in bridge host; do
      if "${outer[@]}" container inspect "$name-download-$side" >/dev/null 2>&1; then
        "${outer[@]}" stop "$name-download-$side" >/dev/null
      fi
    done
    for side in sandbox host; do
      if "${outer[@]}" container inspect "$name-relay-$side" >/dev/null 2>&1; then
        "${outer[@]}" stop "$name-relay-$side" >/dev/null
      fi
    done
    "${outer[@]}" stop "$name"
    ;;
esac
