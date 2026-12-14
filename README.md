# robocoder

An AI writes the code that drives a robot. robocoder runs that code in a physics simulator, shows the AI what happened, and lets it fix the code and try again until the robot does the job.

In plain words: AI teaches itself to make robots do things inside a video game.

![pick_place reference controller lifting a box over a wall](docs/pick_place.gif)

## How it works

1. You pick a task, such as "balance the pole" or "put the box on the pad".
2. A coding agent (Claude Code, Antigravity, or anything with a CLI) gets the task brief and writes `controller.py`.
3. robocoder runs the controller in MuJoCo across several random seeds. The controller runs in its own sandboxed process and only sees observations, so it can't read or edit the simulator state.
4. The agent gets a report back: pass or fail per seed, a one-line failure reason ("pole angle reached 0.41 rad at t=1.84 s"), metrics, the traceback if it crashed, and rendered frames it can open.
5. Repeat until it passes or runs out of attempts. A pass on the visible seeds is then checked on held-out seeds the agent never sees (rotated per round from a local secret via `robocoder heldout-salt --new` or `ROBOCODER_HELDOUT_SALT`, with `public-dev` fallback), so a controller that memorizes the visible cases doesn't count as solved.
6. Each run is saved as JSON, and the leaderboard ranks agents as robot programmers.

The controller contract:

```python
def control(obs: dict, t: float) -> list[float]:
    ...  # called 50 times per simulated second; return one value per actuator

def reset(seed: int) -> None:  # optional
    ...
```

Controllers may import numpy, math, and the standard library. Each seed runs in a bubblewrap per-trial jail (`bwrap+audit_hook`, with a 1 GiB memory cap, CPU/per-step time limits, no network, and no repo/`$HOME` visibility) plus static AST and runtime anti-cheat checks (`robocoder/anticheat.py`), and agent CLIs also run inside a per-attempt bubblewrap jail (`--jail auto|bwrap|none`).

## Tasks

`robocoder list` prints the ladder: tasks sorted easiest to hardest by tier (`easy`, `easy-medium`, `medium`, `medium-hard`, `hard`, `expert`; the first column is the tier rank). Tasks in the same tier keep registry order. Every brief states exactly what the grader checks.

| rank | task | tier | what the grader checks | reference pass (250 nominal / 250 held-out seeds) | claude haiku, 5 attempts |
|---|---|---|---|---|---|
| 1 | cartpole_balance | easy | pole within tolerance of upright for the whole 10 s | passes all seeds (30+ per set in tests) | not calibrated here (see `results/`) |
| 2 | arm_reach | easy-medium | 2-link arm tip on the target and held still | passes all seeds (30+ per set in tests) | not calibrated here (see `results/`) |
| 3 | block_push | medium | block within tolerance of the goal | passes all seeds (30+ per set in tests) | not run for this table |
| 3 | so101_reach | medium | SO-101 gripper tip on a 3-D target, held still, safety envelope on (sim only) | passes all seeds (30+ per set in tests) | not run for this table |
| 4 | pick_place | medium-hard | box lifted over a wall and set on a pad | passes all seeds (30+ per set in tests) | not run for this table |
| 5 | biped_balance | hard | planar biped stays standing for 8 s through two pushes | passes all seeds (30+ per set in tests) | not run for this table |
| 5 | so101_pick_place | hard | cube picked, placed in the goal zone and released (sim only) | passes all seeds (30+ per set in tests) | not run for this table |
| 5 | cartpole_swingup | hard | cart stays on a 0.8 m rail and the pole is within 0.2 rad of upright for the last 3 s of 14 s, force limit 3 N | 250/250 / 250/250 | harness run: 0/3 solved |
| 5 | block_push_wall | hard | block within 0.05 m of the goal on the far side of a wall, within 20 s (the brief notes the block may also go around a wall end; only the goal distance is checked) | 250/250 / 249/250 | stand-in: 2/3 pass the visible seeds, none solve the held-out check (details in docs/FEATURES.md) |
| 6 | acrobot_swingup | expert | tip at height >= 1.6 m for 1.0 s in a row within 40 s; torque only at the elbow, limit 8 N*m | 250/250 / 250/250 | stand-in: 0/3 solved |

The haiku column is a calibration with 3 trials per task, not a proof that the ladder separates agents. `cartpole_swingup` was run through `robocoder run --agent claude --model haiku --max-attempts 5 --trials 3`. The nested Claude CLI could not log in when the other two were calibrated, so those use haiku as a Claude Code subagent: it reads only the brief and may run `robocoder eval` (3 visible seeds) up to 5 times. That is not the harness loop (no held-out check during the run, no feedback file); its held-out numbers were scored afterwards. Reference counts come from the real sandbox path; the one held-out miss for `block_push_wall` is seed 1057 (block wedged on the wall corner).

Every task ships a reference controller (it passes all seeds in tests; on 250 held-out seeds `block_push_wall` passes 249), and a test that a do-nothing controller fails.

## Leaderboard

See [LEADERBOARD.md](LEADERBOARD.md). Only real runs are recorded in `results/`. Alongside headline binary pass rate, `LEADERBOARD.md` and the web viewer report a secondary `partial credit` column (`100%` only on solved runs, failures capped at `99%`, crashes and safety trips `0%`). A last `leak flags` column (`flagged / audited` runs, `-` for runs predating the audit) shows how many runs had an agent log or workdir touching reference controllers, task sources or held-out seeds; it is evidence only and never affects ranking. The web app in `web/` shows the same leaderboard plus an episode viewer: each attempt's clip, failure reason, controller code, and the diff from the previous attempt. Serve the repo root (`node web/server.mjs`) and open `/web/`.

## Features and videos

Each feature has a short video in `docs/videos/`; [docs/FEATURES.md](docs/FEATURES.md) says what it is and why it exists.

What to build next, ranked: [docs/MUST_HAVES.md](docs/MUST_HAVES.md).

- [Feedback loop](docs/videos/feedback_loop.mp4)
- [Task suite](docs/videos/task_suite.mp4)
- [Sandbox](docs/videos/sandbox.mp4)
- [Episode report](docs/videos/episode_report.mp4)
- [Leaderboard](docs/videos/leaderboard.mp4)
- [Held-out seeds](docs/videos/heldout_seeds.mp4)
- [Held-out seed rotation](docs/videos/heldout-rotation.mp4)
- [Grader audit suite](docs/videos/grader-audit.mp4)
- [Per-trial jail](docs/videos/jail.mp4)
- [Task versions + regrade](docs/videos/task-versioning.mp4)
- [Safety envelope](docs/videos/safety-envelope.mp4)
- [Multi-trial scores](docs/videos/multi-trial.mp4)
- [Suite resume](docs/videos/suite-resume.mp4)
- [SO-101 reach task](docs/videos/so101.mp4)
- [SO-101 pick-and-place task](docs/videos/so101_pick_place.mp4)
- [Safety envelope, part 2: workspace + floor](docs/videos/safety-envelope-2.mp4)
- [Adapters: any coding CLI on the leaderboard](docs/videos/adapters.mp4)
- [Deterministic replay](docs/videos/deterministic-replay.mp4)
- [Cost per success](docs/videos/cost-per-success.mp4)
- [Errored attempts](docs/videos/errored-attempts.mp4)
- [Anti-cheat detectors](docs/videos/anti-cheat.mp4)
- [Leak audit](docs/videos/leak-audit.mp4)
- [Domain randomization on held-out seeds](docs/videos/domain-randomization.mp4)
- [Partial credit](docs/videos/partial-credit.mp4)
- [Playground shell (read-only `#/play`)](docs/videos/playground-shell.mp4)
- [Custom tasks from the command line (`run --spec`)](docs/videos/custom-spec-cli.mp4)
- [Custom spec domain randomization (held-out seeds)](docs/videos/custom-spec-randomization.mp4)
- [`robocoder serve` (guarded local server for the viewer)](docs/videos/serve.mp4)
- [Scoring fixes (clip seed, CPU-time limits, env allowlist, so101 reference)](docs/videos/scoring-fixes.mp4)
- [Pinned environment (dependency lock)](docs/videos/pinned-env.mp4)
- [Task ladder: three harder tasks (cartpole_swingup, block_push_wall, acrobot_swingup)](docs/videos/task-ladder.mp4)
- [Failure feedback (first failure, signal summary, clipping)](docs/videos/failure-feedback.mp4)

Design docs: [architecture](docs/ARCHITECTURE.md), [frontend](docs/FRONTEND.md), [harness roadmap](docs/HARNESS_ROADMAP.md), [competitors](docs/COMPETITORS.md), [QA](docs/QA.md), [harness landscape](docs/HARNESS_LANDSCAPE.md).

Agents working on this repo can verify it with the project skill in `.cursor/skills/verify-robocoder/`.

The core stays in Python because MuJoCo, the robotics tooling, and the controllers agents write are all Python. A Rust runner for untrusted controllers is an option for later, once the leaderboard takes public submissions; [ARCHITECTURE.md](docs/ARCHITECTURE.md) has the trigger and the interface.

## Quickstart

Python 3.12+, CPU only. Rendering uses EGL (`MUJOCO_GL=egl`); without it, reports still have all metrics, just no frames.

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.lock && .venv/bin/pip install -e . --no-deps && .venv/bin/pip install -c requirements.lock pytest
.venv/bin/robocoder env-check                   # verify installed packages match requirements.lock (--json, --lock PATH)
.venv/bin/robocoder list
.venv/bin/robocoder reference                 # every reference controller should pass
.venv/bin/robocoder eval arm_reach my_controller.py
.venv/bin/robocoder run --agent claude --task cartpole_balance,arm_reach --max-attempts 3
.venv/bin/robocoder regrade --dry-run          # rescore saved controllers under current task rules (drop --dry-run to write)
.venv/bin/robocoder spec check my_spec.json     # validate a custom task spec (playground slice 2), run the zero-action gate, print its English description and hash; exit 0 ok, 2 invalid
.venv/bin/robocoder run --spec my_spec.json --agent claude --max-attempts 3   # any task: validate + gate the spec, register it as custom_<hash12> in results/custom_specs/, then solve/grade it like a built-in (also --trials/--workers/--resume)
.venv/bin/robocoder run --agent scripted --task custom_<hash12>              # re-run an already registered custom task by name (also works in comma lists)
.venv/bin/robocoder eval --spec my_spec.json my_controller.py                # grade a controller on a custom task (or: eval custom_<hash12> my_controller.py)
.venv/bin/robocoder replay runs/eval_cartpole_balance   # re-simulate recorded episodes from their action logs; exit 0 only if all verified (--json, --seed N)
.venv/bin/robocoder leak-audit runs/<run_dir>   # scan agent logs and workdirs for reads of reference controllers, task sources, held-out seeds (or pass results/<run>.json; exit 1 if flagged)
.venv/bin/robocoder leaderboard               # rewrites LEADERBOARD.md and docs/index.html
.venv/bin/pytest -q
```

Exit codes for `run` and `suite`: `0` every job solved, `1` at least one job was graded and not solved, `2` nothing failed on merit but at least one job was incomplete (agent error, usage/rate limit, or no graded attempt) or the command was misused (usage error). Failed beats incomplete: a mix of both exits `1`. Rerun incomplete jobs with `--resume` / `robocoder suite`.

## Add a task

Make `robocoder/tasks/<name>/` with:

- `scene.xml`: the MJCF model.
- `task.py`: builds a `TaskSpec` with `reset` (seeded initial state), `observe`, `apply` (action to actuators), and `check` (pass, failure reason, metrics).
- `README.md`: the brief the agent reads: goal, observation keys with units, action meaning and range, success rule, time limit.
- `reference_controller.py`: proof the task is solvable.

Register it in `robocoder/tasks/__init__.py` and add it to the task tests. When you later change `check`, `reset` or the scene, bump the task's `version` and run `robocoder regrade` so saved results are rescored under the new rules.

## Add an agent

Any headless coding CLI is a TOML file. Create `agents/myagent.toml`:

```toml
name = "myagent"
description = "My coding CLI"
docs_url = "https://example.com/docs/headless"
command = ["myagent", "--prompt", "{prompt}", "--yes"]
```

Then check it and run it:

```
robocoder agents                                   # lists adapters; flags a missing binary or an invalid file
robocoder run --agent myagent --task cartpole_balance
```

Optional keys cover stdin/file prompts, a `--model` flag, timeout, jail binds for the CLI's auth directory (its install dir is bound read-only automatically; binds stay inside `$HOME`), extra rate-limit patterns/exit codes (only stderr and known error fields are scanned; patterns with nested `(a+)*` repeats are rejected) and token-usage parsing; `agents/example.toml.disabled` documents all of them. Ready configs for Codex CLI, Gemini CLI, Aider and Cursor agent CLI are in `agents/`. They are written from those tools' public docs (linked in each file) and tested here only against fake CLIs, so verify the flags against your installed version. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#adapter-layer).

To write a Python adapter instead, implement the `Agent` protocol in `robocoder/agents/base.py`: given a work directory holding `TASK.md`, `controller.py`, and `FEEDBACK.md`, edit `controller.py` and return. See `agents/claude.py` for a short example. The agent can't run the simulator itself; the harness owns evaluation, so attempt counts are comparable across agents.

## Prior art

- **Code as Policies** (Liang et al., 2022, [arXiv:2209.07753](https://arxiv.org/abs/2209.07753)): language models write Python that calls perception and motion primitives. It showed code is a good policy format.
- **Eureka** (NVIDIA, 2023, [eureka-research.github.io](https://eureka-research.github.io/)): an LLM writes reward functions, reinforcement learning trains the policy, and training stats are fed back to improve the reward. The LLM never writes the controller.
- **RoboGen** ([robogen-ai.github.io](https://robogen-ai.github.io/)) and **GenSim** ([gen-sim.github.io](https://gen-sim.github.io/)), 2023: LLMs generate new simulated tasks and training data. They expand the task supply rather than test agents.
- **RoboCodeX** (ICML 2024): a multimodal model trained to turn instructions into robot code.
- **CaP-X / CaP-Bench** (2026, [capgym.github.io](https://capgym.github.io/), [arXiv:2603.22435](https://arxiv.org/abs/2603.22435)): the closest neighbor. A benchmark of 100+ manipulation tasks across LIBERO-PRO, Robosuite, and BEHAVIOR that scores models writing robot control code over multiple turns, with RL post-training on top. It is much larger than robocoder.

How robocoder differs: it benchmarks whole coding-agent products (Claude Code, Antigravity) as black boxes editing a file, not bare model API calls. Controllers do low-level continuous control at 50 Hz (forces and joint targets) instead of calling high-level grasp or move primitives. The controller is process-isolated from the simulator, so it can't game the success check. The whole suite runs on a CPU in seconds, so anyone can reproduce a leaderboard row on a laptop.

## Roadmap

- **Microduck.** Pollen Robotics and Hugging Face's Microduck biped has an Apache-2.0 MuJoCo model ([pollen-robotics/microduck_rl](https://github.com/pollen-robotics/microduck_rl)). It loads and runs on CPU with stock MuJoCo (15 position actuators). Holding its STAND pose open-loop falls over, so a "stand up from sitting" task needs a balancing reference controller first. That task is next, with meshes fetched at runtime instead of committed.
- Real hardware: run a passing controller on a real Microduck or a low-cost arm.
- More tasks: stacking, door opening, walking, tasks that need the agent to read frames rather than numbers.
- Hosted leaderboard with submitted runs.

## License

MIT.

### Custom tasks ("any task") from the command line

A spec may carry an optional `"randomize": {"ranges": {"body_mass_scale": [0.8, 1.2], ...}}` section (same parameters as the built-in `randomize.toml`) so held-out seeds run under randomized physics; and `robocoder suite` can list `custom_<hash12>` tasks once registered.

`robocoder run --spec my_spec.json` takes the same spec JSON as `robocoder spec check` (see `docs/design/playground.md`). The spec is validated by `CustomTaskSpec.from_json` and the zero-action gate (invalid: `spec invalid: ...`, exit 2), compiled to `custom_<hash12>` with a generated agent brief (observation table, action, physics, timing, start, success), and run through the normal solve loop: same grading, held-out seeds, anti-cheat, sandbox and results layout as built-in tasks. `--spec` and `--task` are mutually exclusive. The canonical spec JSON is saved as `results/custom_specs/custom_<hash12>.json` (override the directory with `ROBOCODER_CUSTOM_SPECS_DIR`) so `--task custom_<hash12>`, `eval`, `replay`, `regrade`, `leak-audit`, `--workers` processes and the leaderboard can rebuild the task later. Commit that file together with the results that reference it, otherwise those runs show up as graded under unknown task rules. The registry is verified on every load: name must match `custom_` + 12 hex digits, no symlinks (entry, registry directory or its parent), size-limited, re-parsed, the recomputed hash must equal the name, and the zero-action gate is re-run (a planted trivially-satisfied entry is rejected). `reference` and `audit` take built-in tasks only. The brief lists the rig's enforced safety envelope (`arm_reach`). Custom tasks use the rig scene without domain randomization, so held-out seeds share the visible target.
