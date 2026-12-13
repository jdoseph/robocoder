# Harness roadmap

What exists, and what comes next. The backlog follows the ranked steal-list in [HARNESS_LANDSCAPE.md](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder). Item numbers (#N) are the landscape's numbers. Effort: S under a day, M a few days, L a week or more.

## What exists today

Read from the code under `robocoder/`.

- **Tasks (5):** `cartpole_balance`, `arm_reach`, `block_push`, `pick_place`, `biped_balance`. Each has an MJCF, a README, a typed `TaskSpec` and a reference controller that passes.
- **Sandboxed controller:** the controller runs in a child process (`controller_host.py`, `sandbox.py`) with rlimits and a scrubbed environment. The simulator and the check stay in the parent. Limits are in ARCHITECTURE.md.
- **Episodes and reports:** `episode.py` runs seeds and produces a per-seed report (verdict, metrics, traceback tail, frames, contact sheet, GIF) with the controller SHA-256. `render.py` renders on CPU with EGL. A render failure does not fail the episode.
- **Attempt loop:** `loop.py` gives the agent a fresh workdir per attempt with `TASK.md`, the previous controller and `FEEDBACK.md`, then evaluates. Every attempt keeps its controller code, diff from the previous attempt, failure reasons, timings and a clip.
- **Agent adapters:** `claude`, `agy` and `scripted`. `claude` reports tokens and cost. Token accounting for `agy` was in flux when this was written.
- **Leaderboard and viewer:** `leaderboard.py` writes `LEADERBOARD.md` and a static page. `web/` holds the episode viewer with Playwright tests.
- **CLI:** `list`, `eval`, `reference`, `run`, `leaderboard`.
- **Held-out hidden seeds:** done. (Being landed by another agent as this file is written.) Landscape #1.

Known gaps in what exists: task-level failure reasons are free-form strings; MuJoCo and numpy versions are not recorded in results; wall-clock timeouts depend on host load; the controller sandbox is a tripwire, not a boundary against hostile code.

## P0

| Item | Effort | Why | Landscape |
|---|---|---|---|
| Multiple trials, pass@1, pass^k, intervals | M | One agent run is noise; a leaderboard without intervals ranks by luck. | [#2](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Physical feedback after each attempt | M | Send time series (error, contact, final state) and key frames, not only pass/fail. This is what a general coding harness cannot do. | [#3](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Anti-cheat and tamper checks | M | A controller should not be able to read or patch simulator state instead of controlling the robot. | [#4](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Partial credit and progress score | M | Early on most robot tasks are all-or-nothing, which hides real differences between agents. | [#5](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Task spec directory (Harbor-shaped) | M | Lets outsiders add tasks; replaces hand-assembled four-function tasks. Includes the authoring kit (template, scaffold, checker). | [#6](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Per-trial isolation and pinned environment | M | Record and pin MuJoCo, numpy and Python versions; physics results change with solver version. | [#7](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Headless-run hardening | S | A CLI that exits nonzero or writes nothing must be a typed agent error, not a failed controller. | [#8](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Cost, tokens and time per success | S | Tokens exist for `claude`. Add them for `agy` where reported (missing otherwise, never estimated) and rank by cost per solved task. | [#9](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Deterministic replay | M | Store controller hash, task version, seed and library versions so any episode replays bit for bit. | [#10](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Microduck stand-up task | M | See below. | [#6](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |

### Microduck stand-up task

Pollen Robotics publishes a Microduck MJCF under Apache-2.0 (github.com/pollen-robotics/microduck_rl). It loads on CPU in stock MuJoCo and has 15 position actuators. Holding the `STAND` keyframe open-loop falls over, so the task needs a balancing reference controller first: every task needs a reference that passes. Holding `SIT` or `FOLD` open-loop stays upright, so a task that starts from `SIT` is a fallback. The meshes are about 25 MB and must not be committed; use a fetch script pinned to a commit. Status: not started.

## P1

| Item | Effort | Why | Landscape |
|---|---|---|---|
| Agent-agnostic adapter plus MCP sim tools | M | Adds Codex, Gemini CLI and OpenHands without new glue. | [#11](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Fork from best attempt | M | Stops "fixing the fix" spirals when a later attempt is worse than an earlier one. | [#12](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Harness-written progress file | S | The harness, not the agent's compaction, controls what carries between attempts. | [#13](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Parallel rollouts | M | MuJoCo on CPU scales across processes; makes repeated trials affordable. | [#14](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Retry and resume sets | S | Usage limits can stop a long run midway. | [#15](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Re-grade stored runs | S | Re-score saved controllers when a task or verifier changes, instead of re-running agents. | [#16](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Shared failure taxonomy | S | One set of task-level codes (fell, out of bounds, never reached, overshoot, unstable) so failures can be counted across tasks. | [#17](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Review UI with triage | M | Video, metric traces, diff and transcript together, sorted by suspicious runs. | [#18](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| CI mode | S | Run the suite and `robocoder reference` on every change with a baseline gate. | [#19](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Open reproducibility bundle | S | Publish scoring code, task versions and run logs with each leaderboard. | [#20](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |

## P2

| Item | Effort | Why | Landscape |
|---|---|---|---|
| Contamination control: private tasks, procedural variants | L | Public tasks may end up in training data. | [#21](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Lifecycle hooks | M | Users add checks or logging without forking. | [#22](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Planner/executor split | M | Possible cost and success gain; test as a leaderboard option. | [#23](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Compact API map | S | Likely low value while the controller interface stays small. | [#24](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Rust sandbox runner | L | Kernel-enforced isolation (namespaces, Landlock, seccomp, cgroups) for untrusted public submissions. Not needed for agents we choose to run. Design in [ARCHITECTURE.md](ARCHITECTURE.md#future-rust-sandbox-runner). Do it only if a hosted leaderboard accepts outside code. | [#7](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) |
| Robustness battery | M | Our own proposal: re-run a passing controller under perturbed mass, friction and sensor noise and report a robustness score. Also covers noise and latency injection. | [section 4](HARNESS_LANDSCAPE.md#4-what-would-make-robocoder-stand-out) |
