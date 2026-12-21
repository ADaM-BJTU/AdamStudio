#!/usr/bin/env bash
# 从基线的 RRSI_CODING_TERMINAL_TOOLS 复制终端依赖，不引入评分资源或共享可写缓存。
set -euo pipefail
source=${1:?请传入 RRSI 离线终端工具目录}
runtime=$(cd "$(dirname "$0")/../runtime" && pwd)
target=$runtime/rrsi-terminal
if [[ -e "$target" ]]; then
    printf '已存在：%s\n' "$target" >&2
    exit 1
fi
stage=$(mktemp -d "$runtime/.rrsi-terminal.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
mkdir -p "$stage/asciinema_python" "$stage/bin"
cp -RL "$source"/{tmux,lib,terminfo} "$stage/"
cp -RL "$source/asciinema_python/asciinema" "$stage/asciinema_python/"
cp -L "$source/bin/tmux" "$stage/bin/tmux"
# 使用项目自带的 Python，不绑定基线机器的 Python 小版本。
sed 's|/opt/rrsi-python/bin/python3\.12|/opt/rrsi-python/bin/python3|g' "$source/bin/asciinema" > "$stage/bin/asciinema"
chmod 755 "$stage" "$stage/bin/asciinema"
test -x "$stage/bin/tmux" && test -x "$stage/tmux" && test -x "$stage/lib/ld-linux-x86-64.so.2" || exit 1
mv -T "$stage" "$target"
