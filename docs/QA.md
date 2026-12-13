# QA

Checked on 2026-12-13 (JST) on a CPU-only Linux box (8 cores, no GPU), MuJoCo 4.1.0, headless EGL rendering.

| check | how | result |
|---|---|---|
| Harness unit and integration tests | `.venv/bin/pytest -q` | 129 passed |
| Every task is solvable | `robocoder reference`: each reference controller on seeds 0-2 | 5/5 tasks pass |
| Every task is non-trivial | tests run a do-nothing controller on each task | fails on every task |
| Held-out seeds | `tests/test_heldout.py`: a controller that memorizes the visible targets passes seeds 0-2 but is not solved; held-out seed numbers appear in no workdir file | pass |
| Sandbox | tests for infinite loops, memory blowup, `import mujoco`, sockets, name lookups, subprocesses, writes outside the work dir, a closed pipe, malformed replies, oversized replies, bad actions, print() inside control | pass |
| Per-trial jail | `tests/test_jail.py`: `test_controller_cannot_read_reference_controller`, `test_controller_cannot_list_workspace`, `test_controller_cannot_read_home`, `test_controller_cannot_open_tcp_or_udp_socket`, `test_controller_raw_ctypes_socket_connect_fails_in_netns`, `test_agent_cannot_read_outside_workdir_or_sibling_dir`, `test_scripted_agent_end_to_end_under_jail`, `test_jail_mode_configuration_and_fallback`, `test_claude_version_starts_inside_agent_jail`, `test_agy_help_starts_inside_agent_jail` | pass |
| Independent review | Antigravity reviewed sandbox, loop, agents, leaderboard and web app and reported 17 findings | all 17 findings (#1-#17, including leaderboard/web parity in #10, process-group cleanup in #14, missing dirs in #16, and empty seeds + strict JSON in #17) fixed, each with a failing test first |
| Web app, fixture data | `cd web && npx playwright test`: leaderboard, open a run, attempt 2, diff and failure reason shown | pass |
| Web app, real data | same suite against `results/index.json`: the real clip loads (readyState >= 1); cross-origin `?data=` rejected; bad hash tolerated | pass |
| Real agent rounds | `robocoder run --agent claude` and `--agent agy`, results in `results/` | see LEADERBOARD.md |
| Verification skill | `.cursor/skills/verify-robocoder/scripts/doctor.sh` | mujoco, 5 tasks, EGL render, Playwright and Chrome all OK |
| Feature videos | `scripts/make_videos.py`, checked with ffprobe | 6 H.264 MP4s, 372 KB total |

## QA pass 2026-12-13 10:03 JST

- **Checked:** `verify-robocoder` skill end to end (`setup.sh`, `doctor.sh`, `drive_eval.sh` on `cartpole_balance`, `drive_viewer.mjs` on fixture and real `/results/index.json` data), `curl` checks against static server paths (`/.git/config`, `/.venv/pyvenv.cfg`, `/robocoder/...`, `/web/index.html`, `/results/index.json`, `/docs/index.html`), and corrupt/foreign JSON handling in `leaderboard.load_results`.
- **Found and fixed (3 bugs, each with a failing test first):**
  1. `o5-static-server-exposes-repo` ([#1](https://github.com/jdoseph/robocoder/issues/1)): `web/server.mjs` served the whole repo root, exposing `/.git/config`, `/.venv/*`, and `/robocoder/*`. Restricted serving to an allowlist of `/web/`, `/results/`, and `/docs/` with path normalization, backslash/null rejection, and `realpath` symlink containment; updated `.cursor/skills/verify-robocoder/SKILL.md`. Covered by `web/tests/server.spec.mjs`: `static server serves allowlisted directories only and blocks repo exposure`.
  2. `fixture-clips-404` ([#2](https://github.com/jdoseph/robocoder/issues/2)): `web/fixtures/index.json` referenced missing `fixtures/clips/*.mp4` paths that doubled `fixtures/` and returned 404 on every fixture video. Generated 5 H.264 MuJoCo clips under `web/fixtures/clips/` (76 KB total) and fixed the relative paths to `clips/*.mp4`. Covered by `web/tests/viewer.spec.mjs`: `fixture run pages make no failed requests`.
  3. `corrupt-result-json-crashes-leaderboard` ([#3](https://github.com/jdoseph/robocoder/issues/3)): a single unreadable, corrupt, or foreign JSON file in `results/` crashed `robocoder.leaderboard.load_results`. Validated `RunResult.from_json` shapes and updated `load_results` to skip unreadable or invalid files with a `UserWarning` naming each skipped file while rendering the rest. Covered by `tests/test_leaderboard.py`: `test_load_results_skips_corrupt_and_foreign_json_with_warning`.
- **Final suites:** `.venv/bin/pytest -q` (`129 passed`) and `cd web && npx playwright test` (`5 passed`).

## Known gaps

- Per-trial bubblewrap jails isolate both controllers (`bwrap+audit_hook`) and CLI agents (`--jail auto|bwrap|none`), though seccomp-bpf, cgroup v2 limits, and agent API egress filtering are not enforced. Earlier real runs in `results/` predate the jail (their logs mention no reference controller or held-out seeds).
- The Antigravity adapter needs `--sandbox --dangerously-skip-permissions`, because headless agy denies every unapproved tool call and ends its turn without editing.
- Token and cost accounting exists only for Claude Code; agy's CLI doesn't report usage.
- Claude has rows for 2 tasks. Its run on the other three was lost when the box restarted, and the Claude plan hit its 5-hour limit before a rerun.
