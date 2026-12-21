#!/usr/bin/env bash
# 兼容原先的一步启动命令；日常重启用 ./studio.sh start，不重复安装依赖。
set -euo pipefail
cd "$(dirname "$0")/.."
./studio.sh setup
exec ./studio.sh start
