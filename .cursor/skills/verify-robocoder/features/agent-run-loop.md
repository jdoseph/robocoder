# agent-run-loop

## Sub-features
- `robocoder run --agent {scripted,claude,agy} --task <name|a,b|all> [--max-attempts 4] [--model M] [--timeout 600]`.
- Loop: the agent edits `controller.py` in a workdir, the harness evals it and feeds back FEEDBACK.md, up to N attempts. A held-out seed check follows.
- Output goes to `runs/<stamp>_<agent>_<task>/attempt_N/` (TASK.md, FEEDBACK.md, agent.log, controller.py, eval/) and a result JSON to `results/`.

## How to get to it (user POV)
A person benchmarks a coding agent on the robot tasks, then regenerates the leaderboard.

## Driving it with this harness
Only the scripted agent is free. It leaves the zero-action stub, so it is a floor baseline that is expected to be unsolved:
`cd $REPO; robocoder run --agent scripted --task cartpole_balance --max-attempts 1 | tee $EVID/run.txt`
Expect a line like `cartpole_balance unsolved attempts=1 ...` and exit 1. That is the harness working. Verify the new `runs/<stamp>_scripted_cartpole_balance/attempt_1/{controller.py,FEEDBACK.md,eval/report.json}` and the new `results/*_scripted_*.json`, and copy them into `$EVID`.
Do NOT run `--agent claude` or `--agent agy` unless the user explicitly approves the spend; they call paid models.

## Gotchas
- It writes into the repo's `runs/` (gitignored) and `results/` (currently untracked) relative to cwd, so run it from `$REPO` and report the files you added.
- Exit code is 0 only if all tasks are solved.
