# Architecture

Status: the core harness (types, sandbox, episode, render, two tasks, CLI list/eval/reference) exists. The agent adapters, the attempt loop, the leaderboard generator and the web app are specified but not built yet. Sections below say which is which.

## Components

| Module | Role | State |
|---|---|---|
| `types.py` | Frozen dataclasses: `TaskSpec`, `Sample`, `Verdict`, `SeedResult`, `EpisodeReport`, `AttemptRecord`, `RunResult`. Reports and run results have `to_json`/`from_json`. | exists |
| `tasks/<name>/` | `scene.xml`, `task.py` (builds the `TaskSpec`), `README.md` (the brief the agent reads), `reference_controller.py`. Registered in `tasks/__init__.py`. | `cartpole_balance`, `arm_reach` |
| `episode.py` | `run_episode` runs one seed; `evaluate` runs a list of seeds and writes `report.json`; `report_markdown` renders feedback for the agent. | exists |
| `sandbox.py` | `ControllerProcess`: spawns the controller child, JSON-lines IPC, timeouts, failure mapping. | exists |
| `controller_host.py` | The child's entry point. Standalone and stdlib-only. Loads `controller.py`, installs limits, import blocker and audit hook, then serves `reset` and `step`. | exists |
| `render.py` | Snapshots of `qpos`/`qvel` are re-rendered after the episode with EGL into frames, a contact sheet and a GIF. A rendering failure becomes `render_error`, not a crash. | exists |
| `agents/` | `Agent` protocol plus `claude`, `agy` and `scripted` adapters. | directory empty |
| `loop.py` | `solve(task, agent, max_attempts, out_dir) -> RunResult`. | todo |
| `leaderboard.py` | Builds `LEADERBOARD.md` and `results/index.json`. | todo |
| `web/` | Static viewer, see FRONTEND.md. | todo |

## Data flow

One evaluation of one controller on one seed:

1. The harness loads the task's MJCF, calls `task.reset(model, data, rng)` with `rng = default_rng(seed)`, and spawns a fresh controller child.
2. At each control step (50 Hz for both current tasks) the harness calls `task.observe`, appends a `Sample(t, obs)` to the history, and calls `task.check(history)`. If the verdict is not `running`, the episode ends.
3. Otherwise the harness sends a `step` request with the observation and time to the child, reads back an action, validates it (list of the right length, finite numbers), clips it to `action_range`, calls `task.apply`, and steps the physics `1 / (control_hz * timestep)` times.
4. After the loop, frames are rendered from the saved snapshots and a `SeedResult` is built. `evaluate` collects the seeds into an `EpisodeReport` with the SHA-256 of the controller file and the isolation mode used.

One attempt in the planned loop: the agent edits `controller.py` in `attempt_N/`, the harness evaluates it, the report is rendered to `FEEDBACK.md` with frame PNGs beside it, and the next attempt starts from that directory. `solve` stops at the first pass or after `max_attempts`.

## Contracts

### Task

A `TaskSpec` is data plus four functions.

- `reset(model, data, rng)` sets the initial condition and target from the seeded generator. It must be deterministic in the seed.
- `observe(model, data)` returns a dict of floats and lists of floats. This is everything the controller sees. Plain numbers cross the process boundary as JSON.
- `apply(model, data, action)` writes the action into `ctrl` or `xfrc_applied`.
- `check(history)` returns a `Verdict` and is a pure function of the observation history. It must return a non-running verdict once the sample at `t >= time_limit` is in the history. A `Verdict` has `status`, a short `reason` code, a one-sentence `message` and float `metrics`.

The success predicate is computed from observations the harness produced, in the harness process. Every task needs a reference controller that passes every default seed, and a test that the zero-action controller fails.

### Agent (planned)

`write_controller(workdir, prompt) -> AgentCallResult(ok, seconds, log_path)`. The agent is a black box: a CLI such as `claude -p` or `agy -p` run with its working directory set to the attempt directory. The harness does not see its tool calls, only the file it leaves behind. The agent is told it cannot run the simulator.

### Controller

`controller.py` defines `control(obs, t) -> list[float]` and optionally `reset(seed)`. It may use numpy, math and the standard library. Module state persists within one episode. Each seed gets a new process.

### Episode

`evaluate(task, controller_path, seeds, out_dir, render) -> EpisodeReport`. Each `SeedResult` carries `passed`, `failure_reason`, `message`, `metrics`, `sim_time`, `steps`, `traceback_tail` (last 40 lines of child stderr), and paths to frames, contact sheet and GIF.

Failure reasons so far: the task's own codes (for example `timeout`), plus the sandbox codes `controller_import_error`, `controller_exception`, `bad_action`, `step_timeout`, `wall_timeout`, `memory_limit`, `sandbox_violation`.

## Sandbox model

Why it exists: the agent writes code and is rewarded for passing. If that code ran in the simulator's process it could read `data`, set state, or patch the check. So the sim and the predicate stay in the parent, and the controller gets a copy of the observation each step and nothing else.

Layers, outermost first:

1. **Process boundary.** The child is started with `python -P -s controller_host.py`, a stripped environment (`PATH`, `PYTHONHASHSEED`, thread-count variables only), and a fresh temporary directory as cwd that holds only a copy of `controller.py`. The parent keeps stderr in a file outside that directory. Communication is newline-delimited JSON over stdin and stdout. The host redirects the controller's own `print` to stderr so it cannot corrupt the protocol.
2. **Network namespace.** If `unshare -rn true` works on the host, the child runs under `unshare -rn`: a new user and network namespace with no interfaces. The report records `unshare+audit_hook` or `audit_hook`.
3. **Resource limits** set in the child with `setrlimit`: address space 1 GiB, CPU seconds `ceil(wall limit) + 5`, 64 open files, 32 MiB maximum file size.
4. **Import blocker.** The audit hook's `import` event refuses `mujoco` and `robocoder`, so removing entries from `sys.meta_path` does not help.
5. **Audit hook.** On socket creation or name lookup, `subprocess.Popen`, `os.system`, `os.exec`, `os.fork`, `os.forkpty`, `os.posix_spawn`, or any write, delete, rename or link outside the child's cwd, it reports the violation to the parent and kills the child, so it cannot be swallowed. Its state lives in a closure, not in module globals. `unshare -rn` is the real network boundary.
6. **Timeouts in the parent.** 0.5 s per step, 30 s per episode, 15 s to start. On expiry the parent kills the child.

### What this does not stop

The sandbox keeps an honest or careless controller away from the simulator. It is not a defence against a hostile one.

- **Same user, same filesystem.** The child can read any file the harness user can read: the repo, task sources, reference controllers, `results/`. A controller could read `reference_controller.py` and copy it. Only the cwd is private, and it is not enforced as a jail.
- **Audit hooks are a tripwire.** They live inside the process they restrict. Code that reaches `ctypes` or raw syscalls can call `connect`, `fork` or `execve` without raising a Python audit event. Python's documentation says audit hooks are not a sandbox.
- **The import blocker only blocks imports.** A controller can still find loaded modules through object introspection, or load a shared library by path.
- **Limits are per process.** `RLIMIT_AS` does not cap total memory across children, and `RLIMIT_NPROC` is not set. Forking is stopped only by the audit hook, which is the weak layer.
- **No syscall filter, no mount namespace, no PID namespace.** The child can see the parent's `/proc` entry. Whether it can read parent memory depends on the host's ptrace settings.
- **`unshare` is optional.** Where unprivileged user namespaces are disabled, the audit hook is the only network barrier.
- **The observation is the leak surface.** Anything a task puts in `obs` is available to the controller, including information a task author included by mistake.
- **Timeouts depend on host load.** A slow machine can turn a pass into `step_timeout`.

Use the harness on code from agents you chose to run, on a machine you do not mind. For untrusted submissions, see the last section.

### Agent file access

Attempt workdirs are created in a temporary directory outside the repo, and the harness copies the artifacts back to `runs/` afterwards, so an agent started there does not find the repo, reference solutions or held-out seeds by walking up from its cwd. This is not a sandbox. The CLI agents (`claude`, `agy`) use their own file tools, which are not OS-sandboxed: they can still read any path the harness user can read, including the repo by absolute path. Roadmap: run each attempt in a container with only the workdir mounted.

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

## Leaderboard metrics

Defined in `robocoder/leaderboard.py` and mirrored identically by `web/app.js`:

- **Agent label**: `agent` when `model` is empty, `null`, or `"default"`, otherwise `"{agent} ({model})"`.
- **Best run per `(agent, task)`**: solved beats unsolved; ties break by fewer `attempts_used`, shorter finite `total_wall_seconds`, then lexicographically smaller `run_id`.
- **Tasks solved / attempted** and **pass rate**: count and ratio of solved best runs over attempted tasks (pass rate rounded half-up to whole percent).
- **Mean attempts to solve**: mean `attempts_used` over solved best runs (1 decimal place, half-up), or `-` if none solved.
- **Median wall time**: median finite `total_wall_seconds` over best runs, rounded half-up to whole seconds (`XmYYs` if >= 60 s, else `Xs`), or `-`.
- **Tokens** and **cost**: summed across all attempts of all runs for the agent (including attempts with only `input_tokens` or only `output_tokens`; finite `cost_usd` formatted to 2 decimal places, half-up), or `-` when absent.
- **Held-out pass rate**: mean finite `heldout_pass_rate` over best runs (whole percent, half-up), or `-`.
- **Ordering**: overall table sorted by descending pass rate then ascending agent label; per-task matrix sorted by ascending agent label and ascending task name.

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
