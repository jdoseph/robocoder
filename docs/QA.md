# QA

Checked on 2026-12-13 (JST) on a CPU-only Linux box (8 cores, no GPU), MuJoCo 4.1.0, headless EGL rendering.

| check | how | result |
|---|---|---|
| Harness unit and integration tests | `.venv/bin/pytest -q` | 231 passed (2026-12-13 12:45 JST) |
| Every task is solvable | `robocoder reference`: each reference controller on seeds 0-2 | 5/5 tasks pass |
| Every task is non-trivial | tests run a do-nothing controller on each task | fails on every task |
| Held-out seeds | `tests/test_heldout.py`: a controller that memorizes the visible targets passes seeds 0-2 but is not solved; held-out seed numbers appear in no workdir file | pass |
| Sandbox | tests for infinite loops, memory blowup, `import mujoco`, sockets, name lookups, subprocesses, writes outside the work dir, a closed pipe, malformed replies, oversized replies, bad actions, print() inside control | pass |
| Per-trial jail | `tests/test_jail.py`: `test_controller_cannot_read_reference_controller`, `test_controller_cannot_list_workspace`, `test_controller_cannot_read_home`, `test_controller_cannot_open_tcp_or_udp_socket`, `test_controller_raw_ctypes_socket_connect_fails_in_netns`, `test_agent_cannot_read_outside_workdir_or_sibling_dir`, `test_scripted_agent_end_to_end_under_jail`, `test_jail_mode_configuration_and_fallback`, `test_claude_version_starts_inside_agent_jail`, `test_agy_help_starts_inside_agent_jail` | pass |
| Independent review | Antigravity reviewed sandbox, loop, agents, leaderboard and web app and reported 17 findings | all 17 findings (#1-#17, including leaderboard/web parity in #10, process-group cleanup in #14, missing dirs in #16, and empty seeds + strict JSON in #17) fixed, each with a failing test first |
| Web app, fixture data | `cd web && npx playwright test`: leaderboard, open a run, attempt 2, diff and failure reason shown | 7 passed (2026-12-13 12:45 JST) |
| Web app, real data | same suite against `results/index.json`: the real clip loads (readyState >= 1); cross-origin `?data=` rejected; bad hash tolerated | pass |
| Real agent rounds | `robocoder run --agent claude` and `--agent agy`, results in `results/` | see LEADERBOARD.md |
| Verification skill | `.cursor/skills/verify-robocoder/scripts/doctor.sh` | mujoco, 5 tasks, EGL render, Playwright and Chrome all OK |
| Feature videos | `scripts/make_videos.py`, checked with ffprobe | 8 H.264 MP4s incl. `jail.mp4` and `task-versioning.mp4` (20.9 s, 83 KB) |

## QA pass 2026-12-13 10:03 JST

- **Checked:** `verify-robocoder` skill end to end (`setup.sh`, `doctor.sh`, `drive_eval.sh` on `cartpole_balance`, `drive_viewer.mjs` on fixture and real `/results/index.json` data), `curl` checks against static server paths (`/.git/config`, `/.venv/pyvenv.cfg`, `/robocoder/...`, `/web/index.html`, `/results/index.json`, `/docs/index.html`), and corrupt/foreign JSON handling in `leaderboard.load_results`.
- **Found and fixed (3 bugs, each with a failing test first):**
  1. `o5-static-server-exposes-repo` ([#1](https://github.com/jdoseph/robocoder/issues/1)): `web/server.mjs` served the whole repo root, exposing `/.git/config`, `/.venv/*`, and `/robocoder/*`. Restricted serving to an allowlist of `/web/`, `/results/`, and `/docs/` with path normalization, backslash/null rejection, and `realpath` symlink containment; updated `.cursor/skills/verify-robocoder/SKILL.md`. Covered by `web/tests/server.spec.mjs`: `static server serves allowlisted directories only and blocks repo exposure`.
  2. `fixture-clips-404` ([#2](https://github.com/jdoseph/robocoder/issues/2)): `web/fixtures/index.json` referenced missing `fixtures/clips/*.mp4` paths that doubled `fixtures/` and returned 404 on every fixture video. Generated 5 H.264 MuJoCo clips under `web/fixtures/clips/` (76 KB total) and fixed the relative paths to `clips/*.mp4`. Covered by `web/tests/viewer.spec.mjs`: `fixture run pages make no failed requests`.
  3. `corrupt-result-json-crashes-leaderboard` ([#3](https://github.com/jdoseph/robocoder/issues/3)): a single unreadable, corrupt, or foreign JSON file in `results/` crashed `robocoder.leaderboard.load_results`. Validated `RunResult.from_json` shapes and updated `load_results` to skip unreadable or invalid files with a `UserWarning` naming each skipped file while rendering the rest. Covered by `tests/test_leaderboard.py`: `test_load_results_skips_corrupt_and_foreign_json_with_warning`.
- **Final suites:** `.venv/bin/pytest -q` (`129 passed`) and `cd web && npx playwright test` (`5 passed`).

## QA pass 2026-12-13 12:15 JST

Scope: what changed since the 10:03 pass: T1 errored vs failed attempts (7772371), T2 grader audit (1213015), T7 mean-solve ranking (5c0cc03), T5 held-out salt (f716f4b), O1 `run --resume` (106a966).

- **Checked:**
  - Skill scripts: `setup.sh` OK, `doctor.sh` OK (mujoco 4.1.0, 5 tasks, EGL render, playwright-core, chrome), `drive_eval.sh` on `cartpole_balance` (PASSED 2/2, exit 0), and `drive_viewer.mjs` on fixture and real `/results/index.json` data (no page errors, no failed requests, the real clip loads).
  - Baseline suites before any change: `pytest` 208 passed and Playwright 6 passed.
  - `robocoder run --resume` as a user would run it, in a scratch dir with the scripted agent. `--trials 2` followed by `--resume --trials 3` skips trials 0 and 1 and runs only trial 2.
  - Held-out salt: `heldout-salt` reports `public-dev` with no salt. `heldout-salt --new` creates a 0600 file and switches to `salted source=file round=default`. Runs label `mode=public-dev` or `salted`.
  - Errored vs failed: a fake `claude` on PATH covered three cases. A usage-limit message stops the run as `agent_limit` with 0 attempts. Three crashes stop it as `agent_error` (3 `agent_failed` errors, 0 attempts). A bad controller followed by a limit records 1 real failed attempt plus `agent_limit`. `robocoder leaderboard` shows `0 / 0`, `-` and `incomplete (agent_limit)`, so no error is counted as a failed attempt.
  - LEADERBOARD.md vs viewer mean-solve parity: a brute-force check of 8,567 task-rate mixes (up to 5 tasks, up to 6 trials) found 19 mismatches before the fix and 0 after it.
- **Found and fixed (3 bugs, each with a failing test first, in `tests/test_qa_20261213.py`):**
  1. [#4](https://github.com/jdoseph/robocoder/issues/4): `run --resume` reused results graded under a different held-out mode, round or salt (for example a `public-dev` result after `heldout-salt --new`, or after `--heldout-round r2`). Resume now matches held-out mode, round and salt fingerprint. Legacy results with no mode count as `public-dev`, which used the same public seeds. Test: `test_resume_reruns_when_heldout_config_changed`.
  2. [#5](https://github.com/jdoseph/robocoder/issues/5): `run --resume` ignored `--max-attempts`, so a 1-attempt unsolved run was skipped for a 4-attempt request. `RunResult.max_attempts` is now recorded, and resume matches it. Results with no recorded budget, including every result in `results/` from before this fix, are rerun. Tests: `test_resume_reruns_when_max_attempts_changed` and `test_resume_reruns_legacy_result_without_recorded_budget`.
  3. [#6](https://github.com/jdoseph/robocoder/issues/6): mean pass rate and held-out percentages rounded differently in LEADERBOARD.md (27%) and the viewer (28%) at exact .5 ties because of float summation order. Both now snap to 6 decimals and then round half up. Test: `test_pass_rate_and_heldout_round_half_up_identically_in_markdown_and_web` (3 tie cases).
- 2026-12-13 late review of T3 (34f8df9): [#7](https://github.com/jdoseph/robocoder/issues/7): `robocoder regrade` summary lumped up-to-date runs, runs it could not regrade (still stale) and unreadable files together; under `--all` a current run that skipped was called stale. Summary now reports up to date / could not be regraded (with reasons) / unreadable separately. Also fixed the task_hash scope text in FEATURES.md and the task-versioning video caption (whole task folder minus reference_controller.py). Tests: 3 new in `tests/test_t3_regrade.py`, each seen failing first.
- 2026-12-13 review of R3 part 2 (ce76b00). agy (gemini) found 4 bugs in the uncommitted diff, and each was fixed with a test seen failing first in `tests/test_r3b_envelope.py`: torque_off was skipped on startup config/FK errors; a custom fk that omitted a configured site passed instead of failing closed; the terminal step ignored the latched e-stop and skipped the safety check on failed/timeout verdicts; SIGINT during a blocked step was labelled `safety_watchdog`. Two follow-ups are filed open: [#9](https://github.com/jdoseph/robocoder/issues/9) (SIGINT during controller startup waits out the 15 s start timeout) and [#10](https://github.com/jdoseph/robocoder/issues/10) (arm_reach safety/audit test helpers strip the new FK bounds instead of fixing their controllers). Suites: pytest 392 passed, playwright 11 passed.
- 2026-12-13 #9/#10 fixes. [#9](https://github.com/jdoseph/robocoder/issues/9): `ControllerProcess` now polls in 20 ms slices against an abort callback (SIGINT or external e-stop), so an e-stop during controller startup or a blocked step ends the episode as `safety_estop` at once instead of waiting out the 15 s start timeout or the watchdog. [#10](https://github.com/jdoseph/robocoder/issues/10): the arm_reach safety and audit tests no longer strip the FK box/floor bounds. Their controllers now stay in the workspace, and the spin test is split into an out-of-box spin (`safety_workspace`) and a real in-box swing (`safety_vel_limit`). agy (gemini) review found 4 more problems in that diff (external e-stop ignored during startup, a SIGINT test race, a leaked Timer, a mis-described spin test), all fixed.
- **Not bugs, noted:** an incomplete run (`agent_limit` or `agent_error`) also drops any real failed attempts it made before the stop. That follows T1's design: the whole trial is retried by `--resume`. Results in `results/` were graded before T2 changed the cartpole, pick_place and biped_balance checks, which is T3's job.
- **Final suites:** `.venv/bin/pytest -q` (`214 passed`) and `cd web && npx playwright test` (`6 passed`).

## T3 task versioning + regrade 2026-12-13 12:45 JST

- **Built by** Antigravity (`agy -p`) from a written spec. Claude Code was at its 5-hour limit until 12:40 JST, so a separate, fresh `agy` call did the review. It reported 6 findings, and I checked each one against the code before the builder fixed them (tests first):
  1. regrade always used the default held-out round and silently downgraded salted runs to `public-dev` when the salt was missing. Now it keeps each run's round when the salt fingerprint matches, skips salted runs whose salt is unavailable, keeps `public-dev` runs on `public-dev`, and accepts an explicit `--heldout-round` (exit 2 without a salt). `previous` and `new` now record `heldout_passed`, `heldout_round` and `heldout_salt_fingerprint`.
  2. The LEADERBOARD.md stale-rules note counted incomplete runs, which regrade always skips, so the note could never clear. Fixed.
  3. A 0-byte `results/controllers/<stem>.py` was scored as an empty controller. It now falls back to `attempts[-1].controller_code`.
  4. `task_hash` hashed only 3 fixed files. It now hashes every file under the task dir except `reference_controller.py` and caches, with a length prefix on each file. I rejected the half of this finding that asked to drop README.md: README.md is the agent's brief, so changing it changes the task.
  5. The viewer showed "not solved" above a passed attempt after a regrade flip. The run page now shows `regraded <date> under task vN: ... · was ... under vM` (`web/tests/t3-regrade.spec.mjs`).
  6. Tests were missing for all of the above. They were added in `tests/test_t3_regrade.py`.
- **Exercised as a user would:** `robocoder regrade --dry-run` and then `robocoder regrade` on the real `results/`: 10 regraded, 0 verdicts changed. The 5 agy/claude solves of arm_reach, block_push and cartpole_balance still pass under v2 rules. `robocoder leaderboard` then left LEADERBOARD.md unchanged and wrote no stale note. A demo result built from the pre-T2 biped reference controller passes the v1 rules and flips to unsolved under v2 (`torso_pitch_rate`, 8.70 rad/s at t=0.06 s). It is shown in `docs/videos/task-versioning.mp4`.
- **Final suites:** `.venv/bin/pytest -q` (`231 passed`) and `cd web && npx playwright test` (`7 passed`).

## Known gaps

- Per-trial bubblewrap jails isolate both controllers (`bwrap+audit_hook`) and CLI agents (`--jail auto|bwrap|none`), though seccomp-bpf, cgroup v2 limits, and agent API egress filtering are not enforced. Earlier real runs in `results/` predate the jail (their logs mention no reference controller or held-out seeds).
- The Antigravity adapter needs `--sandbox --dangerously-skip-permissions`, because headless agy denies every unapproved tool call and ends its turn without editing.
- Token and cost accounting exists only for Claude Code; agy's CLI doesn't report usage.
- `task_hash` covers the files in each task's directory only. Changes to shared grading code (`episode.py`, `sandbox.py`) do not change it, so bump task versions by hand when they change. Results from before the 12:15 JST QA fix have no `max_attempts`, so `run --resume` reruns them.
- Claude has rows for 2 tasks. Its run on the other three was lost when the box restarted, and the Claude plan hit its 5-hour limit before a rerun.

## so101_reach review (gemini, commit 8c4cb92) — 2026-12-13
- Fixed: `make_videos.multi_trial` lost `return frames` (test: `test_every_feature_generator_returns_frames`); flaky `test_failed_start_leaks_no_tempdir` scanned the shared system tempdir (now a private TMPDIR); safety filter applied `relative_target` after `bounds` and counted soft-limit overshoot as a clamp (bounds now last, overshoot under 1% of span not counted; `test_relative_target_never_leaves_bounds`, `test_holding_at_soft_limit_overshoot_is_not_a_sustained_clamp`); `reset()` now guarantees start-to-target >= 0.08 m and a contact-free goal pose (task version 2); `observe()` recomputes kinematics before reading `ee`/Jacobian (`test_observe_is_consistent_with_current_qpos`); false docs (kv damping, 15 units = 0.25-0.42 rad, 13 not 15 decimated meshes, per-joint action range note) and the float32 degenerate triangle in `decimate_meshes.py` (meshes not regenerated).
- Open: reference controller still fails ~0.5% of seeds (pan pinned at a limit; two attempts at azimuth/active-set fixes were not better, xfail test `test_reference_passes_known_bad_seeds`). `qd_max` is still checked at 50 Hz, not every 5 ms substep. `ee_jac` decision: deferred (see so101_reach README).

## so101_pick_place review fixes (gemini review; task version 2)
- observe() now runs mj_kinematics/mj_comPos/mj_collision (no stale ee/contacts).
- Grader: a lift counts only if grasped (both jaws) and outside the goal zone, so drag-then-pop fails (test_drag_then_pop_fails).
- not_lifted only fires after a full HOLD_TIME rest in the zone (synthetic-history test replaces the push test's reliance).
- taskversion: shared_dirs must exist and have unique basenames (ValueError); tested.
- Reference controller: duplicate ik() removed, unused pan_for removed.
