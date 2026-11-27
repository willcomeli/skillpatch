#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export PATH="$PWD/.venvs/alfworld-smoke/bin:$PATH"
kind=${1:-}; if [ "$#" -gt 0 ]; then shift; fi
case "$kind" in
 alfworld) exec bash scripts/alfworld/experiment.sh "$@" ;;
 skilllearnbench) exec bash scripts/skilllearnbench/experiment.sh "$@" ;;
 *) echo 'Usage: bash scripts/local-experiments.sh {alfworld|skilllearnbench} [original experiment arguments]' >&2; exit 2 ;;
esac
