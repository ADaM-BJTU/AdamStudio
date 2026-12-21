#!/usr/bin/env bash
set -euo pipefail

benchmark="$(cd "$(dirname "$BASH_SOURCE")/.." && pwd -P)"
root="$(cd "$benchmark/../.." && pwd -P)"

# Reuse the project's already installed uv; store verifier Python in this benchmark.
source "$root/envscaler/load-model-env.sh"
# Use the same TUNA/direct and server-proxy routes as Agent and Verifier.
eval "$("$root/.venvs/harbor/bin/python" -B "$benchmark/scripts/download-env.py")"
export UV_CACHE_DIR="$benchmark/cache/uv-host"
export UV_PYTHON_INSTALL_DIR="$benchmark/runtime/uv-python"
mkdir -p "$UV_CACHE_DIR" "$UV_PYTHON_INSTALL_DIR"

"$root/runtime/bin/uv" python install 3.13 \
  --install-dir "$UV_PYTHON_INSTALL_DIR" \
  --no-bin \
  --no-progress

python_bin="$(find "$UV_PYTHON_INSTALL_DIR" -path '*/bin/python3.13' -type f -print -quit)"
if [[ -z "$python_bin" ]]; then
  echo "uv did not install a Python 3.13 interpreter under $UV_PYTHON_INSTALL_DIR" >&2
  exit 1
fi
"$python_bin" --version

# Build an ACP interpreter inside this benchmark so nested Docker can mount it
# without depending on the shared opencode-eval Python tree.
acp_venv="$benchmark/runtime/acp-python"
if [[ ! -x "$acp_venv/bin/python" ]] || ! "$acp_venv/bin/python" -c 'import acp' >/dev/null 2>&1; then
  "$root/runtime/bin/uv" venv --python "$python_bin" "$acp_venv"
  "$root/runtime/bin/uv" pip install --python "$acp_venv/bin/python" \
    "agent-client-protocol==0.10.1"
fi
"$acp_venv/bin/python" -c 'import acp; print("ACP SDK", acp.__version__ if hasattr(acp, "__version__") else "0.10.1")'

# Seed uv's writable verifier management parent with complete installations.
# Keep ACP's source runtime read-only; only this verifier copy may be extended.
"$acp_venv/bin/python" - "$benchmark" <<'PY'
from pathlib import Path
import shutil
import sys

benchmark = Path(sys.argv[1])
source = benchmark / "runtime/uv-python"
target = benchmark / "cache/verifier-python"
target.mkdir(parents=True, exist_ok=True)
for install in source.glob("cpython-*"):
    if install.is_symlink() or not install.is_dir():
        continue
    destination = target / install.name
    if not destination.exists():
        shutil.copytree(install, destination, symlinks=True)
    print("Verifier Python ready:", destination)
(target / ".temp").mkdir(exist_ok=True)
PY
