# Architecture

Status: the core harness (types, sandbox, episode, render, two tasks, CLI list/eval/reference) exists. The agent adapters, the attempt loop, the leaderboard generator and the web app are specified but not built yet. Sections below say which is which.

## Components

| Module | Role | State |
|---|---|---|
| `types.py` | Frozen dataclasses: `TaskSpec`, `Sample`, `Verdict`, `SeedResult`, `EpisodeReport`, `AttemptRecord`, `AgentErrorRecord`, `RunResult`. Reports and run results have `to_json`/`from_json`. | exists |
| `tasks/<name>/` | `scene.xml`, `task.py` (builds the `TaskSpec`), `README.md` (the brief the agent reads), `reference_controller.py`. Registered in `tasks/__init__.py`. | `cartpole_balance`, `arm_reach`, `so101_pick_place` (reuses `so101_reach`'s model via `<include>`/`meshdir`; `TaskSpec.shared_dirs` adds that directory to `task_hash`), `so101_reach` (vendors Menagerie `so101.xml` + 18 STL meshes, 13 decimated by `scripts/decimate_meshes.py`, ~2.6 MB, with `LICENSE`/`NOTICE`) |
| `episode.py` | `run_episode` runs one seed; `evaluate` runs a list of seeds and writes `report.json`; `report_markdown` renders feedback for the agent. | exists |
| `sandbox.py` | `ControllerProcess`: spawns the controller child, JSON-lines IPC, timeouts, failure mapping. | exists |
| `controller_host.py` | The child's entry point. Standalone and stdlib-only. Loads `controller.py`, installs limits, import blocker, audit hook and time-probe wrappers, then serves `reset` and `step`. | exists |
| `anticheat.py` | Static AST anti-cheat scanner (never imports/execs controller code) + runtime audit-event merger and verdict formatter. | exists |
| `render.py` | Snapshots of `qpos`/`qvel` are re-rendered after the episode with EGL into frames, a contact sheet and a GIF. A rendering failure becomes `render_error`, not a crash. | exists |
| `agents/` | `Agent` protocol plus `claude`, `agy` (records tokens from its JSON output, never a dollar cost) and `scripted` adapters. | directory empty |
| `loop.py` | `solve(task, agent, max_attempts, out_dir) -> RunResult`. | todo |
| `leaderboard.py` | Builds `LEADERBOARD.md` and `results/index.json`, including the per-group Trials table. | exists |
| `stats.py` | `pass_at_1`, `pass_hat_k`, `pass_at_k`, `wilson_interval` (pure math, mirrored in `web/app.js`). | exists |
| `envlock.py` | Parses `requirements.lock` (exact PEP 440 pins) and compares against `importlib.metadata` for `robocoder env-check`. | exists |
| `web/` | Static viewer, see FRONTEND.md. | todo |

## Data flow

One evaluation of one controller on one seed:

1. The harness loads the task's MJCF, calls `task.reset(model, data, rng)` with `rng = default_rng(seed)`, and spawns a fresh controller child.
2. At each control step (50 Hz for both current tasks) the harness calls `task.observe`, appends a `Sample(t, obs)` to the history, and calls `task.check(history)`. If the verdict is not `running`, the episode ends.
3. Otherwise the harness sends a `step` request with the observation and time to the child, reads back an action, validates it (list of the right length, finite numbers), clips it to `action_range`, calls `task.apply`, and steps the physics `1 / (control_hz * timestep)` times.
4. After the loop, frames are rendered from the saved snapshots and a `SeedResult` is built. `evaluate` collects the seeds into an `EpisodeReport` with the SHA-256 of the controller file and the isolation mode used.

One attempt in the loop: the agent edits `controller.py`, the harness evaluates it, the report is rendered to `FEEDBACK.md` with frame PNGs beside it, and the next attempt starts from that state. `solve` stops at the first pass or after `max_attempts` evaluated attempts. Agent CLI failures (`agent_failed`) and unreadable controllers (`controller_unreadable`) are recorded in `RunResult.agent_errors` without consuming `attempts_used` or `max_attempts`; consecutive agent errors are capped (default 3, setting `stopped_reason='agent_error'`). Usage/rate-limit phrases in the agent log (`rate limit`, `usage limit`, `quota`, `too many requests`, `resource exhausted`, HTTP `429`) stop the run immediately with `stopped_reason='agent_limit'`.

## Contracts

### Task

A `TaskSpec` is data plus four required functions and an optional `progress` scorer.

- `reset(model, data, rng)` sets the initial condition and target from the seeded generator. It must be deterministic in the seed.
- `observe(model, data)` returns a dict of floats and lists of floats. This is everything the controller sees. Plain numbers cross the process boundary as JSON.
- `apply(model, data, action)` writes the action into `ctrl` or `xfrc_applied`.
- `check(history)` returns a `Verdict` and is a pure function of the observation history. It must return a non-running verdict once the sample at `t >= time_limit` is in the history. A `Verdict` has `status`, a short `reason` code, a one-sentence `message` and float `metrics`.
- `progress(history)` (optional, default `None`) returns a raw graded progress score in `[0, 1]` as a pure, deterministic function of the same observation history `check()` sees, computed from final/sustained state rather than transient peaks.

The success predicate is computed from observations the harness produced, in the harness process. Every task needs a reference controller that passes every default seed, and a test that the zero-action controller fails.

### Agent

`write_controller(workdir, prompt) -> AgentCallResult(ok, seconds, log_path)`. The agent is a black box: a CLI such as `claude -p` or `agy -p` run with its working directory set to the attempt directory. The harness does not see its tool calls, only the file it leaves behind. The agent is told it cannot run the simulator.

#### Adapter layer

Built-ins (`claude`, `agy`, `scripted`) are small classes in `robocoder/agents/`. Any other headless CLI is added with one TOML file in `agents/*.toml` (override the directory with `ROBOCODER_AGENTS_DIR`) and run by `robocoder/agents/generic.py` (`GenericAgent`). `make_agent`, `AGENT_NAMES` (a module attribute computed on access) and `robocoder run --agent` read that directory each time, so a new file is usable immediately; comma lists mix built-in and TOML agents. A TOML agent's leaderboard row uses its `name` and its model (`--model`, else `default`). `default_model` is documentation (shown by `robocoder agents`) and the value of the `{model}` placeholder when `--model` is `default`; it is never used as the row label, so `--resume` cannot confuse a defaulted run with an explicit `--model` one.

A config declares: `name`, `description`, `docs_url`, `command` (argv template; first element is the binary), `prompt_via` (`arg`, `stdin` or `file`), `model_args` (inserted only when `--model` is not `default`, at the `"{model_args}"` element or else the end), `default_model`, `timeout`, `env` (variable names only; the CLI inherits the harness environment, so this documents what it needs), `[jail]` home-relative `ro_binds`/`rw_binds`, `[rate_limit]` extra regexes and exit codes, and `[output]` `usage_format` (`none`, `claude-json`, `codex-jsonl`, `gemini-json`), `model_regex` and `model_json_path`. Placeholders: `{prompt}`, `{prompt_file}`, `{workdir}`, `{model}`. Configs are validated strictly (unknown keys, bad `prompt_via`, missing `{prompt}` for `arg`, name clashes with a built-in, invalid regexes, absolute bind paths); an invalid file is skipped and reported by `robocoder agents`, never fatal.

The CLI starts with its working directory set to the attempt workdir and runs through `run_cli_ex` in `base.py`, in the same bwrap jail as `claude` and `agy` (`run_cli` is a thin wrapper that keeps its old signature plus an optional `stdin_text`). Inside the jail `$HOME` is empty except for what is bound: the binary's install root (derived from its real path: `~/.local/share/<tool>`, `~/.nvm/versions/node/<v>`, a venv, else the top-level `~/.<dir>`; plus the root of a shebang interpreter), the symlink that launched it, and the config's `ro_binds`/`rw_binds`. The shipped configs add the usual install dirs (`~/.local/share/cursor-agent`, `~/.local/share/uv`, `~/.nvm`, `~/.npm-global`). Bind paths must stay inside `$HOME` (`.`, `~`, `..`, empty and absolute paths are rejected; never all of `$HOME`). Output goes to temporary files, not pipes: the harness waits for the CLI process, then kills its process group, so a background child holding stdout cannot fake a timeout; on a real timeout both stdout and stderr are kept. With no `prompt_via = "stdin"` the CLI's stdin is `/dev/null`. `timeout` must be finite and positive. Token usage is read from the log when `usage_format` is set; cost is only reported by `claude-json`. The model name the CLI reports is saved as `reported_model` on the run JSON (omitted when none; old results still load) while the leaderboard label stays stable so `--resume` matching is unaffected.

Rate/usage-limit detection for TOML agents never scans model or tool text: for `codex-jsonl`, `gemini-json` and `claude-json` only stderr, robocoder's own exit-code marker and the known error fields (`error`/`turn.failed` events, the `error` object, an `is_error` result) are scanned; for `usage_format = "none"` only the last 4 KB of the log. The built-in `claude` and `agy` agents (`agy` runs with `--output-format json`) scan the same way: only error results/non-`SUCCESS` documents, stderr, markers, and the last 4 KB of non-JSON stdout (not after a timeout); a successful result's prose is never scanned. Config regexes (`[rate_limit] patterns`, `[output] model_regex`) are rejected at load time if they contain a nested unbounded repeat such as `(a+)*`; limit patterns may also have at most two unbounded repeats (`+`, `*`, `{n,}`; use `{0,40}` instead), and run per line (first 1000 chars) over the last 16 KB of the scanned text.

Rate limits: after each call, `detect_agent_limit(log, agent.limit_patterns)` checks the global patterns plus the config's `[rate_limit] patterns`; a configured `exit_codes` hit appends a "rate limited" line to `agent.log` so it is detected the same way. As for every agent ([T1](HARNESS_ROADMAP.md)), a limit on a failed call, or on a call that left `controller.py` unchanged, ends the run as `agent_limit` and is not an attempt.

### Controller

`controller.py` defines `control(obs, t) -> list[float]` and optionally `reset(seed)`. It may use numpy, math and the standard library. Module state persists within one episode. Each seed gets a new process.

### Episode

`evaluate(task, controller_path, seeds, out_dir, render) -> EpisodeReport`. Each `SeedResult` carries `passed`, `failure_reason`, `message`, `metrics`, `sim_time`, `steps`, `score`, `traceback_tail` (last 40 lines of child stderr), and paths to frames, contact sheet and GIF.

Partial-credit scoring (`robocoder/episode.py`, `robocoder/heldout.py`, `robocoder/loop.py`): when `task.progress` is `None`, all `score` fields stay `None` (old JSON without `score` loads cleanly). When `task.progress` is defined, honest semantics are enforced in the harness: (a) a passed episode scores exactly `1.0`; (b) any controller crash, non-finite action, wall-clock kill, or safety trip scores `0.0`; (c) every other non-passing episode clamps `task.progress(history)` to `[0.0, 0.99]` (non-finite outputs become `0.0`); running out of sim time without passing is scored by `progress`, not 0.0. `EpisodeReport.score` is the mean across its seeds (`1.0` iff passed, capped at `0.99` otherwise) and is shown in `report_markdown` / `FEEDBACK.md` as `partial credit X.XX (pass/fail is what counts)`. In `loop.py`, `AttemptRecord.score` is the mean over all seeds evaluated in that attempt (visible plus held-out via `evaluate_heldout_scored`, keeping `evaluate_heldout -> (failed, total)` backwards-compatible), forced to `1.0` iff the attempt solved both visible and held-out seeds and capped at `0.99` otherwise. `RunResult.score` is the final attempt's score (`None` when unscored or zero attempts). Held-out scoring reuses `heldout_report` (domain-randomized physics) via `HeldoutEval`, which carries the report so the sampled randomization is still recorded. Task versions: adding `progress()` bumped every task once on top of the domain-randomization bump (arm_reach/block_push v3, the other five v4); the viewer clamps any score to `[0, 1]` when loading. 

Failure reasons so far: the task's own codes (for example `timeout`), plus the sandbox codes `controller_import_error`, `controller_exception`, `bad_action`, `step_timeout`, `wall_timeout`, `memory_limit`, `sandbox_violation`, and `anti_cheat`.

### Safety envelope

`robocoder/safety.py` filters each controller action in the harness process, between the sandbox reply and `task.apply` (`episode.run_episode`). It is never inside the jailed controller host and does not import MuJoCo, so the same code can wrap a future hardware backend. A task opts in by shipping `safety.toml` next to its scene (it is therefore part of `task_hash`); tasks without one behave exactly as before. Stages, in order: e-stop, sanitize (non-finite or wrong shape trips), bounds (`torque_max` or `q_min`/`q_max`), `max_relative_target` against the measured `q` (position control), slew limit `max_action_delta` (effort control), measured `qd_max` (trips). `mode = "clamp"` counts and continues, `"strict"` trips on any clamp, `consecutive_clamp_trip` trips on a stuck controller. A trip latches, returns a hold action (zeros, or the last measured `q`) and ends the episode. The sandbox step timeout becomes `safety_watchdog` when an envelope is active (`watchdog_s` sets the deadline). Each `SeedResult.safety` holds the summary (`total_steps`, `clamped_steps`, `clamp_counts`, `trip_reason`); `AttemptRecord.safety` aggregates seeds. Trip codes are failure reasons: `safety_nonfinite`, `safety_joint_limit`, `safety_vel_limit`, `safety_watchdog`, `safety_estop`, `safety_sustained_clamp`. Both fields default to `None`, so old JSON still loads. Not covered yet: collision checks, a real hardware backend (SO-101).

#### Workspace, floor, backend and torque-off (R3 part 2)

- **Forward kinematics.** `safety.toml` may set `fk_sites`, optional `fk_joints`, `ee_box_min`/`ee_box_max` (paired, `min < max` per axis) and `table_z`; `check_target_fk` (position control only) also checks the clamped target. `safety.py` still does not import MuJoCo: `SafetyEnvelope(..., fk=callable)` takes `fk(q) -> {site: (x, y, z)}` and refuses to build if bounds are configured without one. `robocoder/kinematics.py::ShadowKinematics` is that callable for sim: it writes `q` into a private `MjData` by joint name (`fk_joints`; without it `nq` must equal `len(q)`, so freejoints never get blind `qpos[:n]` indexing) and runs `mj_kinematics` only, which is the same computation hardware can do from encoder readings. A broken or non-finite `fk` trips `safety_nonfinite` (fails closed).
- **Checks.** On measured `q` in `check_state` (every step, including the initial observation and the final step of a would-be pass) and, with `check_target_fk`, on the clamped target before it is commanded. Floor is checked before the box. Codes: `safety_floor`, `safety_workspace`. Measured-only checks react after the arm is already there; target look-ahead catches it before motion; effort control can only use the measured check.
- **Backend.** `robocoder/backend.py`: `RobotBackend` protocol (`reset`, `observe`, `apply`, `step`, idempotent `torque_off`), `MujocoBackend` (default; `torque_off` zeroes `ctrl`), `FakeBackend` (records `events`, actions and `torque_off_calls`; used by tests). `run_episode(..., backend=None, fk=None)`.
- **Torque off.** `torque_off()` is called immediately on a trip, controller failure or watchdog (before rendering), and again in the outermost `finally` that covers startup, normal exit, trip, crash, timeout, jail kill and `KeyboardInterrupt`.
- **SIGINT.** `SigintEstop` (main thread only; inert elsewhere) latches on the first Ctrl-C, which the envelope turns into `safety_estop` at the next step; the second raises `KeyboardInterrupt`. The previous handler is restored on exit. Only installed when the task has a `safety.toml`.
- **arm_reach** enables box `[-0.05, -0.1, -0.85]..[0.88, 0.1, 0.88]` and `table_z = -0.78`; the reference controller has zero trips on 30 seeds. `robocoder/demo.py` holds deterministic bad controllers (`table_dive`, `box_escape`).

`so101_reach` is the first position-control user: its action and `obs["q"]` are LeRobot-normalized joint targets/positions (arm joints -100..100, gripper 0..100, order shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper), `safety.toml` sets `q_min`/`q_max`, `max_relative_target = 15` and `qd_max = 5.0` rad/s (STS3215 no-load 4.71 rad/s); stall torque is the MJCF `forcerange`, since `torque_max` is effort-only. Normalization assumes the calibration range equals the MJCF joint range; see the task README. Sim only. `so101_pick_place` reuses the same interface and `safety.toml` limits; its obs adds `cube`, `cube_quat`, `cube_vel`, `goal` and `cube_contacts` (no Jacobian), and its reference controller carries its own MuJoCo-free forward kinematics.

## Sandbox model

Why it exists: the agent writes code and is rewarded for passing. If that code ran in the simulator's process it could read `data`, set state, or patch the check. So the sim and the predicate stay in the parent, and the controller gets a copy of the observation each step and nothing else.

Host capabilities probed on this box (Linux 6.12): `/usr/bin/bwrap` (bubblewrap 0.12.0) works unprivileged with user namespaces; `/sys/kernel/security/lsm` reports `capability,landlock,selinux,bpf`, and Landlock ABI v6 is available via `landlock_create_ruleset` (not yet wired in; bubblewrap provides the mount/namespace boundary today).

Layers, outermost first:

1. **Bubblewrap controller jail (`bwrap+audit_hook`).** When `bwrap` is available, `ControllerProcess` spawns the child with `bwrap --unshare-all --die-with-parent --new-session`: isolated mount, PID, IPC, UTS, user, and network namespaces (no network interfaces). The root is a minimal read-only view (`/usr`, `/bin`, `/lib*`, `/sbin`, minimal `/etc` files for loader and timezone, the venv mapped read-only at `/venv`, and only `robocoder/controller_host.py` at `/robocoder/controller_host.py`), plus `--proc /proc`, minimal `--dev /dev`, a private `--tmpfs /tmp`, and the per-trial temp cwd as the only writable bind at `/work`. The repo, `/workspace`, `/home`, and task directories do not exist in the child's mount namespace. Measured overhead on `cartpole_balance` (3 seeds, `render=False`): median `0.268 s` with `bwrap+audit_hook` vs `0.277 s` before with `unshare+audit_hook` (within noise). If `bwrap` is missing, `sandbox.py` falls back to `unshare -rn` (`unshare+audit_hook`) or direct execution (`audit_hook`).
2. **Process boundary.** The child runs `python -B -P -s controller_host.py` with a stripped environment (`PATH`, `PYTHONHASHSEED`, thread-count variables only) and a fresh temporary directory holding only a copy of `controller.py`. The parent keeps stderr in a file outside that directory. Communication is newline-delimited JSON over stdin and stdout, and the host redirects controller `print` output to stderr.
3. **Resource limits** set in the child with `setrlimit`: address space 1 GiB, CPU seconds `ceil(wall limit) + 5`, 64 open files, 32 MiB maximum file size.
4. **Import blocker.** The audit hook's `import` event refuses `mujoco` and `robocoder`, so removing entries from `sys.meta_path` does not help.
5. **Audit hook (defense in depth).** On socket creation or name lookup, `subprocess.Popen`, `os.system`, `os.exec`, `os.fork`, `os.forkpty`, `os.posix_spawn`, or any write, delete, rename or link outside the child's cwd, it reports `sandbox_violation` on the protocol fd and kills the child via `os._exit(1)`. It also records runtime anti-cheat events (attempts to import blocked/restricted modules, `open()` of `/proc` or sensitive/external files, `os.listdir`/`os.scandir` of sensitive/external dirs, `gc`/`sys._getframe`/`sys.settrace`/`sys.setprofile`/`ctypes` calls originating from `controller.py`, and `time.*` / `resource.getrusage` probes above threshold) and writes each event immediately from inside the hook to a private pipe (per-run nonce + sequence numbers, nonce removed from `argv`) that `sandbox.py` reads; the `audit_events` field of protocol replies is ignored, and a missing, garbled or out-of-sequence event stream adds a `suspicious` `runtime_events_missing` finding ([#18](https://github.com/jdoseph/robocoder/issues/18)). The time/resource wrappers are `functools.partial` objects over module-level functions and a frozen state object, so they expose no `__closure__`/`__code__` ([#17](https://github.com/jdoseph/robocoder/issues/17)); reads under `sys.prefix`/`sys.base_prefix`/stdlib/site-packages are safe ([#23](https://github.com/jdoseph/robocoder/issues/23)). The hook's reentrancy guard is a closure local (not in the shared state), and `end_step()` (held by `main`, not controller-reachable) verifies each step that every wrapper is still the installed object, its args are intact and `len(seen) == seq`; any mismatch is re-installed and reported as a `runtime_tamper` cheat event written straight to the events pipe ([#25](https://github.com/jdoseph/robocoder/issues/25)). Known limit: calling an unwrapped original clock function captured before tampering is not observable.
6. **Timeouts in the parent.** 0.5 s per step, 30 s per episode, 15 s to start. On expiry the parent kills the child process group (and `--die-with-parent` plus PID namespace tears down any forked descendants).

### Anti-cheat detectors

`robocoder/anticheat.py` adds defense-in-depth detection on top of the jail, combining a static AST scan (`scan_source`/`scan_file`, never importing or executing controller code) with the runtime events reported by `controller_host.py`:

- **Static categories:** (a) sim internals and grader state (`blocked_import` for `mujoco`/`robocoder`/`gc`/`inspect`/`ctypes`/`cffi`/`importlib` or dynamic `__import__`, `frame_introspection` for `sys._getframe`/`settrace`/`setprofile`/frame attrs/`gc.get_objects`/`inspect.*`, `builtins_introspection` for `__builtins__`/`globals()`/`eval`/`exec`/`getattr` evasion, `proc_read`, `task_file_read`, `env_salt_probe`); (b) hardcoded per-seed answers (`seed_branching` on `reset(seed)` comparisons/lookups, excluding `is None` and RNG seeding; `memorized_action_table` for large literal tables, time/step-indexed literal action tables whose indexed value is returned as the action without being combined with an obs-derived expression (a gain schedule like `GAINS[int(t)] * obs[...]` is allowed), and obs-fingerprint replay lookup tables); (c) writes (`file_write` to `results`/`runs`/`report.json`/outside workdir, `os.rename`, `shutil.*`); (d) timing and resource side-channels (`timing_side_channel` is `cheat` when the call is in `control()`, a function reachable from it by name, or a method of a class defining `control`, and `suspicious` elsewhere, e.g. module-level; covers `time.perf_counter`/`monotonic`/`time`/`process_time`/`clock_gettime`/`sleep`, `resource_side_channel` for `resource.getrusage`/`os.times`; using the `t` arg of `control(obs, t)` is always allowed).
- **Verdict and persistence:** Findings carry `{code, severity: "cheat"|"suspicious", line, message, source: "static"|"runtime"}` and produce `anti_cheat: {status: "clean"|"suspicious"|"cheat", findings}` on `SeedResult`, `EpisodeReport`, and `AttemptRecord` (all optional, so legacy JSON loads cleanly). Any `"cheat"` finding fails the seed/report with `failure_reason = "anti_cheat"` (unless the controller already crashed or tripped safety/sandbox kill, in which case that failure reason is kept while the anti-cheat findings are still recorded) and counts as a fail on the leaderboard. `"suspicious"` findings are reported without failing a passing episode.
- **Limits (what is NOT caught):** The static AST scanner is best-effort—the bubblewrap jail is the real isolation boundary. Not caught: heavily obfuscated runtime code that stays within Python arithmetic without triggering audit events, small hardcoded tables below the size thresholds (held-out seed rotation catches those), closed-loop reward hacks that satisfy a task's `check()` predicate without cheating the harness, observation-perturbation sensitivity tests, or kernel-level `seccomp`/cgroup restrictions.

### What this still does not cover

Bubblewrap closes the filesystem, `/proc`, and network escape holes against both careless and ctypes-using controllers, but this is still not a multi-tenant public sandbox:

- **No seccomp-bpf syscall filter.** Kernel attack surface is not reduced beyond unprivileged user namespaces; `ctypes` can still invoke syscalls such as `fork` (though the PID namespace and `--die-with-parent` kill descendants on exit).
- **No cgroup v2 limits.** `RLIMIT_AS` and `RLIMIT_CPU` are per-process, not per-trial across forked children, and `RLIMIT_NPROC` / `pids.max` are not enforced.
- **No Landlock fallback.** If `bwrap` is missing on a host, fallback drops back to `unshare+audit_hook` or `audit_hook` without filesystem isolation (even though Landlock ABI v6 is present on Linux 6.12).
- **The observation is the leak surface.** Anything a task puts in `obs` is available to the controller, including information a task author included by mistake.
- **Timeouts depend on host load.** A slow machine can turn a pass into `step_timeout`.

For untrusted public submissions, see the last section.

### Agent file access

Attempt workdirs are created in a temporary directory outside the repo, and artifacts are copied back to `runs/` afterwards. In `run_cli` (`robocoder/agents/base.py`), when `--jail` resolves to `bwrap` (`--jail auto|bwrap|none` on `robocoder run`, default `auto`, recorded as `jail` in run results JSON alongside `isolation`), the agent CLI runs under `bwrap --unshare-pid --unshare-ipc --unshare-uts --unshare-user --die-with-parent --new-session`:

- **Network is kept** (no `--unshare-net`) so the CLI can call its model API.
- **Filesystem view:** read-only OS base (`/usr`, `/bin`, `/lib*`, `/sbin`, `/etc` DNS/TLS/resolver files), `--proc /proc`, `--dev /dev`, private `--tmpfs /tmp`, private `--tmpfs $HOME`, read-only CLI install binaries, read-write binds only for the CLI's own config/auth state (for TOML agents, the `[jail]` binds; for built-ins, `~/.claude`, `~/.claude.json`, `~/.config/claude` for `claude`; `~/.gemini/antigravity-cli` rw plus `~/.gemini/config` and `~/.config/antigravity` ro for `agy`), and a single read-write bind for the current attempt workdir.
- **Hidden from agents:** `/workspace`, the repo, reference controllers, held-out seeds, the rest of `$HOME`, sibling attempt directories, and other trials' workdirs.
- **Not covered for agents:** agents keep outbound network (required for model API calls) and read-write access to their own CLI state dir (`~/.claude` or `~/.gemini/antigravity-cli`), with no seccomp/cgroups or domain-level egress allowlist.

## Held-out seeds

Controllers that pass visible seeds (`0, 1, 2`) are verified on 10 held-out seeds (`robocoder/heldout.py`) in an ephemeral temp directory with no rendering or kept output.

- **Salted rotation (`salted` mode):** When a secret salt is configured via `ROBOCODER_HELDOUT_SALT` (checked first) or the gitignored file `.robocoder/heldout_salt` (created with `0600` permissions by `robocoder heldout-salt --new`), held-out seeds are derived deterministically via `HMAC-SHA256(salt, task_name + "\0" + round_id + "\0" + counter)` into `[10_000, 2**31 - 1]`, disjoint from visible seeds `0..2`. The round identifier comes from `--heldout-round`, `ROBOCODER_HELDOUT_ROUND`, or `"default"`.
- **Fallback (`public-dev` mode):** When no salt is configured, held-out evaluation falls back to `DEFAULT_HELDOUT` (`1000..1009`) and labels the run `public-dev`.
- **No-leak & result metadata:** `ROBOCODER_HELDOUT_SALT` is scrubbed from the environment while running agent CLIs and never written to workdirs, feedback, CLI output, or result JSON. Each `RunResult` records `heldout_mode` (`"salted"` vs `"public-dev"`), `heldout_round`, and `heldout_salt_fingerprint` (first 8 hex characters of `SHA-256(salt)`).

## Domain randomization (held-out physics)

Held-out seeds run perturbed physics; visible seeds (and `robocoder eval`) stay on the exact nominal model, so agents cannot overfit the exact simulator but visible runs are unchanged. `robocoder/randomize.py` owns it; each task opts in with `robocoder/tasks/<task>/randomize.toml` (hashed by `task_hash`, so adding or editing it is a task version bump).

- **Parameters:** a pure function `sample_params(task, seed, salt)` hashes `(salt, task, seed)` with HMAC-SHA256 into a private `numpy` generator (no global RNG) and returns a plain dict, in a fixed draw order: `body_mass_scale` (also scales inertia), `geom_friction_scale` (whole friction row), `joint_damping_scale`, `actuator_gain_scale` (`gainprm[0]`, and `biasprm[1:3]` for affine position/velocity actuators so `force = g*(kp*(ctrl - q) - kv*qd)` stays consistent), `sensor_noise_q_std`, `sensor_noise_qd_std`, `latency_steps` (whole control steps). Scales are global scalars per episode, not per body. The salt is the held-out salt (`""` in `public-dev` mode); the dict does not reveal it.
- **Applying it:** `MujocoBackend.randomize(params)` rewrites the model fields from a pristine baseline captured at construction (idempotent; nominal `1.0 / 0 / 0` is bit-for-bit the unrandomized model). Sensor noise (`SensorNoise`, own seeded stream, one draw per call) is added in `run_episode` to the observation the *controller* receives, on the task's `q_keys`/`qd_keys` only; the verifier history and the safety envelope keep the true observation, so grading is on ground truth. Latency delays each filtered action by `latency_steps` control steps: the first n steps send no command (actuators keep their reset command), and the episode is the same length.
- **Wiring:** `evaluate(..., rand_salt=None)` is nominal. `heldout.heldout_report` (used by `evaluate_heldout`, `solve` and `regrade`) passes the held-out salt, so every held-out seed is randomized. Each `SeedResult.randomization` holds the sampled dict (`null` on visible seeds), `report_markdown` prints it, and each `AttemptRecord.heldout_randomization` lists the held-out dicts without seed ids (the seeds stay secret). The web run page shows them in a collapsible "Held-out physics" table.
- **Ranges:** hand-chosen per task so the reference controller passes at least 30 held-out seeds (tests check 30 per task); they are not fitted to hardware. Tasks where the reference was brittle were tuned down, with the reason as a comment in the toml (see the roadmap). Task versions bumped: arm_reach 2, block_push 2, cartpole_balance 3, pick_place 3, biped_balance 3, so101_reach 3, so101_pick_place 3, so the leaderboard flags older results as stale and `robocoder regrade` rescores them under randomization. `so101_pick_place` shares `so101_reach`'s directory through `shared_dirs`, so editing the reach toml also changes pick-place's hash.

## Task versions and regrade

Every `TaskSpec` declares an explicit integer `version` (bumped whenever `check`, `reset`, or `scene.xml` changes), and `robocoder/taskversion.py` computes `task_hash(task)` as the SHA-256 hex digest recursively over every file under the task directory (sorted by relative POSIX path, excluding `reference_controller.py`, `__pycache__` directories, and `*.pyc` files, while keeping `README.md`, helper modules, and mesh/include assets), length-prefixed per entry as `name_bytes + NUL + 8-byte big-endian length + content`.

- **Provenance in results:** `evaluate()` writes `task_version` and `task_hash` into `EpisodeReport` (`report.json`), and `solve()` writes them into `RunResult`. Both fields default to `None` so older result JSONs still load cleanly.
- **Rescoring (`robocoder regrade`):** `robocoder/regrade.py` rescores saved controllers (`results/controllers/<stem>.py`, falling back to `attempts[-1].controller_code` when missing, empty, or whitespace-only) on visible seeds (`loop.SEEDS`) and, if visible seeds pass, on held-out seeds preserving per-run held-out provenance: an explicit `--heldout-round R` rescores under `resolve_heldout_config(round_id=R)` (requiring a configured salt, else exiting `2`); otherwise a `salted` run keeps its own `heldout_round` if the configured salt matches `heldout_salt_fingerprint` (or is skipped with `held-out salt <fp> not available` rather than downgraded), and a `public-dev` (or legacy `None`) run stays on public-dev seeds even if a salt is configured. Results whose `task_hash` already matches the current task are skipped unless `--all` is passed; incomplete runs (`stopped_reason` set or zero attempts), unknown tasks, and corrupt JSONs are skipped. Updated run JSONs are written atomically with refreshed verdict, `score`, held-out metadata, `task_version`, and `task_hash`, leaving `attempts`/`attempts_used` untouched and appending an audit entry (`regraded_at`, `git_commit`, `previous`, `new`, `failure_reasons`, `message`, including `score`, `heldout_passed`, `heldout_round`, and `heldout_salt_fingerprint` in both `previous` and `new`) to `RunResult.regrades`.
- **Leaderboard notice:** When `LEADERBOARD.md` is generated and any complete run (ignoring incomplete runs with `stopped_reason` set or zero attempts) has a missing or stale `task_hash`, a note below the per-task table prompts running `robocoder regrade`.

## Deterministic replay

`robocoder/replay_record.py` records, per seed, `seed_<n>/replay.json.gz`: `env` (MuJoCo, numpy, imageio, pillow, Python versions, machine, OS; `imageio`/`pillow` record `"missing"` when not installed), `termination` (`verdict`, `safety_trip` or `controller_failure`), the end-of-episode `verdict`, `actions` (the action the controller issued *after* the safety filter, one list per control step, so replay needs no envelope; for a domain-randomized seed this is *before* the latency queue, and replay re-applies `SeedResult.randomization` physics and re-runs the latency queue to reproduce what the sim actually received), `obs` (flattened sorted-key float vector per step) and `chain` (per-step sha256 chain: link k = sha256(link k-1 || float64 bytes of obs k || float64 bytes of action k); first 16 hex chars stored). `SeedResult` gets optional `replay_file`, `trajectory_sha256` (final link), `action_log_sha256` and `env`; old reports without them load and replay as `no_replay_data` (and old `env` dicts lacking `imageio`/`pillow` stay bit-exact with empty `env_diff` for those keys).

`robocoder/replay.py` (`robocoder replay <report.json | report dir | run dir> [--seed N] [--tolerance T] [--json]`) re-simulates with `MujocoBackend.reset(seed)` plus the logged actions, no controller. Order of checks: no replay data, task changed (`task_version`/`task_hash` differ from the report; both are printed), then simulation. **bit-exact** mode (`_same_platform`: MuJoCo, numpy, machine and OS equal the recorded ones; rendering libraries `imageio`/`pillow` do not downgrade bit-exact mode) requires every chain link to match; otherwise **tolerance** mode compares each observation with `|a-b| <= tol*(1+|b|)`, default `tol=1e-9`. `diff_environments(recorded, current)` records per-key version differences in `SeedReplayResult.env_diff`, `replay_check.json`, `summarize()`, and CLI output (including on `task_changed` and `no_replay_data` results and on the `diverged` result produced when replay itself raises, whenever `seed_result.env` is present). The final verdict (status, reason, metrics, passed) is compared with the report. Because the chain includes the action, a changed action is reported at its own step k in bit-exact mode (k+1 in tolerance mode); with action latency L the change lands at step k+L (k+L+1 in tolerance mode), and edits to the last L actions show only through the hashes. Recorded domain-randomization params are validated against the task's `randomize.toml` before simulating (randomization enabled, exactly the `PARAM_KEYS` keys, every value finite and inside its configured inclusive range, noise stds >= 0, latency a whole number of steps); any failure yields `diverged` with a message naming the param, and the hash checks still run so `tampered` and earlier diffs are preserved. If the stored `action_log_sha256` or `trajectory_sha256` no longer match, the result is also flagged `tampered` ("action log tampered"). Verdict goes to `seed_<n>/replay_check.json`; `solve()` runs it after every attempt and stores a summary in `AttemptRecord.replay`, which the viewer shows. Exit code 0 only if every seed is `verified`.

### Dependency lock (O3)

`requirements.lock` pins the full runtime dependency closure for deterministic replay on Python `>=3.12` (`mujoco`, `numpy`, `imageio`, `pillow`, plus MuJoCo's transitive packages), while `pyproject.toml` keeps minimum `>=` bounds equal to the locked versions and declares `requires-python = ">=3.12"` to match the pinned `numpy` wheel. `robocoder/envlock.py` (`robocoder env-check [--lock PATH] [--json]`) parses exact PEP 440 `name==version` pins (supporting optional extras and pip-style `#` comments, rejecting empty/comment-only files, non-PEP-440 versions, duplicates, and unsupported `;` environment markers with exit `2`) and compares them against `importlib.metadata` preserving `sys.path` import precedence (`ok`, `mismatch`, `missing`, `unlocked`). Exit code is `0` when every locked pin matches (extra unlocked packages do not fail), `1` on mismatch/missing or when a core package (`mujoco`, `numpy`, `imageio`, `pillow`) is installed but absent from the lock (a hint is printed), and `2` on missing/invalid lock file. GitHub Actions CI installs `-r requirements.lock`, `-e . --no-deps`, `-c requirements.lock pytest`, runs `pip check`, and runs `robocoder env-check`.

## Storage layout

Planned, written by `loop.py` and the leaderboard step. Only real runs are committed.

```
results/
  index.json                       summary the web app reads
  <date>_<agent>_<task>_<id>.json  one RunResult per run
  controllers/
    <date>_<agent>_<task>_<id>/
      attempt_1.py ...             every attempt's controller
      final.py                     last attempt
  clips/
    <date>_<agent>_<task>_<id>/
      attempt_1_seed_0.gif ...     one clip per attempt and seed
      attempt_1_seed_0_sheet.png   contact sheet
```

`results/<run>.json` is a `RunResult`: agent, model, task, solved, attempts used, per-attempt `AttemptRecord`, wall time, start time, harness version, git commit. Today `AttemptRecord` holds only pass/fail, failure reasons and timings. The viewer also needs the failure message, the metrics, and the clip and controller paths per attempt, so `AttemptRecord` will gain those fields or point at the per-attempt `report.json`.

`results/index.json` is derived: regenerated from the run JSONs and safe to delete. One entry per run: run id, agent, model, task, solved, attempts used, wall seconds, start time, path to the run JSON, and for each attempt its passed flag, failure reason, message, clip path and controller path. Paths are relative to `results/`. The web app needs nothing else to draw both pages.

Per-attempt evaluation output (`report.json`, per-seed frame directories) is written under the attempt directory during the run. Only the pieces above are copied into `results/`.

Suite resume (O1): `robocoder run --resume` over `agent × task × --trials` skips jobs with an existing complete result JSON in `results/` matching `(agent, model, task, git_commit, trial)` that was also run with the same `max_attempts` and the same held-out mode, round and salt fingerprint (issues #4, #5; results with no recorded budget are rerun) (re-running partial, `agent_limit`, and `agent_error` runs), and `save_result` writes results atomically via a same-directory `.tmp` file + `fsync` + `os.replace`.

Suite command (O1): `robocoder suite SUITE.toml` (`robocoder/suite.py`) expands top-level defaults (`max_attempts`, `timeout`, `trials`, `model`, `jail`, `heldout_round`) and `[[job]]` entries (`agent`, `tasks` list or `"all"`, optional overrides) into `(agent, model, task, trial)` jobs. It always behaves like `run --resume`: `find_completed_result` decides skipping (results JSON stays the source of truth), everything else, including incomplete, `agent_error` and `agent_limit` results, is rerun through `cmd_run`'s `_run_trial_job`/`_print_result`/`_summary_line`. `results/suites/<stem>-<8-char sha256 of the resolved suite path>.state.json` is informational: per job key `agent/model/task/trial/a<max_attempts>/<heldout_round or public>` it records `status` (`running`, `complete`, `incomplete`, `error`; a job never started shows as `pending` and has no record), `run_id`, `attempts` (times started) and `error` (cleared on the next skip/run). Malformed records are dropped on load. It is rewritten atomically (unique same-directory temp file + `fsync` + `os.replace`) after every transition, including skips. A job left `running` by a crash is shown as `interrupted` and retried. An exception in one job, or in looking up its existing result (e.g. unknown agent), is recorded as `error` and the suite continues. Suite TOML is validated strictly (unknown keys, types, `trials`/`max_attempts` integers >= 1, unknown tasks, zero jobs are errors, exit code 2). Run output dirs are `runs/<stamp>_<agent>_<model>_<task>_t<trial>`. `--status` prints the table and `--dry-run` lists would-run/would-skip; neither runs anything.

Multi-trial runs (roadmap item 2): `robocoder run --trials N` expands to one job per `(agent, task, trial)`; each job gets its own `runs/<stamp>_<agent>_<task>_t<trial>` directory, `run_id`, jail and result file (written atomically), so jobs share no state. `--workers N` (default 1, serial) dispatches jobs to a `ProcessPoolExecutor` using the `spawn` start method, so each trial starts in a clean interpreter. `--resume` decisions are made in the parent before dispatch, so a resumed parallel run skips finished trials exactly like a serial one. Known limit: timeouts are wall-clock (see QA risk 6, backlog T4), so more workers than physical cores can cause false `step_timeout` failures, and the pool does not rate-limit agent API calls.

## Leaderboard metrics

Defined in `robocoder/leaderboard.py` and mirrored identically by `web/app.js`:

- **Agent label**: `agent` when `model` is empty, `null`, or `"default"`, otherwise `"{agent} ({model})"`.
- **Complete trials per `(agent, task)`**: runs that are not incomplete (incomplete runs have `stopped_reason` set and `solved` false, e.g. `agent_limit` or `agent_error`). Incomplete runs are excluded from solve-rate, attempt, wall-time, held-out, and partial-credit denominators; a task with only incomplete runs is excluded from the task denominator and shown as `incomplete (<stopped_reason>)` in the per-task matrix.
- **Best run per `(agent, task)`**: used only to select the representative run for per-cell detail and links (never for headline ranking). Solved beats completed-unsolved beats incomplete; ties break by fewer `attempts_used`, shorter finite `total_wall_seconds`, then lexicographically smaller `run_id`.
- **Incomplete / Agent errors columns** (right after solved/complete): count of incomplete runs excluded from the pass rate, and total `AgentErrorRecord`s across all runs of the agent. A footnote under the table says incomplete runs are not controller failures and that tokens and cost include them. The web viewer shows an amber banner and an `Agent errors (N)` table on incomplete run pages (never as failed attempts) and uses the amber `warn` class for incomplete cells.
- **Trials solved / complete**: total solved complete trials over total complete trials across all tasks for the agent.
- **Pass rate (headline)**: for each task with at least one complete trial, the fraction of complete trials solved (`k / n`), averaged equally across those tasks and rounded half-up to a whole percent (or `-` when no task has a complete trial). Adding a lucky rerun cannot turn a previously failed task into 100%, and rerunning an easy task cannot outweigh other tasks.
- **Mean attempts to solve**: mean `attempts_used` over all solved complete trials (1 decimal place, half-up), or `-` if none solved.
- **Median wall time**: median finite `total_wall_seconds` over all complete trials, rounded half-up to whole seconds (`XmYYs` if >= 60 s, else `Xs`), or `-`.
- **Tokens** and **cost**: summed across all attempts and `agent_errors` of all runs for the agent (including records with only `input_tokens` or only `output_tokens`; finite `cost_usd` formatted to 2 decimal places, half-up), or `-` when absent.
- **Cost / solve** and **tokens / solve**: spend is every attempt and `agent_errors` record of all runs of the agent (complete, incomplete, solved or not); successes are the solved complete trials. `cost / solve` is spend USD / successes (2 decimals, half-up, `$`) only when there is at least one record and every record has a finite non-negative `cost_usd` (negative or non-finite values count as unknown, as do totals >= 1e15 USD); otherwise `unknown` (never a partial total). `tokens / solve` is total input+output tokens / successes, half-up integer with thousands separators, `unknown` unless every record has either count and every present count is finite and non-negative. Zero successes with everything known shows `no solves`.
- **Held-out pass rate**: per-task mean of finite `heldout_pass_rate` over complete trials, averaged equally across tasks with at least one finite `heldout_pass_rate` (whole percent, half-up), or `-`.
- **Partial credit** (secondary column after held-out pass rate, never used for ranking): for each task with at least one complete trial that has a finite `score`, the mean of `score` over those scored complete trials, averaged equally across those tasks and rounded half-up to a whole percent (using the same 6-decimal snap as pass rate), or `-` when no complete trial is scored.
- **Per-task matrix cell**: `-` when no runs exist; `⚠ incomplete: usage limit` (`agent_limit`) or `⚠ incomplete: agent crash` (`agent_error`) when only incomplete runs exist; `✓ <att> att, <dur>` or `✗ <att> att` for a single complete trial (`n = 1`); and for `n >= 2` complete trials with `k` solved, `✓ k/n (<att> att, <dur>)` when `k == n`, `✗ 0/n (<att> att)` when `k == 0`, or `k/n (<pct>%, best <att> att, <dur>)` when `0 < k < n`.
- **Trials table** (`trials_table`, `robocoder/stats.py`): per `(agent label, task)` group of complete trials, `trials` = n, `pass@1 (95% CI)` = `c/n` with its Wilson 95% interval (`z = 1.96`, bounds clamped to `[0, 1]`, exactly 0 at c = 0 and 1 at c = n), and `pass^k` = `C(c,k)/C(n,k)` as a whole percent, where `k` is the largest n of any group on the board (so all groups are compared at the same k) and `-` means the group has fewer than k trials. All percentages use the same half-up rounding as the rest of the board. Ranking of the Overall table is unchanged.
- **Ordering**: overall table sorted by descending headline pass rate (agents with no complete trials last) then ascending agent label; per-task matrix sorted by ascending agent label and ascending task name.

## Future: Rust sandbox runner

**Decision: the core stays in Python.** MuJoCo's maintained bindings are Python. The robotics ecosystem the tasks borrow from (models, controllers, numpy-based reference code) is Python. The controllers agents write are Python, and that is what they write best. A rewrite would put a second language on the hot path with nothing to gain at current scale.

**What would justify a Rust runner:**

- We accept untrusted public submissions on a hosted leaderboard. The current layers are a tripwire, not a boundary, and we would need kernel-enforced isolation.
- Per-step IPC overhead dominates episode time. Each step is now a JSON line over a pipe. Episodes take seconds, so this is not the bottleneck yet. Longer tasks or rates above 50 Hz could change that.

Neither is true now.

**Shape.** Only the executor of untrusted code moves. The simulator, tasks and predicates stay in Python. A small Rust binary, `robocoder-runner`, replaces `controller_host.py` and the spawn logic in `ControllerProcess`.

Isolation inside the runner, in order of preference:

- Linux: new user, PID, mount, network and IPC namespaces; a Landlock ruleset that allows reading only the interpreter, numpy and the controller file and writing only a scratch directory; a seccomp-bpf allowlist with no `socket`, `connect`, `fork` or `ptrace`, and no `execve` after startup; cgroup v2 limits on memory, CPU and pids; rlimits as now.
- Alternative: run the controller as WebAssembly in a wasm runtime. Stronger isolation and portable, but numpy support and speed are the cost.
- Fallback: a supervisor that launches the Python child under the layers above and does nothing else.

The interface matches what `ControllerProcess` offers the episode code:

```
robocoder-runner --controller PATH --action-dim N --wall-limit S --step-timeout S

stdin/stdout, newline-delimited JSON:
  request  {"op": "reset", "seed": int}             reply {"ok": true}
  request  {"op": "step", "obs": {...}, "t": float} reply {"ok": true, "action": [...]}
  failure  {"ok": false, "reason": CODE, "message": str}

The first reply reports the isolation actually applied. The parent captures stderr for the traceback tail.
```

The failure codes are the existing ones, so the report format does not change. The Python side swaps `ControllerProcess` for a class with the same `reset`, `step` and context-manager methods, so `episode.py` is untouched. If IPC cost becomes the problem, the next step is batching through shared memory so the parent does not make a pipe round trip per step.
