#!/usr/bin/env bash
# Continue frozen Stage 2 outputs through Stage 3 and the same test_normal split.
set -uo pipefail
project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
python_bin="${SKILLPATCH_PYTHON:-$project_root/.venvs/methods/bin/python}"
if (( $# < 1 )); then
  printf 'Usage: %s RUN_ROOT [--prepare-only] [--env-file PATH] [--test-manifest PATH]\n' "$0" >&2
  exit 2
fi
run_root="$(cd -- "$1" && pwd)" || exit 2
shift
env_file="$project_root/configs/appworld/appworld.env"
test_manifest="$project_root/configs/appworld/test_tasks.json"
prepare_only=false
while (( $# )); do
  case "$1" in
    --prepare-only) prepare_only=true; shift ;;
    --env-file) env_file="$2"; shift 2 ;;
    --test-manifest) test_manifest="$2"; shift 2 ;;
    *) printf 'Unknown argument: %s\n' "$1" >&2; exit 2 ;;
  esac
done
cd "$project_root" || exit 2
exec 9>"$run_root/.three-variants-evaluation.lock"
flock -n 9 || { printf 'A three-variant evaluation already owns this run.\n' >&2; exit 2; }
if [[ ! -f "$run_root/train/trajectory_manifest.json" || ! -f "$run_root/stage1/issues.json" ]]; then
  printf 'RUN_ROOT must contain frozen train trajectories and the shared Stage 1 index.\n' >&2
  exit 2
fi

run_variant() {
  local name="$1" port="$2" code
  local extra=() preview=()
  mkdir -p "$run_root/$name"
  if [[ "$name" != vanilla ]]; then
    if [[ ! -f "$run_root/$name/stage3/bundle_receipt.json" ]]; then
      if "$prepare_only"; then
        printf 'Complete Stage 3 for %s before previewing its final bundle.\n' "$name" >&2
        return 2
      fi
      "$python_bin" -Bu -m set_up.cli appworld evolve \
        --issues "$run_root/stage1/issues.json" --induction "$name" --stop-after stage3 \
        --evolution-env-file "$env_file" --workers 2 --output "$run_root/$name" \
        > "$run_root/$name/stage3.log" 2>&1
      code=$?
      printf '%s\n' "$code" > "$run_root/$name/stage3.exit_code"
      if (( code != 0 )); then return "$code"; fi
    fi
    extra=(--stage3-run "$run_root/$name/stage3")
  fi
  if "$prepare_only"; then preview=(--prepare-only); fi
  "$python_bin" -Bu -m set_up.cli appworld evaluate \
    --trajectory-manifest "$run_root/train/trajectory_manifest.json" \
    --test-manifest "$test_manifest" --env-file "$env_file" \
    --server-port-start "$port" --attempts 3 --output "$run_root/$name/evaluation" \
    "${extra[@]}" "${preview[@]}"
}

log_suffix=evaluation
if "$prepare_only"; then log_suffix=evaluation.preview; fi
for name in vanilla standard boundary-aware; do mkdir -p "$run_root/$name"; done
run_variant vanilla 24800 > "$run_root/vanilla/$log_suffix.log" 2>&1 &
vanilla_pid=$!
run_variant standard 25000 > "$run_root/standard/$log_suffix.log" 2>&1 &
standard_pid=$!
run_variant boundary-aware 25200 > "$run_root/boundary-aware/$log_suffix.log" 2>&1 &
boundary_pid=$!
wait "$vanilla_pid"; vanilla_code=$?
wait "$standard_pid"; standard_code=$?
wait "$boundary_pid"; boundary_code=$?
printf '%s\n' "$vanilla_code" > "$run_root/vanilla/$log_suffix.exit_code"
printf '%s\n' "$standard_code" > "$run_root/standard/$log_suffix.exit_code"
printf '%s\n' "$boundary_code" > "$run_root/boundary-aware/$log_suffix.exit_code"
compare_code=0
if ! "$prepare_only"; then
  "$python_bin" -Bu -m set_up.cli appworld compare \
    --vanilla "$run_root/vanilla/evaluation" --standard "$run_root/standard/evaluation" \
    --boundary-aware "$run_root/boundary-aware/evaluation" --output "$run_root/comparison.json" \
    > "$run_root/comparison.log" 2>&1
  compare_code=$?
fi
if (( vanilla_code == 0 && standard_code == 0 && boundary_code == 0 && compare_code == 0 )); then
  printf '0\n' > "$run_root/$log_suffix.exit_code"
  exit 0
fi
printf '2\n' > "$run_root/$log_suffix.exit_code"
exit 2
