#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
python=${ALFWORLD_PYTHON:-.venvs/alfworld-smoke/bin/python}
if ! test -x "$python"; then
  echo "First create the Python 3.12 ALFWorld environment; set ALFWORLD_PYTHON if needed." >&2
  exit 2
fi
venv_bin=$(cd "$(dirname "$python")" && pwd)
export PATH="$venv_bin:$PATH"
git submodule update --init --depth 1 method/skillopt method/evoskill
"$python" -m pip install -r scripts/alfworld/requirements.txt
"$python" -m pip install --no-deps -e method/skillopt
for method in evoskill trace2skill skillopt no-skill skillaligner skillpatch; do
  "$python" -m scripts.alfworld.experiment check-method --method "$method"
done
