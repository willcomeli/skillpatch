#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
# Keep TextWorld/Fast Downward scratch files on disk, outside RAM-backed /tmp.
tmp_root=${ALFWORLD_TMPDIR:-"$PWD/../skillpatch-tmp/alfworld"}
mkdir -p -m 700 -- "$tmp_root"
tmp_root=$(cd "$tmp_root" && pwd -P)
export ALFWORLD_TMPDIR="$tmp_root" TMPDIR="$tmp_root" TMP="$tmp_root" TEMP="$tmp_root"
python=${ALFWORLD_PYTHON:-.venvs/alfworld-smoke/bin/python}
exec "$python" -m scripts.alfworld.experiment "$@"
