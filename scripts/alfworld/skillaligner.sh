#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
python=${ALFWORLD_PYTHON:-.venvs/alfworld-smoke/bin/python}
exec "$python" -m scripts.alfworld.experiment run --methods skillaligner "$@"
