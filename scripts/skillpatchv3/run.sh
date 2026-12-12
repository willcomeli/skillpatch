#!/usr/bin/env bash
set -uo pipefail
REPO=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$REPO"
RUN_ROOT=${1:?Usage: run.sh RUN_ROOT SW_TRAIN_MANIFEST AW_TRAIN_MANIFEST SW_TEST_MANIFEST}
SW_TRAIN=${2:?ScienceWorld training manifest required}
AW_TRAIN=${3:?AppWorld training manifest required}
SW_TEST=${4:?ScienceWorld test manifest required}
mkdir -p "$RUN_ROOT"
PY=.venvs/methods/bin/python
run_sw() {
  "$PY" -u -m method.skillpatchv3 scienceworld experiment \
    --trajectory-manifest "$SW_TRAIN" --test-manifest "$SW_TEST" --output "$RUN_ROOT/scienceworld" \
    > "$RUN_ROOT/scienceworld.log" 2>&1
  local rc=$?
  printf '%s\n' "$rc" > "$RUN_ROOT/scienceworld.exit_code"
  return "$rc"
}
run_aw() {
  "$PY" -u -m method.skillpatchv3 appworld experiment \
    --trajectory-manifest "$AW_TRAIN" --output "$RUN_ROOT/appworld" \
    > "$RUN_ROOT/appworld.log" 2>&1
  local rc=$?
  printf '%s\n' "$rc" > "$RUN_ROOT/appworld.exit_code"
  return "$rc"
}
run_sw & SW_PID=$!
run_aw & AW_PID=$!
SW_RC=0; AW_RC=0
wait "$SW_PID" || SW_RC=$?
wait "$AW_PID" || AW_RC=$?
if [[ "$SW_RC" == 0 && "$AW_RC" == 0 ]]; then
  printf '0\n' > "$RUN_ROOT/exit_code"
else
  printf '2\n' > "$RUN_ROOT/exit_code"
  exit 2
fi
