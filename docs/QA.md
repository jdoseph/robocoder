# QA

Checked on 2026-12-13 (JST) on a CPU-only Linux box (8 cores, no GPU), MuJoCo 4.1.0, headless EGL rendering.

| check | how | result |
|---|---|---|
| Harness unit and integration tests | `.venv/bin/pytest -q` | 128 passed |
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

## Known gaps

- Per-trial bubblewrap jails isolate both controllers (`bwrap+audit_hook`) and CLI agents (`--jail auto|bwrap|none`), though seccomp-bpf, cgroup v2 limits, and agent API egress filtering are not enforced. Earlier real runs in `results/` predate the jail (their logs mention no reference controller or held-out seeds).
- The Antigravity adapter needs `--sandbox --dangerously-skip-permissions`, because headless agy denies every unapproved tool call and ends its turn without editing.
- Token and cost accounting exists only for Claude Code; agy's CLI doesn't report usage.
- Claude has rows for 2 tasks. Its run on the other three was lost when the box restarted, and the Claude plan hit its 5-hour limit before a rerun.
