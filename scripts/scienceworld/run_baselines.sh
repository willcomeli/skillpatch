#!/usr/bin/env bash
# Run the two baseline methods concurrently; all task scores are resumable.
set -uo pipefail
if (( $# < 2 )); then
  echo 'Usage: run_baselines.sh RUN_ROOT ORIGINAL_STAGE1_PLAN [ORIGINAL_EVALUATION] [BOUNDARY_EVALUATION]' >&2
  exit 2
fi
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo" || exit 2
python="${SKILLPATCH_PYTHON:-$repo/.venvs/methods/bin/python}"
run_root="$1"
source_plan="$2"
reference="${3:-}"
boundary="${4:-}"
common=(--output "$run_root" --source-plan "$source_plan")
if [[ -n "$reference" ]]; then common+=(--reference-evaluation "$reference"); fi
"$python" -m set_up.cli scienceworld baselines --method trace2skill "${common[@]}" --prepare-only || exit $?
pids=()
for method in skillopt trace2skill; do
  (
    "$python" -u -m set_up.cli scienceworld baselines --method "$method" "${common[@]}" >"$run_root/$method.log" 2>&1
    code=$?
    printf '%s\n' "$code" >"$run_root/$method.exit_code"
    exit "$code"
  ) &
  pids+=("$!")
done
code=0
for pid in "${pids[@]}"; do wait "$pid" || code=2; done
if (( code == 0 )) && [[ -n "$reference" ]]; then
  compare=(--vanilla "$reference" --standard "$reference"
           --skillopt "$run_root/skillopt/evaluation" --trace2skill "$run_root/trace2skill/evaluation"
           --output "$run_root/comparison.json")
  if [[ -n "$boundary" ]]; then compare+=(--boundary-aware "$boundary"); fi
  "$python" -m set_up.cli scienceworld compare "${compare[@]}" || code=2
fi
printf '%s\n' "$code" >"$run_root/exit_code"
exit "$code"
