#!/usr/bin/env bash
set -euo pipefail

usage() {
  printf 'Usage: scripts/appworld/preflight.sh OUTPUT\n'
  printf 'Prepare train, ordinary SkillPatch and Vanilla test plans without model calls.\n'
}

if [[ "${1:-}" == --help || "${1:-}" == -h ]]; then
  usage
  exit 0
fi
if [[ $# -ne 1 ]]; then
  usage >&2
  exit 2
fi

project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
python_bin="${SKILLPATCH_PYTHON:-$project_root/.venvs/methods/bin/python}"
case "$1" in
  /*) output="$1" ;;
  *) output="$PWD/$1" ;;
esac
if [[ -e "$output" || -L "$output" ]]; then
  printf 'Use a new preflight output directory: %s\n' "$output" >&2
  exit 2
fi
cd "$project_root"

"$python_bin" -Bu -m set_up.cli appworld collect \
  --config configs/appworld/execution.full.toml \
  --env-file configs/appworld/appworld.env \
  --limit 3 --prepare-only --output "$output/collection"

"$python_bin" -Bu -m set_up.cli appworld experiment \
  --config configs/appworld/execution.full.toml \
  --env-file configs/appworld/appworld.env \
  --optimizer-config configs/appworld/optimizer.toml \
  --methods skillpatch --prepare-only --output "$output/standard"

"$python_bin" -Bu -m set_up.cli prepare \
  --config configs/appworld/execution.full.toml \
  --env-file configs/appworld/appworld.env \
  --task-manifest configs/appworld/test_tasks.json \
  --output "$output/vanilla-test"

printf 'AppWorld preflight passed. Full Boundary-Aware batch evaluation still needs the interfaces in scripts/appworld/THREE_VARIANTS.md.\n'
