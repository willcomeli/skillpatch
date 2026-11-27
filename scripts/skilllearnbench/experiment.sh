#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
exec "${SKILLLEARNBENCH_PYTHON:-.venvs/alfworld-smoke/bin/python}" -m scripts.skilllearnbench.experiment "$@"
