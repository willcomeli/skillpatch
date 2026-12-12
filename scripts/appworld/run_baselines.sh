#!/usr/bin/env bash
# Optimize two baselines once, freeze selected Skills, then test without test feedback.
set -euo pipefail
project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
python_bin="${SKILLPATCH_PYTHON:-$project_root/.venvs/methods/bin/python}"
run_root="${1:?Usage: run_baselines.sh RUN_ROOT TRAJECTORY_MANIFEST [ENV_FILE] [REFERENCE_ROOT]}"
manifest="${2:?Supply the completed frozen train trajectory_manifest.json}"
env_file="${3:-$project_root/configs/appworld/appworld.env}"
reference="${4:-}"
cd "$project_root"
mkdir -p "$run_root"
run_root="$(cd "$run_root" && pwd)"
exec 9>"$run_root/.baselines.lock"
flock -n 9 || { echo "This baseline workflow is already running."; exit 2; }

optimizer_pid=""
if [[ ! -f "$run_root/optimization/result.json" ]]; then
    (
        set +e
        "$python_bin" -m set_up.cli appworld experiment --methods skillopt trace2skill \
            --trajectory-manifest "$manifest" --env-file "$env_file" \
            --optimizer-config "$project_root/configs/appworld/optimizer.toml" \
            --output "$run_root/optimization" >"$run_root/optimization.log" 2>&1
        optimize_status=$?
        printf '%s\n' "$optimize_status" >"$run_root/optimization.exit_code"
        exit "$optimize_status"
    ) &
    optimizer_pid=$!
fi

wait_for_method() {
    local method="$1" status
    echo "Waiting for $method optimization."
    while true; do
        status="$("$python_bin" - "$run_root" "$method" <<'CHECK'
from pathlib import Path
import json,sys
root,method=Path(sys.argv[1]),sys.argv[2]
def read(path):
    return json.loads(path.read_text()) if path.exists() else {}
top=read(root/"optimization/result.json")
item=read(root/"optimization"/method/"result.json")
recorded=top.get("methods",{}).get(method,{})
if item.get("status")==recorded.get("status")=="completed":
    print("completed")
elif item.get("status") in {"failed","cancelled","incomplete"} or top.get("status") in {"failed","cancelled","completed","incomplete"}:
    print("failed")
elif (root/"optimization.exit_code").exists():
    print("failed")
else:
    print("pending")
CHECK
)"
        if [[ "$status" == "completed" ]]; then return 0; fi
        if [[ "$status" == "failed" ]]; then
            echo "$method optimization did not complete; preserve its archive."
            return 2
        fi
        sleep 30
    done
}

evaluate_one() {
    local method="$1" port="$2" status
    mkdir -p "$run_root/$method"
    set +e
    wait_for_method "$method"
    status=$?
    if [[ "$status" != "0" ]]; then
        printf '%s\n' "$status" >"$run_root/$method/evaluation.exit_code"
        return "$status"
    fi
    echo "$method optimization completed; freezing the Skill and starting test."
    "$python_bin" -m set_up.cli baselines export-skill \
        --experiment "$run_root/optimization" --method "$method" \
        --trajectory-manifest "$manifest" --output "$run_root/$method/final" \
        >"$run_root/$method/export.log" 2>&1
    status=$?
    if [[ "$status" == "0" ]]; then
        "$python_bin" -m set_up.cli appworld evaluate \
            --trajectory-manifest "$manifest" --baseline-run "$run_root/$method/final" \
            --test-manifest "$project_root/configs/appworld/test_tasks.json" \
            --env-file "$env_file" --server-port-start "$port" --attempts 3 \
            --output "$run_root/$method/evaluation" >"$run_root/$method/evaluation.log" 2>&1
        status=$?
    fi
    printf '%s\n' "$status" >"$run_root/$method/evaluation.exit_code"
    return "$status"
}

evaluate_one skillopt 25800 & skillopt_pid=$!
evaluate_one trace2skill 26000 & trace_pid=$!
set +e
wait "$skillopt_pid"; skillopt_status=$?
wait "$trace_pid"; trace_status=$?
set -e
if [[ -n "$optimizer_pid" ]]; then
    set +e
    wait "$optimizer_pid"
    optimize_status=$?
    set -e
fi
if [[ "$skillopt_status" != "0" || "$trace_status" != "0" ]]; then
    printf '2\n' >"$run_root/evaluation.exit_code"
    echo "At least one baseline is incomplete; preserve existing valid scores and inspect its log."
    exit 2
fi

compare_args=(appworld compare --skillopt "$run_root/skillopt/evaluation"
              --trace2skill "$run_root/trace2skill/evaluation"
              --output "$run_root/comparison.json")
if [[ -n "$reference" ]]; then
    compare_args+=(--vanilla "$reference/vanilla/evaluation"
                   --standard "$reference/standard/evaluation"
                   --boundary-aware "$reference/boundary-aware/evaluation")
fi
set +e
"$python_bin" -m set_up.cli "${compare_args[@]}" >"$run_root/comparison.log" 2>&1
status=$?
set -e
printf '%s\n' "$status" >"$run_root/evaluation.exit_code"
exit "$status"
