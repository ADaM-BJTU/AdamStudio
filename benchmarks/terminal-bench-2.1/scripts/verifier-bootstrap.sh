# Source during verifier setup, before the original task tests are executed.
# uv and a managed Python are preinstalled by prepare-verifier.sh.
export UV_CACHE_DIR=/opt/tb21-cache/uv-cache
export UV_PYTHON_INSTALL_DIR=/opt/tb21-cache/verifier-python
export PATH="/opt/tb21/bin:/usr/local/bin:$PATH"
command -v uv >/dev/null
command -v uvx >/dev/null
mkdir -p "$UV_PYTHON_INSTALL_DIR/.temp"
test -w "$UV_PYTHON_INSTALL_DIR/.temp"
uv python find --managed-python --no-python-downloads 3.13 >/dev/null
