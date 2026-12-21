#!/usr/bin/env bash
set -euo pipefail

# tau2bench 的评测虚拟环境入口：设好 tau2 源码与数据路径后执行给定命令。
# 例：
#   ./run.sh -m env_interface.adapters.tau2bench.probe benchmarks/tau2bench/output/branches/TAU-A01-base
# 正式评测由评测中心经统一接口提交 worker，不以本脚本代替：
#   .venv-tau2/bin/python -B -m env_interface.adapters.tau2bench.worker <运行目录>
tau2="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
root="$(cd "$tau2/../.." && pwd -P)"

if [[ -f "$root/.env" ]]; then
    set -a
    # shellcheck disable=SC1091
    . "$root/.env"
    set +a
fi

export TAU2_DATA_DIR="$tau2/upstream/data"
export PYTHONPATH="$tau2/upstream/src${PYTHONPATH:+:$PYTHONPATH}"
export LITELLM_LOCAL_MODEL_COST_MAP=True
export LITELLM_TELEMETRY=False
export PYTHON_DOTENV_DISABLED=1
cd "$root"
exec "$tau2/.venv-tau2/bin/python" "$@"
