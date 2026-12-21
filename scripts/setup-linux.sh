#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd -P)"
cd "$root"

# Use separate native environments: WorkBuddy retains its own working runtime.
# Reuse an existing environment so interrupted downloads can resume from the cache.
[[ -x .venvs/control/bin/python ]] || uv venv --python 3.12 .venvs/control
uv pip install --python .venvs/control/bin/python -e .
# Install Harbor where each benchmark's launcher expects it.
for venv in benchmarks/{gdpval,terminal-bench-2.0,terminal-bench-2.1}/.venv benchmarks/livecodebench/.venv-harbor; do
  [[ -x "$venv/bin/python" ]] || uv venv --python 3.12 "$venv"
  uv pip install --python "$venv/bin/python" harbor==0.22.0
done
if [[ -d benchmarks/skillsbench-v1.1/skillsbench ]]; then
  skills=benchmarks/skillsbench-v1.1/skillsbench/.venv
  [[ -x "$skills/bin/python" ]] || uv venv --python 3.12 "$skills"
  uv pip install --python "$skills/bin/python" benchflow==0.6.3
fi
lcb_score=benchmarks/livecodebench/.venv-score
[[ -x "$lcb_score/bin/python" ]] || uv venv --python 3.12 "$lcb_score"
# Scoring uses the official evaluator, so local GPU generation packages are unnecessary.
uv pip install --python "$lcb_score/bin/python" datasets==3.6.0 numpy==2.2.6 \
  tqdm==4.67.1 pebble==5.1.1 requests==2.32.5 huggingface-hub==0.36.0
if [[ -d benchmarks/jobbench/upstream ]]; then
  revision="$(.venvs/control/bin/python -c 'import json; print(json.load(open("configs/sources.lock.json"))["jobbench"]["dataset_revision"])')"
  bash benchmarks/jobbench/upstream/harbor/setup.sh --revision "$revision"
fi
printf '%s\n' 'Native runtimes installed. Run bench.py doctor to inspect dataset and model prerequisites.'
