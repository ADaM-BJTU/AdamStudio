#!/usr/bin/env bash
set -euo pipefail

# 用上游 runner 生成与评分，原生的 output 和 cache 目录放在本评测的 output 内。
benchmark="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
python="$benchmark/.venv/bin/python"
export PYTHONPATH="$benchmark/upstream${PYTHONPATH:+:$PYTHONPATH}"
case "${1:-}" in
  -h|--help)
    cd "$benchmark/upstream"
    exec "$python" -m lcb_runner.runner.main "$@"
    ;;
esac
mkdir -p "$benchmark/output/native"
cd "$benchmark/output/native"
# 上游按工作目录读取 few-shot prompt。运行目录链接到项目内的原始源码。
[[ -e lcb_runner ]] || ln -s "$benchmark/upstream/lcb_runner" lcb_runner
exec "$python" -m lcb_runner.runner.main "$@"
