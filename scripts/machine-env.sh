# Source this to get the machine settings as environment variables (MACHINE_*).
# 例：source "$root/scripts/machine-env.sh" 之后，容器网关在 "$MACHINE_CONTAINER_GATEWAY" 里。
# 每一项的含义见 configs/machine.example.toml；本机的值在 configs/machine.toml，不进 Git。
# 已经导出的 MACHINE_* 变量优先于配置文件，所以调用前临时改一项不用动文件。
# machine_settings_python 记下读设置用的解释器，要再调用 tools/machine_config.py 的脚本可以直接用它。
machine_settings_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"

load_machine_settings() {
  local python
  # 读取只用标准库，需要 Python 3.11 或更高版本：优先用项目的 control 环境，没有时用命令行里的 python3。
  for python in "$machine_settings_root/.venvs/control/bin/python" python3; do
    if command -v "$python" >/dev/null 2>&1 && "$python" -c 'import tomllib' >/dev/null 2>&1; then
      eval "$("$python" "$machine_settings_root/tools/machine_config.py" env)" || return 1
      machine_settings_python="$python"
      return 0
    fi
  done
  printf '本机设置读不了：%s 需要 Python 3.11 或更高版本\n' "$machine_settings_root/tools/machine_config.py" >&2
  return 1
}

machine_settings_python=""
load_machine_settings
