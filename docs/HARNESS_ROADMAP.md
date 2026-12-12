# Harness roadmap

What exists, and what a serious harness still needs. The marks are meant literally: **done** works and has tests, **partial** exists in a weaker form, **todo** is not there.

Current code: two tasks (`cartpole_balance`, `arm_reach`), the sandboxed controller process, MuJoCo episodes, rendering, and CLI `list`, `eval`, `reference`. The agent adapters, the attempt loop and the leaderboard are in the spec but not in the code.

| Item | Status | Notes |
|---|---|---|
| Sandboxed controller, sim in a separate trusted process | done | Layers and limits in ARCHITECTURE.md. Fine for agents we choose to run, not for hostile code. |
| Typed task contract, reference controller per task | done | Reference controllers pass all default seeds. |
| Failure reasons and feedback report | done | Per-seed table, message, traceback tail, frame paths. |
| Rendering without a GPU | done | EGL, frames, contact sheet, GIF. A render failure does not fail the episode. |
| Reproducible seeds | partial | Reset uses `default_rng(seed)`, the report stores the controller SHA-256, the child runs with a fixed hash seed. Missing: MuJoCo and numpy versions are not recorded in results, and wall-clock timeouts depend on host load. |
| Held-out seeds against overfitting | todo | The agent sees reports for seeds 0, 1, 2 and can fit them. Needed: a secret seed set, scored once at the end of a run and never shown to the agent, with the headline pass reported on those. |
| Token and cost accounting | todo | The agents are black-box CLIs. Record tokens and cost where the CLI reports them, and mark them missing where it does not. Do not estimate. |
| Attempt diffs | todo | Every attempt's controller must be kept, and the viewer diffs consecutive attempts. The loop has to save all attempts, not only the final one. |
| Failure taxonomy | partial | Sandbox codes are fixed and documented. Task codes are free-form (`timeout` so far). Needed: a shared set of task-level codes (fell, left bounds, never reached, overshoot, unstable) so failures can be counted across tasks. |
| Agent loop (`solve`, attempt workdirs, feedback files) | todo | Specified in SPEC.md. |
| Agent adapters (`claude`, `agy`, `scripted`) | todo | `agents/` is empty. |
| Leaderboard and results storage | todo | Layout in ARCHITECTURE.md. `AttemptRecord` needs more fields for the viewer. |
| Task suite | partial | Two of five planned tasks. Remaining: block push, pick and place, biped balance. |
| Task authoring kit | todo | A task is now four functions and an MJCF written by hand. Needed: a template, a scaffold command, a checker that runs the reference, the zero controller and a determinism test, and a short guide to writing a `check` that returns a verdict at the time limit. |
| Hosted runs | todo | Needs the Rust runner or equivalent isolation first, plus a job queue and per-run resource caps. |
| Multi-agent comparisons | partial | Results are keyed by agent and model, so a leaderboard can compare them. Missing: repeated runs per agent and task (agents are stochastic, so one run is noise), confidence intervals, and identical prompts and attempt budgets enforced across agents. |
| Sim-to-real | todo | The tasks are simulation only. Nothing models actuator latency, sensor noise or contact variation. A first step is noise and latency injection in `observe` and `apply`, with a held-out perturbed evaluation. Real hardware is out of scope. |
| CI | todo | Tests exist. The suite and `robocoder reference` should run on every change. |

## Microduck

Pollen Robotics publishes a Microduck MJCF under Apache-2.0 (github.com/pollen-robotics/microduck_rl). It loads on CPU in stock MuJoCo 4.1 and has 15 position actuators. Holding the `STAND` keyframe open-loop falls over, so a stand-up task needs a balancing reference first: a controller that stays upright under feedback. Every task needs a reference that passes, so the task cannot be written before that exists. Holding `SIT` or `FOLD` open-loop stays upright, which makes a task that starts from `SIT` a candidate. The meshes are about 25 MB and must not be committed; the plan is a fetch script pinned to a commit. Status: todo, not started.

## Suggested order

1. Agent adapters and the loop, saving every attempt. Without these there is no benchmark.
2. Leaderboard and `results/index.json`.
3. Held-out seeds.
4. Failure taxonomy and the web viewer.
5. Remaining tasks, then the authoring kit.
6. Token accounting and repeated runs.
7. Hosted runs and the Rust runner, only if submissions become public.
