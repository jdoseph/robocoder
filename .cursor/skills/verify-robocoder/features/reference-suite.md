# reference-suite

## Sub-features
- Runs every task's `reference_controller.py` on seeds 0,1,2 with no rendering. `--task T` limits it to one task.
- Prints a table (`task result seeds wall_s`) and per-seed failure reasons. Exit 1 if any task fails.

## How to get to it (user POV)
`robocoder reference` is the sanity check that tasks are solvable and the harness is intact.

## Driving it with this harness
`robocoder reference --task arm_reach | tee $EVID/reference.txt`, then check the exit code (`${PIPESTATUS[0]}`). Capture the table. Expect PASS 3/3 per task.

## Gotchas
- The full run takes about a minute (5 tasks x 3 seeds). Use `--task` for quick checks.
- It uses a temp dir, so it leaves no artifacts. Only the printed table is evidence.
