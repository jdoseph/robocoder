# Running a leaderboard round

`scripts/run_round.sh` runs one agent over many tasks with k trials, then regenerates the leaderboard and re-verifies every published row.

```
ROUND_ID=2026-12-15 scripts/run_round.sh      # claude, all tasks, 5 trials, 4 attempts
```

What it does, in order:

1. Validates its settings, takes a per-round `flock` (a second copy with the same `ROUND_ID` is refused) and appends everything to `results/round-<ROUND_ID>.log`.
2. Logs the model setting, CLI `--version`, harness git SHA (marked dirty if `robocoder/` is modified), Python, trials and attempt budget. The harness also stores model/CLI/budget provenance in every result.
3. Creates `.robocoder/heldout_salt` only if missing (gitignored; only its fingerprint is printed). `ROBOCODER_HELDOUT_ROUND` is set to `ROUND_ID`, so the held-out seeds are that round's.
4. Writes `results/round-<ROUND_ID>.suite.toml` (same content every time) and runs `nice -n 10 robocoder suite` on it: one job at a time, finished jobs skipped, incomplete ones retried.
5. `robocoder leaderboard` (includes the grader audit), then `robocoder verify` on each `results/*.json` row.

Settings (environment): `ROUND_AGENT` (claude), `ROUND_MODEL` (default), `ROUND_TASKS` (`all` or `a,b,c`), `ROUND_TRIALS` (5; fewer than 5 leaves the ranking labelled preview), `ROUND_ATTEMPTS` (4), `ROUND_TIMEOUT` (seconds per agent call), `ROUND_ID` (today's date), `ROUND_DIR` (repo root), `ROUND_PYTHON` (python), `ROUND_SKIP_AUDIT`.

Resume: after a crash or usage limit run the same command again. Pass the same `ROUND_ID` if the date changed, since the round id is part of the held-out configuration that decides which results count as finished.

Exit code: 0 all solved, 1 some graded runs unsolved (normal), 2 a row failed `verify`, 3 incomplete jobs (re-run), 64 bad settings or a round already running.

Test: `tests/test_run_round.py` runs the script with the scripted agent in a temp dir (never with claude).
