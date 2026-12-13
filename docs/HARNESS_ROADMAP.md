# Harness roadmap

Project backlog ordered to match the build sequence below. Sizes: `S` under a day, `M` a few days, `L` a week or more. Background research is in [HARNESS_LANDSCAPE.md](HARNESS_LANDSCAPE.md); system design and sandbox limits are in [ARCHITECTURE.md](ARCHITECTURE.md).

**Build order:** Open v1 items -> Trustworthy score 1-6 -> D+E together -> A, F, G, B, H, I, J, C -> Better agent output 7-9 -> Viral 10-13 (incl. SO-101) -> P2 Microduck.

## Open v1 items

- Remaining code-review findings (being fixed now).
- Frontend design critique (`agy` + `claude` synthesis).
- Real `claude` runs on `block_push`, `pick_place`, and `biped` push.

## What exists today

- **Tasks (5):** `cartpole_balance`, `arm_reach`, `block_push`, `pick_place`, `biped_balance` — each with an MJCF, `README.md`, typed `TaskSpec`, and passing reference controller.
- **Sandboxed controller & agent jail:** controller child (`controller_host.py`, `sandbox.py`) runs in a bubblewrap mount/PID/network/IPC/UTS/user jail (`bwrap+audit_hook`, falling back to `unshare+audit_hook`/`audit_hook`) with rlimits, audit hook, and scrubbed env; agent CLIs (`robocoder/agents/base.py`) run under bubblewrap (`--jail auto|bwrap|none`) hiding `/workspace`, `$HOME`, and sibling attempts while keeping network and CLI auth/config binds ([ARCHITECTURE.md](ARCHITECTURE.md#sandbox-model)).
- **Episodes and reports:** `episode.py` runs seeds and writes per-seed verdicts, metrics, traceback tails, frames, contact sheets, GIFs, and controller SHA-256 (`render.py` uses CPU EGL; render errors do not fail episodes).
- **Attempt loop:** `loop.py` gives each attempt a fresh workdir with `TASK.md`, prior `controller.py`, and `FEEDBACK.md`, keeping code, diffs, failure reasons, timings, and clips.
- **Agent adapters:** `claude`, `agy`, and `scripted` (`claude` reports tokens and cost; `agy` token accounting is incomplete).
- **Leaderboard, viewer, CLI:** `leaderboard.py` writes `LEADERBOARD.md` and `results/index.json`; `web/` serves the viewer (Playwright-tested); CLI has `list`, `eval`, `reference`, `run`, `leaderboard`.
- **Held-out hidden seeds:** landed ([Landscape #1](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder)).

**Known gaps:** task-level failure reasons are free-form strings; MuJoCo and numpy versions are not recorded in results; wall-clock timeouts depend on host load; the bwrap jail does not yet enforce seccomp-bpf, cgroup v2 limits, or domain-restricted agent egress.

## Trustworthy score

1. **Per-trial jail** — `M` · *Done (bwrap; seccomp/cgroups and agent egress filtering left for hosted/untrusted mode)* · [Landscape #7](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder), [Architecture: Sandbox model](ARCHITECTURE.md#sandbox-model), [Agent file access](ARCHITECTURE.md#agent-file-access)
   - **What:** Enforce no network (controller) and no reads/writes outside the attempt workdir (bubblewrap) for both the agent CLI (`--jail auto|bwrap|none`) and the controller process (`bwrap+audit_hook`).
   - **Why:** Both processes previously shared the host filesystem and could read repo code, `reference_controller.py`, or held-out seeds; Python audit hooks alone are a tripwire.
   - **Done:** Integration tests in `tests/test_jail.py` prove controllers fail on reference-controller/`/workspace`/`/home` reads and TCP/UDP sockets (including raw ctypes), fake agents fail on outside and sibling reads while writing `controller.py`, `claude --version` and `agy --help` start inside the jail, and `report.json` / run JSON record `isolation` and `jail`.

2. **Multi-trial evaluation (`k >= 5`, `pass@1`, `pass^k`, CIs)** — `M` · [Landscape #2](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) (folds in parallel rollouts [#14](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder))
   - **What:** Run `k >= 5` independent trials per `(agent, task)` and report `pass@1`, `pass^k`, and Wilson confidence intervals on the leaderboard.
   - **Why:** Single runs are noisy; a leaderboard without repeated trials and confidence intervals ranks by luck.
   - **Done when:** `robocoder run --trials 5` executes 5 isolated trials per `(agent, task)`, unit tests verify `pass@1`, `pass^k`, and Wilson interval math, and `LEADERBOARD.md` plus `web/` display them.

3. **Domain randomization on held-out seeds** — `M` · [Landscape section 4](HARNESS_LANDSCAPE.md#4-what-would-make-robocoder-stand-out)
   - **What:** Perturb friction, mass, sensor noise, and actuator latency deterministically on held-out seeds.
   - **Why:** Controllers tuned to nominal MJCF parameters overfit the exact simulator and fail under minor physical mismatch.
   - **Done when:** Held-out evaluation applies seeded parameter perturbations recorded in `report.json`, tests confirm deterministic perturbation per seed, and reference controllers pass the randomized held-out check.

4. **Partial-credit scoring** — `M` · [Landscape #5](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder)
   - **What:** Compute a continuous `0..1` progress score alongside binary pass/fail for every task.
   - **Why:** Hard control tasks are all-or-nothing early on, hiding real differences between agents and attempts.
   - **Done when:** `Verdict` and `SeedResult` emit `progress` in `[0.0, 1.0]` for all tasks, tests verify zero-action < partial < reference (`1.0`), and the leaderboard reports mean progress.

5. **Anti-cheat detectors** — `M` · [Landscape #4](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder), [Architecture: Sandbox model](ARCHITECTURE.md#sandbox-model)
   - **What:** Detect reading sim internals, hardcoding open-loop actions per seed, and tampering with timing or controller state.
   - **Why:** Agents optimize for passing the verifier; without static and runtime tamper checks, reward-hacked controllers corrupt scores.
   - **Done when:** Static AST + runtime checks (including observation-perturbation sensitivity and clock/import guards) flag cheating with a typed `tamper` reason in `report.json`, catching a synthetic cheat test suite with zero false positives on reference controllers.

6. **Deterministic replay with pinned versions** — `M` · [Landscape #7 & #10](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) (folds in re-grading [#16](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder))
   - **What:** Record pinned MuJoCo, numpy, Python, and task versions alongside controller SHA-256 and seed in every result, and support exact replay.
   - **Why:** Solver and library updates silently alter MuJoCo physics, invalidating stored scores and breaking reproducible debugging.
   - **Done when:** `report.json` and `RunResult` store exact MuJoCo/numpy/Python/task versions, and a `robocoder replay` test re-runs a saved run and asserts bit-identical verdicts and metrics under the pinned environment.

## Usable by an average person

**Rule:** Every item in D–J gets a design critique from both Claude Code and Antigravity (Gemini), synthesized, before building.

- **(D) Plain-English task builder** — `L`
  - **What:** Turn a natural-language goal into a bounded MJCF scene and pass/fail check, with safety bounds and a human-readable check summary the user confirms before running.
  - **Why:** Non-experts cannot write MJCF XML or Python verifiers, and unconfirmed generated checks risk grading the wrong goal or unstable scenes.
  - **Done when:** A natural-language goal generates a validated MJCF + check within safety bounds, requires explicit confirmation of the plain-English check summary, and passes round-trip tests on sample prompts.

- **(E) Zero-install web playground** — `L`
  - **What:** Browser playground where a user picks a robot, types a goal, and streams attempts live next to the `controller.py` code diff.
  - **Why:** Local Python/MuJoCo setup blocks mainstream users; live attempts paired with code diffs make the agent loop immediately clear.
  - **Done when:** A browser user with no local install can pick a robot, submit a goal, and watch live streamed attempts alongside per-attempt code diffs in `web/`, verified by an end-to-end Playwright test.

- **(F) Plain-English failure/progress explanation per attempt** — `S`
  - **What:** Generate a short plain-English summary of why each attempt failed and what improved relative to the prior attempt.
  - **Why:** Raw tracebacks, joint numbers, and scalar metrics obscure what the robot actually did for non-technical users.
  - **Done when:** Every attempt emits a plain-English failure/progress summary displayed in the playground and viewer, covered by unit tests across common failure modes.

- **(G) Mobile-friendly shareable replay links + clip export** — `M`
  - **What:** Provide responsive mobile-friendly permalink pages for any run with one-click MP4/GIF clip export.
  - **Why:** Most viewers open shared demos on phones; broken mobile layouts or manual screen recording kill organic sharing.
  - **Done when:** Shared replay links render cleanly on mobile viewports (Playwright mobile test, zero console errors) and export a valid MP4/GIF clip.

- **(H) Bring-your-own API key (browser session only)** — `S`
  - **What:** Accept user-supplied model API keys held strictly in browser session memory/storage and passed per request, never stored or logged server-side.
  - **Why:** Lets anyone run live models without exposing host billing while ensuring keys never touch server disk or logs.
  - **Done when:** Playground runs with a session-only browser key, and backend/frontend tests verify zero persistence in storage, reports, or logs and clearing on session end.

- **(I) Template gallery of starter goals** — `S`
  - **What:** Curated gallery of one-click starter goals in the playground that prefill robot, prompt, and preview.
  - **Why:** A blank prompt box creates friction; concrete starter goals show what works immediately and invite tweaking.
  - **Done when:** Categorized starter templates render in the playground, prefill and launch cleanly, and pass smoke tests verifying every template builds and starts.

- **(J) Remix/fork any run** — `M`
  - **What:** One-click remix/fork from any shared run or replay into a new editable playground session with its robot, goal, and starting controller copied over.
  - **Why:** Iterating on a working or near-miss run is faster and more engaging than starting from scratch, turning viewers into contributors.
  - **Done when:** Remixing a saved run launches an isolated child run pre-populated with parent goal, controller, and lineage link without mutating the original.

## Distribution

Interleaved with D–J per the build order (`D+E -> A, F, G, B, H, I, J, C`).

- **(A) Multi-agent and open-weight adapters** — `M`
  - **What:** Add adapters for Codex CLI, Cursor CLI, Aider, OpenHands, and open-weight models (Qwen, DeepSeek) via an OpenAI-compatible endpoint—building only those whose CLI/API exists on this box and documenting the rest as bring-your-own-key adapters.
  - **Why:** Comparing only `claude` and `agy` is too narrow for a reference benchmark; broad agent and open-weight coverage makes the leaderboard authoritative.
  - **Done when:** Every adapter available on the box passes a `robocoder run` smoke test emitting standard result/telemetry fields, and unavailable targets are documented as bring-your-own-key adapters against the adapter contract.

- **(B) Hugging Face Space for leaderboard + replays** — `M`
  - **What:** Host the public leaderboard and interactive run replays on a Hugging Face Space built from saved result bundles.
  - **Why:** Gives Robocoder a permanent, zero-setup home where ML and robotics practitioners already browse benchmarks and demos.
  - **Done when:** A reproducible Space build/sync script packages `results/index.json` and the replay viewer and passes a local container smoke test matching HF Spaces runtime constraints.

- **(C) Launch kit (drafts only)** — `S`
  - **What:** Prepare DRAFTS ONLY in `docs/launch/` (never posted or submitted by bots): an X thread built around the head-to-head clip, a Show HN post, and an arXiv-style method write-up.
  - **Why:** High-signal launch copy tied to real metrics and clips maximizes reach when ready while keeping all external publishing strictly human-only.
  - **Done when:** `docs/launch/` holds reviewed drafts for the X thread, Show HN post, and method write-up with explicit human-only publishing notes and zero automated posting code.

## Better agent output

7. **Richer feedback (failure summary + key frames)** — `M` · [Landscape #3](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) (folds in failure taxonomy [#17](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder) and progress summary [#13](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder))
   - **What:** Generate a compact plain-text physical failure summary (typed failure code, key state/error/contact trends) plus selected key frames after each attempt.
   - **Why:** Pass/fail and raw tracebacks leave agents guessing why a robot fell or missed; physics-grounded feedback is the main edge over a generic coding harness.
   - **Done when:** `FEEDBACK.md` includes a structured plain-text failure summary and key-frame PNGs across all tasks, covered by snapshot tests and verified end-to-end in `loop.py`.

8. **Task ladders (stand, walk, rough terrain)** — `L` · [Landscape #6](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder)
   - **What:** Build progressive multi-rung task families (stand -> walk -> rough terrain) on a reusable task spec layout.
   - **Why:** Isolated tasks either saturate or stay at 0%; ladders show cleanly where each model's control capability breaks down.
   - **Done when:** A 3-rung locomotion ladder (`stand`, `walk`, `rough_terrain`) ships with MJCF scenes, passing `robocoder reference` controllers, failing zero-action tests, and a documented task-spec structure.

9. **Cost per success (`$` and minutes per solve)** — `S` · [Landscape #9](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder), [Architecture: Leaderboard metrics](ARCHITECTURE.md#leaderboard-metrics)
   - **What:** Compute and rank agents by dollars per solved task and wall-clock minutes per solved task on the leaderboard (leaving missing telemetry blank, never estimated).
   - **Why:** Pass rate alone hides burn rate; users care what a solve costs in money and time.
   - **Done when:** `leaderboard.py` and `web/app.js` render `$/solve` and `min/solve` identically, with unit tests covering solved, unsolved, and missing-telemetry runs.

## Viral

10. **Head-to-head 3D browser replay on the same seed** — `L` · [Landscape #18](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder)
    - **What:** Synchronized side-by-side 3D MuJoCo replay in `web/` comparing two agents on the same task and seed with scrubbed timeline and metrics.
    - **Why:** Small GIFs hide spatial failure modes; interactive head-to-head 3D replays make model differences immediately obvious and shareable.
    - **Done when:** `web/` plays two saved trajectories side by side on the same seed in 3D with synchronized playback controls, verified by a Playwright test with zero console errors.

11. **"Watch it learn" timelapse clip export** — `S` · [Landscape #18](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder)
    - **What:** Stitch attempts `1..N` of a run into one labeled MP4/GIF showing attempt number, failure reason, and metric progression through the solve.
    - **Why:** Seeing a robot go from immediate collapse on attempt 1 to clean control on attempt 4 is the clearest 15-second demo of agentic robot coding.
    - **Done when:** A CLI command exports a labeled multi-attempt MP4/GIF artifact from a saved run, verified by a test checking valid video output and expected attempt segments.

12. **Public "beat the frontier model" challenge (Rust sandbox if justified)** — `L` · [Architecture: Future Rust sandbox runner](ARCHITECTURE.md#future-rust-sandbox-runner), [Landscape #7 & #20](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder)
    - **What:** Publish a verifiable public submission flow to beat frontier model baselines, adding `robocoder-runner` in Rust (namespaces, Landlock, seccomp, cgroups) only if untrusted hosting or IPC measurements justify it.
    - **Why:** Public challenges drive external engagement, while gating the Rust runner on measured need avoids premature two-language complexity.
    - **Done when:** An external `controller.py` submission is graded end-to-end against held-out seeds into a verifiable leaderboard bundle; if Rust is triggered, `robocoder-runner` passes the `ControllerProcess` protocol tests and sandbox escape tests.

13. **SO-101 sim-to-real** — `M` · [Architecture: Contracts](ARCHITECTURE.md#contracts)
    - **What:** Add a pick or reach task using MuJoCo Menagerie's SO-ARM100/101 model, with an observation/action interface designed so the same `controller.py` can later drive a real SO-101 via Hugging Face LeRobot.
    - **Why:** Mapping a sim benchmark directly onto an affordable, widely owned desktop arm turns sim wins into real-world robot demos.
    - **Done when:** An `so101_reach` (or `so101_pick`) task fetches the pinned Menagerie model via script (no heavy meshes in git), passes `robocoder reference` and fails zero-action, and includes an adapter test verifying 1:1 joint state/action mapping to LeRobot SO-101 conventions.

## P2

- **Microduck stand-up (sim only)** — `M` · [Landscape #6](HARNESS_LANDSCAPE.md#2-ranked-steal-list-for-robocoder)
  - **What:** Add a sim-only stand-up/balance task using Pollen Robotics' Apache-2.0 Microduck MJCF (15 position actuators; open-loop `STAND` keyframe currently falls, so build a balancing reference controller first or fall back to starting from `SIT`; fetch ~25 MB meshes via a commit-pinned script).
  - **Why:** A recognizable open-source biped makes a strong later benchmark task once core scoring and viral items ship.
  - **Done when:** A commit-pinned fetch script retrieves the Microduck assets outside git, the reference controller passes `robocoder reference` across default seeds, and open-loop `STAND` / zero-action tests fail.
