#!/usr/bin/env bash
set -euo pipefail
if [[ $# -lt 3 ]]; then
  echo "Usage: $0 {scienceworld|appworld} TRAIN_MANIFEST RUN_ROOT [prepare|evolve|evaluate|experiment]" >&2
  exit 2
fi
cd "$(dirname "$0")/../.."
exec .venvs/methods/bin/python -m set_up.cli "$1" skillpatchv4 "${4:-evolve}" \
  --trajectory-manifest "$2" --output "$3"
