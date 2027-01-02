# Running a leaderboard round

`scripts/run_round.sh` runs one agent over many tasks with k trials, then regenerates the leaderboard and re-verifies every published row.

```
ROUND_ID=2026-12-15 scripts/run_round.sh      # claude, all tasks, 5 trials, 4 attempts
```

What it does, in order:

1. Validates its settings, takes one `flock` on `results/round.lock` (a second round in the same results dir is refused, whatever its `ROUND_ID`) and appends everything to `results/round-<ROUND_ID>.log`.
2. Logs the model setting, CLI `--version`, harness git SHA (marked dirty if `robocoder/` is modified), Python, trials and attempt budget. The harness also stores model/CLI/budget provenance in every result.
3. Creates `.robocoder/heldout_salt` only if missing (gitignored; only its fingerprint is printed). `ROBOCODER_HELDOUT_ROUND` is set to `ROUND_ID`, so the held-out seeds are that round's.
4. Writes `results/round-<ROUND_ID>.suite.toml` (same content every time) and runs `nice -n 10 robocoder suite` on it: one job at a time, finished jobs skipped, incomplete ones retried.
5. `robocoder leaderboard` (includes the grader audit), then `robocoder verify` on each `results/*.json` row.

Settings (environment): `ROUND_AGENT` (claude), `ROUND_MODEL` (default; must be set for `agy`, see below), `ROUND_TASKS` (`all` or `a,b,c`), `ROUND_TRIALS` (5; fewer is refused unless `ROUND_ALLOW_PREVIEW=1`, and then the ranking stays labelled preview), `ROUND_ATTEMPTS` (4), `ROUND_TIMEOUT` (seconds per agent call, 1200), `ROUND_ID` (today's date), `ROUND_DIR` (repo root), `ROUND_PYTHON` (python), `ROUND_SKIP_AUDIT=1`.

## Round rules (since 2027-01-02)

1. **1200 s per agent call, for every agent** (was 600 s). In a calibration run on `so101_stack` one real `gemini-4-neon-high` call took 520 s, with silent model steps of up to 97 s. Each row stores the limit in `provenance.timeout_s`.
2. **No web search and no web pages** (`no_web = true` in the suite file), so that no agent can look up answers; the calibration run made 14 `search_web` calls. The egress allowlist alone does not stop this, because the CLIs search through the host of their own model API.
   - `claude`: `--disallowedTools WebSearch,WebFetch`.
   - `agy`: a `PreToolUse` hook that answers `deny` for `search_web`, `read_url_content` and the browser tools, and `--settings` with `permissions.deny` for `read_url(*)` and `execute_url(*)`. agy has no deny rule for `search_web`. Under bwrap the hook is mounted read-only as `~/.gemini/config/hooks.json`; your own file is not changed, and your own user-wide hooks do not run. Without bwrap it is `.agents/hooks.json` in the workdir, which the agent could change.
   - `grok`: `--disable-web-search`, `--disallowed-tools web_search,web_fetch`, and `--deny` rules for `WebFetch` and MCP tools. In a real call with these flags the CLI listed no web tool.
   - Any other agent is refused (exit 64), because robocoder cannot turn off its web tools.

**If a web call happens anyway**, the row gets `web_audit.status: "flagged"`, is marked `web-flagged`, and is not ranked, so in the rank order that trial counts as not solved; the suite prints `WEB-FLAGGED(search_web x3)`. For `agy` the tool steps of the event stream count, except those that ended in an error, which are listed as `refused`. For `claude` the web requests its result counts are used; a page that `WebFetch` loaded from this computer is not in them, but the egress allowlist blocks that. `unchecked` means that the output of a call cannot show every web call: a `claude` call that timed out, an `agy` call that started a subagent or had output left out, a `grok` call that timed out, used an MCP tool or had output left out. Such a row can still be ranked. A flagged job counts as finished: resuming the round does not run it again.

The agy hook was tested with a fake CLI only. agy runs the tool if a hook fails, so look at `web_audit` after the first real job.

Model name: the known `agy` output does not name the model it used, so set `ROUND_MODEL` for it, for example `ROUND_AGENT=agy ROUND_MODEL=gemini-4-neon-high`. The script does not check this. Without it the graded rows have incomplete provenance: they cannot rank, and `verify` gives MISMATCH. `claude` reports its model, so `default` works there. For `grok`, `default` means `grok-4.7`.

Grok: `ROUND_ID=<id> ROUND_AGENT=grok ROUND_MODEL=grok-4.7 scripts/run_round.sh`, signed in with `grok login`. It uses the weekly limit of that Grok subscription, together with everything else the account does. robocoder renews the login before a call when needed. Search calls that xAI runs itself are counted too.

Usage limits: the suite waits for a limit to reset when it is at most 6 hours away (`ROBOCODER_QUOTA_MAX_WAIT_S`; 0 turns it off), and then goes on with the same job; `quota:` lines in the log say so. See "Waiting for a limit to reset" in `ARCHITECTURE.md`.

Resume: after a crash or usage limit run the same command again. Pass the same `ROUND_ID` if the date changed, since the round id is part of the held-out configuration that decides which results count as finished.

Exit code: 0 finished and every graded row verified (unsolved tasks are normal data), 2 a row failed `verify` (a row without any graded attempt is counted as incomplete, not as failed), 3 incomplete jobs after the suite (usage limit, other agent error such as a call timeout, or crashed job: the log line `INCOMPLETE jobs: N usage limit, M other agent error, K crashed job` tells which; re-run the same command), 4 the suite crashed or printed no summary, 5 the leaderboard step failed, 6 no result rows, 64 bad settings, invalid suite or a round already running. When several apply the largest wins.

The lock fd (9) is closed for every child process (`9>&-`), so a stray background child of the suite or an agent cannot keep the round locked after the script exits.

Test: `tests/test_run_round.py` runs the script with the scripted agent in a temp dir (never with claude); exit codes 2, 3 and 4 and the lock-leak check use a fake `ROUND_PYTHON` that stubs `suite`/`leaderboard`/`verify`.

Temp files: the suite output capture (`mktemp`) and the dry-run stderr (a unique `results/.round-dryrun.XXXXXX`, so concurrent rounds in one checkout cannot clobber each other) are removed by an `EXIT` trap; `INT`/`TERM` exit 130/143 after cleanup. The dry-run error is still printed on failure (exit 64). Tests cover cleanup after a normal run, after SIGTERM during the suite, and the dry-run error path.
