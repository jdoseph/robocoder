#!/usr/bin/env bash
# usage: drive_eval.sh <evidence_dir> [task]   -- evals the task's reference controller (real render) and verifies output files.
. "$(dirname "$0")/env.sh"
evid=${1:?evidence dir}; task=${2:-cartpole_balance}
mkdir -p "$evid"; cd "$REPO"
ctrl="robocoder/tasks/$task/reference_controller.py"
robocoder eval "$task" "$ctrl" --seeds 0,1 --out "$evid/eval_$task" | tee "$evid/eval_$task.md"; rc=${PIPESTATUS[0]}
echo "exit code: $rc" | tee "$evid/eval_$task.exit"
rep="$evid/eval_$task/report.json"
[ -s "$rep" ] || { echo "MISSING $rep"; exit 1; }
python3 -c "import json,sys;r=json.load(open('$rep'));print('report passed=',r['passed'],'seeds=',len(r['seeds']))"
find "$evid/eval_$task" -type f \( -name '*.mp4' -o -name '*.png' -o -name '*.gif' \) -size +0 | sort
