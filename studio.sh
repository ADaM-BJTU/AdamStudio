#!/usr/bin/env bash
# 从源码管理本机 Studio：setup 只准备依赖和本地配置，start 在前台运行，Ctrl+C 停止。
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
python=env_studio/.venv/bin/python
frontend=env_studio/frontend
runtime=harnesses/opencode

prereqs() {
    local cmd missing=0
    for cmd in git uv node npm rg; do
        if ! command -v "$cmd" >/dev/null; then
            printf '缺少 %s，见 DEPLOY.md。\n' "$cmd" >&2
            missing=1
        fi
    done
    (( missing == 0 )) || return 1
    node -e 'const [major,minor] = process.versions.node.split(".").map(Number); if (major < 22 || (major === 22 && minor < 12)) process.exit(1)' || {
        printf '请使用 Node.js 22.12 或更高版本。\n' >&2
        return 1
    }
}

init_config() {
    local source=$1 target=$2 legacy=${3:-} folder
    if [[ -e "$target" || -L "$target" ]]; then
        return 0
    fi
    if [[ -n "$legacy" && -f "$legacy" ]]; then
        # 配置文件搬过位置：旧位置上有本机填好的那份就搬过来，不用重填；旧目录空了就一路去掉。
        mv "$legacy" "$target"
        folder=$(dirname "$legacy")
        while [[ "$folder" != . && "$folder" != / ]]; do
            rmdir "$folder" 2>/dev/null || break
            folder=$(dirname "$folder")
        done
        printf '已把 %s 移到 %s\n' "$legacy" "$target"
        return 0
    fi
    (umask 077; cp -n "$source" "$target")
    printf '已生成 %s\n' "$target"
}

setup() {
    prereqs
    init_config .env.example .env
    init_config env_studio/opencode.example.json env_studio/opencode.json
    init_config configs/llm.example.yaml configs/llm.yaml envscaler/shared/llm.yaml
    init_config configs/machine.example.toml configs/machine.toml
    if [[ ! -x "$python" ]]; then
        uv venv --python 3.12 env_studio/.venv
    fi
    uv pip install --python "$python" -r env_studio/backend/requirements.lock
    # 二进制只装在项目内。手动放置的同版本运行时不覆盖。
    local target=../node_modules/@opencode/cli-linux-x64/bin/opencode
    if [[ ! -e "$runtime/bin/opencode" || $(readlink "$runtime/bin/opencode" || true) == "$target" ]]; then
        npm --prefix "$runtime" ci --ignore-scripts --prefer-offline --fetch-timeout=900000 --no-audit --no-fund
        mkdir -p "$runtime/bin"
        chmod +x "$runtime/bin/$target"
        if [[ ! -L "$runtime/bin/opencode" ]]; then
            ln -s "$target" "$runtime/bin/opencode"
        fi
    fi
    "$runtime/bin/opencode" --version
    npm --prefix "$frontend" ci --prefer-offline --include=dev --no-audit --no-fund
    npm --prefix "$frontend" run build
    printf '依赖与前端已就绪。运行 ./studio.sh doctor，按 DEPLOY.md 配置 Adam。\n'
}

case "${1:-help}" in
    setup) setup ;;
    doctor)
        prereqs
        [[ -x "$python" ]] || { printf '未安装 Studio，请先执行 ./studio.sh setup。\n' >&2; exit 1; }
        exec "$python" -B -m scripts.studio_doctor "${@:2}" ;;
    start)
        [[ -x "$python" && -s "$frontend/dist/index.html" && -s configs/llm.yaml ]] || {
            printf '请先执行 ./studio.sh setup。\n' >&2; exit 1;
        }
        args=()
        if [[ -f .env ]]; then args+=(--env-file .env); fi
        exec "$python" -B -m uvicorn env_studio.backend.main:app --host 127.0.0.1 --port "${STUDIO_PORT:-8765}" --timeout-graceful-shutdown 5 "${args[@]}" ;;
    -h|--help|help) printf '用法：./studio.sh setup | doctor [--assistant] | start\n' ;;
    *) printf '未知操作，请执行 ./studio.sh --help。\n' >&2; exit 2 ;;
esac
