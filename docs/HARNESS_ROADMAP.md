# Harness roadmap

The one planning document: priority order, open backlog (IDs kept), done list, and a short research appendix. Sizes: `S` under a day, `M` a few days, `L` a week or more. Competitor notes are in [COMPETITORS.md](COMPETITORS.md); system design and sandbox limits are in [ARCHITECTURE.md](ARCHITECTURE.md); QA status is in [QA.md](QA.md).

## Priority order (approved 2026-12-19)

Signature idea: *every score ships with a certificate anyone can re-simulate and check.*

1. **Scoring integrity.** Meet every condition of the [scoring-integrity gate](#scoring-integrity-gate) below (salted held-out seeds, k >= 5 trials, recorded budget and versions, `robocoder verify` passing on every published row). Remaining backlog: T10, T12, Trustworthy score 6 (T5 and Trustworthy score 2 code is done; the gate needs a salted k >= 5 round).
2. **A verified public round** with a `runs.csv` ledger and a known-issues list: every agent on all tasks, k >= 5, salted held-out, each row checked by `robocoder verify`. Today `results/` holds 10 `public-dev` single-trial runs from 2026-12-13, so this is open.
3. **Slop cuts.** Remove stale or duplicated docs and features. This merge of the planning docs into one roadmap is item 3 of that cut list. Feature videos are dropped and no roadmap item requires them (the clip-export items 10, 11 and G are product features, not docs videos).
4. **Launch post draft** ([LAUNCH_DRAFT.md](LAUNCH_DRAFT.md)); claims in it are gated on the verified round.
5. **Features:**
   - outside submissions (C4, T8, item 12 "beat the frontier model" challenge);
   - harder SO-101 tasks (item 8 ladders, item 13 SO-101 sim-to-real);
   - software-only real-arm prep (R2 pre-flight, R3 remaining parts, R4, R1).

   No SO-101 arm exists, so the physical run is **parked**; only simulator and software work is in scope.

Everything else below stays in the backlog in its existing order.

## Done

- **Trust and ops:** per-trial bubblewrap jail (`e46954e`) with agent egress allowlist (`robocoder/egress.py`) and CLI env allowlist (`dad8f19`); CPU-time step timeouts T4 (`29daac4`, `b10abf8`); O5 static server allowlist (`bbd516c`); O2 GitHub Actions CI (`af86264`); T1 agent errors are not attempts (`7772371`); T7 mean-over-trials ranking (`5c0cc03`); T5 salted held-out seed rotation (`f716f4b`); T2 grader audit (`robocoder audit`); T3 task versioning and `robocoder regrade`; T6 leak audit; O1 `run --resume` and `robocoder suite`; O3 dependency lock and `env-check`; O10 log redaction.
- **Scoring:** multi-trial `pass@1`, `pass^k`, Wilson CIs (`robocoder/stats.py`); domain randomization on held-out seeds; partial-credit `progress`; static and runtime anti-cheat (observation-perturbation check still open); deterministic replay with hash chain and `robocoder verify`; cost / tokens per solve.
- **Agents and feedback:** A3 fork from best attempt plus attempt memory (`robocoder/memory.py`); F plus U6 reason-code explanations (`robocoder/explain.py`); config-driven adapters for Codex, Gemini CLI, Aider and Cursor (fake-CLI tests only).
- **Tasks:** 7 original tasks including `so101_reach` and `so101_pick_place` in sim, plus the harder-task ladder entries listed under item 8.
- **Playground:** read-only `#/play` shell, typed custom task spec (D6 slice 2) with `robocoder spec check` and `run --spec`, and `robocoder serve` with run API, SSE and cancel (backend only; the `#/play` run UI is open).
- **Fixed audit bugs:** clip shows first failing seed (`4943f21`), so101_reach reference for targets behind the base (`dc692e8`).

The scoring-integrity gate below is the honest current state: it is still **preview**.

**Original build order (kept for the section layout below):** Open v1 items -> P0 trust and ops -> Trustworthy score 1-6 -> D+E together -> A, F, G, B, H, I, J, C -> Better agent output 7-9 -> Viral 10-13 (incl. SO-101) -> P2 Microduck.

## Scoring-integrity gate

Until every condition holds the leaderboard is labelled **preview** (README block, `LEADERBOARD.md`, web banner), naming the unmet ones (see [ARCHITECTURE.md](ARCHITECTURE.md#scoring-integrity)):

- [x] Step limits are CPU-time based (`29daac4`).
- [ ] Every grader audit passes (`robocoder audit`; green today, checked each time `robocoder leaderboard` runs).
- [ ] Only salted held-out seeds are used (published results so far are public-dev; needs a salted round).
- [ ] Every agent x task pair has k >= 5 trials, ranked by mean with 95% CIs (ranking and CI code shipped; the data is not there yet).
- [ ] Every row records model, CLI version, budget and a hash-chained replay (recorded for new results; legacy rows lack it).
- [ ] `robocoder verify` passes for every published row (command shipped; `robocoder leaderboard` runs it and records the result in `results/gate.json`; stays unmet until a salted k >= 5 round gives published rows).

Next: a k >= 5 salted round for every agent x task pair.

## Open v1 items

- **Owner request, 2026-12-20: web-first.** Everything must be drivable from the web app (no terminal needed after `robocoder serve`), built to current UI/UX and WCAG 2.2 AA practice. Audit, principles, target pages and Neon slices W0a-W14 are in [WEB_FIRST.md](WEB_FIRST.md). This is an owner request tracked here; it does not change the approved priority order above.
- **Owner request, 2026-12-20: TASKGEN (plain-English task builder + MuJoCo Menagerie robots).** On-demand SHA-256-verified Menagerie catalog (5 launch robots, zero vendored assets, zero new deps), adapter-backed prompt-to-spec repair loop, sandboxed do-nothing preview/approve UX, and Neon slices TG1-TG10 are in [TASKGEN.md](TASKGEN.md); runs after outside submissions (feature item 5a).
- ~~Remaining code-review findings~~ — *DONE (`fed8645`).*
- Frontend design critique (`agy` + `claude` synthesis).
- Real `claude` runs on `block_push`, `pick_place`, and `biped` push.

## P0 trust and ops

**Status 2026-12-13 12:45 JST:** done: O5 (bbd516c), O2 CI (af86264), T1 (7772371), T2 grader audit (1213015), T7 (5c0cc03), held-out salt T5 (f716f4b), O1 resume (106a966; budget/held-out matching fixed in bb6342d), T3 task versioning + `robocoder regrade`. R3 sim slice done (see item 9; hardware parts open). Next by build order: Trustworthy score 1-6.

1. **O5 — Static server allowlist** — `S` · *DONE (`bbd516c`)* · Serve only `web/`, `results/`, and `docs/` from `web/server.mjs`
2. **T1 — Agent errors are not attempts** — `S` · *DONE (`7772371` data + denominators; display: CLI INCOMPLETE/summary, leaderboard Incomplete + Agent errors columns, viewer banner + Agent errors table, #29)* · Count agent CLI failures, timeouts, and usage-limit stops as `errored` (not failed attempts) and report separately
3. **O1 — Resume interrupted suites** — `S` · `robocoder suite` runs agent/task jobs, skips finished ones, and retries errored ones · *DONE (run --resume 106a966; suite command + job state: ad1b49d, d3b8877, abf82eb)*
4. **O2 — GitHub Actions CI** — `S` · Cheap CI (no secrets, no paid model calls) running pytest, reference controllers, grader audit, and Playwright on every push
5. **T7 — Rank by mean over trials, not `best_run`** — `S` · *DONE (`5c0cc03`)* · Make mean across trials the headline metric and demote `best_run` to a secondary column
6. **T5 — Held-out seed rotation** — `S` · *DONE (`f716f4b` salted rotation + round id/fingerprint in results; T5 lane: private held-out reports for replay after rotation)* · Derive held-out seeds from a secret per-round salt that is never committed (gitignored file or env var) and rotate between rounds
7. **T2 — Grader audit suite** — `M` · *DONE (2026-12-14: `robocoder/audit.py` + `robocoder/audit/<task>/` with a reference variant, near-miss and exploit per task and an `audit.toml` of expected verdicts; `robocoder audit [--task] [--seeds] [--json]` exits 1 on mismatch; CI step "Grader audit (robocoder audit)")* · Keep per-task passing reference variants plus failing exploit/near-miss controllers and run them in CI
8. **T3 — Task versioning + regrade command** — `S` · *DONE (2026-12-13; regraded the 10 runs in results/, 0 verdicts changed)* · Store task version and content hash in every result and add `robocoder regrade` to rescore saved controllers after task fixes
9. **R3 — Real-robot safety envelope** — `M` · *PARTIALLY DONE (2026-12-13): `robocoder/safety.py` sim slice, opt-in per task via `safety.toml`, `arm_reach` declares one. Part 2 (sim-tested): forward-kinematics workspace box + table floor (`safety_workspace`, `safety_floor`), `RobotBackend` with idempotent `torque_off` on every exit path, SIGINT e-stop. **Not done yet:** collision checks, a real hardware backend (the protocol and fake exist), wiring it to SO-101. Still P0 before any hardware run (none exist yet).* · Enforce joint limits, default-on `max_relative_target` step clamp, speed/workspace limits, stop key, and torque-off on exit

**QA baseline:** the 24 concrete QA bug classes are listed in [Appendix A4](#a4-qa-risk-bug-classes-to-test) and drive every QA slice.

## What exists today

- **Tasks (10):** `cartpole_balance`, `arm_reach`, `block_push`, `pick_place`, `biped_balance`, `so101_reach`, `so101_pick_place`, plus the harder-task ladder entries `cartpole_swingup`, `block_push_wall`, `acrobot_swingup` — each with an MJCF, `README.md`, typed `TaskSpec`, and passing reference controller.
- **Sandboxed controller & agent jail:** controller child (`controller_host.py`, `sandbox.py`) runs in a bubblewrap mount/PID/network/IPC/UTS/user jail (`bwrap+audit_hook`, falling back to `unshare+audit_hook`/`audit_hook`) with rlimits, audit hook, and scrubbed env; agent CLIs (`robocoder/agents/base.py`) run under bubblewrap (`--jail auto|bwrap|none`) hiding `/workspace`, `$HOME`, and sibling attempts while keeping network and CLI auth/config binds ([ARCHITECTURE.md](ARCHITECTURE.md#sandbox-model)).
- **Episodes and reports:** `episode.py` runs seeds and writes per-seed verdicts, metrics, traceback tails, frames, contact sheets, GIFs, and controller SHA-256 (`render.py` uses CPU EGL; render errors do not fail episodes).
- **Attempt loop:** `loop.py` gives each attempt a fresh workdir with `TASK.md`, prior `controller.py`, and `FEEDBACK.md`, keeping code, diffs, failure reasons, timings, and clips.
- **Agent adapters:** `claude`, `agy`, and `scripted` (`claude` reports tokens and cost; `agy` reports tokens only, cost stays unknown), plus config-driven TOML adapters in `agents/` (`codex`, `gemini`, `aider`, `cursor`; `robocoder agents` lists them).
- **Leaderboard, viewer, CLI:** `leaderboard.py` writes `LEADERBOARD.md` and `results/index.json`; `web/` serves the viewer with a static allowlist (`O5`, `bbd516c`, Playwright-tested); `robocoder serve` is the guarded local server for the same viewer (slice 4 steps 1-4 backend: run API, SSE, cancel; the `#/play` run UI is open); CLI has `serve`, `list`, `eval`, `reference`, `run` (`--trials`, `--resume`), `suite` (`--status`, `--dry-run`), `heldout-salt`, `leaderboard`, `regrade`, `replay`, `env-check`, `agents`.
- **Held-out hidden seeds:** landed ([Appendix A1 #1](#a1-ranked-steal-list)).

**Known gaps:** task-level failure reasons are free-form strings; `RunResult` does not yet store a top-level dependency-version block (per-seed `SeedResult.env` and `replay.json.gz` do); the bwrap jail does not yet enforce `seccomp` or `cgroups`. (Agent egress is limited to model API hosts under `--jail bwrap`: see ARCHITECTURE.) (Step timeouts are CPU-time based since `29daac4`; CLI agents get an environment allowlist since `dad8f19`.)

## Trustworthy score

1. **Per-trial jail** — `M` · *DONE (`e46954e`); still open: `seccomp`, `cgroups` (agent egress allowlist done: `robocoder/egress.py`)* · [Appendix A1 #7](#a1-ranked-steal-list), [Architecture: Sandbox model](ARCHITECTURE.md#sandbox-model), [Agent file access](ARCHITECTURE.md#agent-file-access)
   - **What:** Enforce no network (controller) and no reads/writes outside the attempt workdir (bubblewrap) for both the agent CLI (`--jail auto|bwrap|none`) and the controller process (`bwrap+audit_hook`), recording jail mode per attempt.
   - **Why:** Both processes previously shared the host filesystem and could read repo code, `reference_controller.py`, or held-out seeds; Python audit hooks alone are a tripwire.
   - **Done:** Integration tests in `tests/test_jail.py` prove controllers fail on reference-controller/`/workspace`/`/home` reads and TCP/UDP sockets (including raw ctypes), fake agents fail on outside and sibling reads while writing `controller.py`, `claude --version` and `agy --help` start inside the jail, and `report.json` / run JSON record `isolation` and `jail`.

2. **Multi-trial evaluation (`k >= 5`, `pass@1`, `pass^k`, CIs)** — `M` · [Appendix A1 #2](#a1-ranked-steal-list) (folds in **O4** parallel seed/trial pool, `M`, needs `T4`; pairs with P0 `T7`)
   - **What:** Run `k >= 5` independent trials per `(agent, task)` in a worker-capped process pool and report `pass@1`, `pass^k`, and Wilson confidence intervals on the leaderboard.
   - **Why:** Single runs are noisy; a leaderboard without repeated trials and confidence intervals ranks by luck.
   - **Done when:** `robocoder run --trials 5` executes 5 isolated trials per `(agent, task)`, unit tests verify `pass@1`, `pass^k`, and Wilson interval math, and `LEADERBOARD.md` plus `web/` display them.
   - **Status: DONE.** `--trials N` (default 1, unchanged) runs N trials per `(agent, task)`, each recorded with its `trial` index and its own result file; `--workers N` (default 1 = serial) runs jobs in a spawned process pool. `robocoder/stats.py` has `pass_at_1`, `pass_hat_k` (`C(c,k)/C(n,k)`), `pass_at_k` and `wilson_interval`, tested against hand values and edge cases in `tests/test_stats.py`. `LEADERBOARD.md` and `web/` show a Trials table per `(agent, model, task)`: n, pass@1 with Wilson 95% CI, and pass^k (`-` below k trials), with Python/JS parity tests. Ranking is unchanged (mean solve rate). T4 (load-independent timeouts) has since landed in `29daac4`; still keep `--workers` modest on a shared box; `--workers` does not cap agent API rate limits.

3. **Domain randomization on held-out seeds** — `M` · [Appendix A2](#a2-what-would-make-robocoder-stand-out)
   - **What:** Perturb friction, mass, sensor noise, and actuator latency deterministically on held-out seeds; for SO-101, center ranges on `mujoco.sysid` fitted parameters (`R1`) rather than guesses.
   - **Why:** Controllers tuned to nominal MJCF parameters overfit the exact simulator and fail under minor physical mismatch.
   - **Done when:** Held-out evaluation applies seeded parameter perturbations recorded in `report.json`, tests confirm deterministic perturbation per seed, and reference controllers pass the randomized held-out check.
   - **Status: DONE** (design in [Architecture: Domain randomization](ARCHITECTURE.md#domain-randomization-held-out-physics)). `robocoder/randomize.py` + a per-task `randomize.toml` perturb mass, friction, damping, actuator gain, sensor noise (q/qd, controller view only) and action latency (control steps) on held-out seeds only, as a pure function of (task, seed, held-out salt), recorded in `SeedResult.randomization` / `AttemptRecord.heldout_randomization` and the web run page. Enabled for the original 7 tasks (the three ladder tasks added later also ship a `randomize.toml`) with task versions bumped. Reference controllers pass 30+ randomized held-out seeds per task (`tests/test_domain_randomization.py`). Caveats: **ranges are hand-chosen (about +-10-20% on physics scales), not sysid-fitted**, and the SO-101 ranges are not centered on `mujoco.sysid` parameters (that part waits on R1). Several ranges had to be tuned down because the reference controller is brittle: latency is 0 for `arm_reach`, `biped_balance` and `so101_reach` (one 20 ms step breaks their reference), `biped_balance` mass is only randomized upward (<= 0.95x falls on every seed), and `so101_reach` q noise is capped at 0.0003 rad (the reference commands measured q, so noise becomes jitter). Scales are global per episode, not per body or joint; noise is Gaussian on q/qd keys only (derived `ee`/`ee_vel` are untouched); no randomization of gravity, timestep, goal or push forces. Public-dev mode (no salt) still randomizes, keyed by an empty salt, so its physics are guessable by anyone who reads the code.

4. **Partial-credit scoring** — `M` · [Appendix A1 #5](#a1-ranked-steal-list)
   - **What:** Compute a continuous `0..1` progress score alongside binary pass/fail for every task.
   - **Why:** Hard control tasks are all-or-nothing early on, hiding real differences between agents and attempts.
   - **Done when:** `Verdict` and `SeedResult` emit `progress` in `[0.0, 1.0]` for all tasks, tests verify zero-action < partial < reference (`1.0`), and the leaderboard reports mean progress.
   - **Status: DONE.** `TaskSpec.progress(history) -> float` computes sustained/final-state progress in `[0, 1]` across the original 7 tasks (`cartpole_balance`, `arm_reach`, `block_push`, `pick_place`, `biped_balance`, `so101_reach`, `so101_pick_place`). The harness enforces honest semantics on `SeedResult.score`, `EpisodeReport.score`, `AttemptRecord.score`, and `RunResult.score`: passed episodes/solved attempts score `1.0`; crashes, non-finite actions, timeouts, and safety trips score `0.0`; all other non-passing episodes and unsolved attempts (including visible-pass / held-out-fail overfitters) are capped at `0.99`; unscored tasks and old JSON load as `None`. `FEEDBACK.md` shows `partial credit X.XX (pass/fail is what counts)`, `robocoder regrade` fills in scores and logs old/new scores in `regrades[]`, and `LEADERBOARD.md` + `web/` show a secondary `partial credit` column after `held-out pass rate` (`-` when unscored; binary pass rate remains the headline ranking). Covered by `tests/test_partial_credit_core.py`, `tests/test_partial_credit_tasks.py`, and `web/tests/partial-credit.spec.mjs` (includes a clamp test). Every task version was bumped once more on top of the domain-randomization bump.

5. **Anti-cheat detectors** — `M` · *MOSTLY DONE (2026-12-13): static AST scanner (`robocoder/anticheat.py`, never imports/execs controllers), runtime audit-hook + time-probe recording in `controller_host.py`, `anti_cheat` verdict (`clean`/`suspicious`/`cheat`, `failure_reason="anti_cheat"`) in `SeedResult`/`EpisodeReport`/`AttemptRecord`, viewer badge + Playwright test, 12-controller red-team suite (`tests/redteam/*.py`, `tests/test_anticheat.py`) with 0 false positives across the 7 reference controllers shipped at the time. **Not done:** observation-perturbation sensitivity check, seccomp/cgroups, and catching obfuscated closed-loop gaming (static scan is best-effort; bubblewrap jail remains the real boundary).* · [Appendix A1 #4](#a1-ranked-steal-list), [Architecture: Sandbox model](ARCHITECTURE.md#sandbox-model)
   - **What:** Detect reading sim internals, hardcoding open-loop actions per seed, and tampering with timing or controller state.
   - **Why:** Agents optimize for passing the verifier; without static and runtime tamper checks, reward-hacked controllers corrupt scores.
   - **Done when:** Static AST + runtime checks (including observation-perturbation sensitivity and clock/import guards) flag cheating with a typed `tamper` reason in `report.json`, catching a synthetic cheat test suite with zero false positives on reference controllers.

6. **Deterministic replay with pinned versions** — `M` · [Appendix A1 #7 & #10](#a1-ranked-steal-list) (folds in **O3** dependency lock for `mujoco`/`numpy`/`imageio`/`pillow`, `S`; complements P0 `T3`)
   - **What:** Pin and record exact MuJoCo, numpy, imageio, pillow, Python, and task versions alongside controller SHA-256 and seed in every result, and support exact replay.
   - **Why:** Solver and library updates silently alter MuJoCo physics, invalidating stored scores and breaking reproducible debugging.
   - **Status (partly done; O3 done):** done: O3 dependency lock (`requirements.lock` for Python `>=3.12` + `pyproject.toml` `requires-python = ">=3.12"` and loose `>=` bounds, `robocoder/envlock.py`, `robocoder env-check [--lock] [--json]`, CI pinned install + `pip check` + `env-check`); per-seed recording of seed, task version/hash, controller sha256, `mujoco`/`numpy`/`imageio`/`pillow`/Python/machine/OS, post-filter action log and sha256 chain (`replay.json.gz`); `robocoder replay` with `verified`/`diverged`/`task_changed`/`no_replay_data`, bit-exact vs 1e-9 tolerance mode, replay of domain-randomized held-out episodes (recorded physics + latency re-applied, #15), tamper detection, `env_diff` (summary keeps all distinct values per key; including on `task_changed`/`no_replay_data`), `replay_check.json`, viewer badge, per-attempt summary in `AttemptRecord.replay`. NOT done: replay logs/`report.json` are not stored under `results/` and held-out replay logs are deleted (only the `AttemptRecord.replay` summary reaches `results/index.json`), so leaderboard scores are not replayable; `RunResult`-level env block / replay; hardware backends.
   - **Done when:** `report.json` and `RunResult` store exact pinned dependency/Python/task versions, and a `robocoder replay` test re-runs a saved run and asserts bit-identical verdicts and metrics under the pinned environment.

**Additional Trust, Ops, and QA items:**

- **T4** — Load-independent timeouts with wall-time backstop — `S` · *DONE (`29daac4`: per-step limit is the CPU time of the controller process tree read from `/proc`, wall clock is a backstop; `b10abf8` fixes the message when `/proc` is unreadable, #76)*
- **T6** — Leak audit scanning `agent.log` and workdir for reference, task-source, or held-out seed reads — `S` · *DONE (2026-12-14; `robocoder/leakaudit.py`, `robocoder leak-audit`, CLI `LEAK-FLAGGED`, leaderboard `leak flags` column, viewer badge)*
- **T10** — Record full evaluation budget (max attempts, seeds, timeouts, allowed tools, CLI version) in every run — `S`
- **T12** — Reproducibility bundle per leaderboard (commit, task versions, pinned deps, run JSONs archive) — `S`
- **O7** — Usage-limit detection in agent logs to stop suites cleanly and record a resume time — `S`
- **O8** — Flake detector re-running reference controllers under load to catch timeout/nondeterminism regressions — `S`
- **O9** — Result JSON schema validation on load, skipping malformed files with a warning — `S`
- **O10** — Agent log redaction stripping API keys and tokens before commit or publish — `S` · *DONE (2026-12-14; `robocoder/redact.py`, applied by `loop.solve` to agent workdirs and saved results using `agent.secrets` plus generic `sk-` key shapes; canary test in `tests/test_redaction.py`. Not a scan of old committed results.)*
- **T8** *(P2)* — Private unpublished task set to score submitted agents without training-data contamination — `M`
- **T9** *(P2)* — Procedural task variants (seeded masses, geometry, goal layouts, obstacles) — `L`
- **T11** *(P2)* — Controller safety score (joint limits, peak force, forbidden collisions, jerk) alongside pass/fail — `M`
- **T13** *(P2)* — Cross-platform determinism check re-running reference controllers across machines/architectures — `S`
- **O6** *(P2)* — Disk and artifact budget capping `runs/` growth and dropping passing-seed frames by default — `S`

## Usable by an average person

**Design:** D and E are critiqued and synthesized in [design/playground.md](design/playground.md) (design only; build starts from its slice plan).

**Rule:** Every item in D–J gets a design critique from both Claude Code and Antigravity (Gemini), synthesized, before building.

- **(D) Plain-English task builder** — `L`
  - **What:** Turn a natural-language goal (or desk photos) into a bounded MJCF scene and composable pass/fail check (`D6`), with safety bounds and a human-readable check summary the user confirms before running.
  - **Why:** Non-experts cannot write MJCF XML or Python verifiers, and unconfirmed generated checks risk grading the wrong goal or unstable scenes.
  - **Done when:** A natural-language goal generates a validated MJCF + check within safety bounds, requires explicit confirmation of the plain-English check summary, and passes round-trip tests on sample prompts.

- **(E) Zero-install web playground** — `L`
  - **What:** Browser playground where a user picks a robot, types a goal, and streams attempts live next to the `controller.py` code diff.
  - **Why:** Local Python/MuJoCo setup blocks mainstream users; live attempts paired with code diffs make the agent loop immediately clear.
  - **Done when:** A browser user with no local install can pick a robot, submit a goal, and watch live streamed attempts alongside per-attempt code diffs in `web/`, verified by an end-to-end Playwright test.

- **(F) Plain-English failure/progress explanation per attempt** — `S` — *reason-code labels shipped (`robocoder/explain.py`, `AttemptRecord.explanation`); fuller progress explanations open*
  - **What:** Generate a short plain-English summary of why each attempt failed and what improved, built deterministically from typed failure codes and metrics via templates first (using an LLM only for wording so it cannot contradict the verdict).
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

**Additional UX and builder items:**

- **U1** — Guided 2-minute first run (pick template, watch attempts, read explanation, share) — `S`
- **U2** — Goal preview before running (scene still + editable one-sentence check before spending agent calls) — `M`
- **U3** — Up-front budget/time/cost estimate and live spend counter during runs — `S`
- **U4** — Timeline event overlay on replay scrubber (contact, drop, fall, success window + plain reason) — `M`
- **U6** — Plain-English labels for reason codes *(shipped)* plus tooltip glossary (`seed`, `held-out`, open) — `S`
- **U9** — Natural-language "make it ..." iterative edits fed into the next attempt's feedback — `M`
- **D6** — Composable parameterized check terms (`reached`, `held_for`, `not_touched`, `within_limit`) for tasks and builder `D` — `M`. *Slice 2 landed 2026-12-14 (`robocoder/spec.py`, `tests/test_spec*.py`):* typed `CustomTaskSpec` with a closed, JSON-only check-term AST (`reached`, `within_limit`, `held_for`, `all`, `any`; depth <= 4, <= 16 nodes, duplicate keys rejected, terms covered by the canonical hash), bounds validation, English renderer from the compiled terms, zero-action gate (also rejects goals already true at reset), push goals on the existing `block_push` rig (arm_reach has no pushable object), and `compile_task()` to a runnable `TaskSpec` (`custom_<hash12>`, version = spec hash, not in `TASKS`) run through the real `evaluate()`/sandbox path in tests. `robocoder spec check` CLI. *CLI wiring landed on `lane/customcli` (2026-12-14):* `robocoder run --spec PATH`, `--task custom_<hash12>`, `eval --spec`, replay/regrade/leak-audit/leaderboard support via the `results/custom_specs/` registry (`robocoder/customtasks.py`, `tests/test_custom_cli.py`), and a rich generated agent brief (observation table, action, physics, timing, start, success). Compiled task `version` is now an int derived from the hash. Not yet: `not_touched` term, second rig, preview render, solvability probe, user-visible UI, domain randomization for custom tasks.
- **U5** *(P2)* — Side-by-side attempt comparison view with code diff within the same run — `M`
- **U7** *(P2)* — Accessibility (keyboard attempt/playback controls, clip captions, non-color-only pass/fail) — `S`
- **U8** *(P2)* — Undo and restore any earlier attempt's controller in the playground — `S`
- **U10** *(P2)* — Browser-only MuJoCo WASM replay (and later execution) without a server — `L`
- **U11** *(P2)* — Open Graph social preview cards (last frame + result + title) on share links — `S`
- **Foreman mascot** *(P2, planned)* — site mascot on the docs leaderboard hero, run viewer (running / pass / fail reactions), loading and empty states, leaderboard header, favicon and not-found view; inline SVG, CSS transform/opacity motion only, reduced-motion safe — `M` · [MASCOT.md](MASCOT.md)

## Distribution

Interleaved with D–J per the build order (`D+E -> A, F, G, B, H, I, J, C`).

- **(A) Multi-agent and open-weight adapters** — `M` — *Open: install and run Codex, Gemini CLI, Aider and Cursor for real once each and fix the flags.* — *PARTIALLY DONE (2026-12-13): config-driven `agents/*.toml` adapter + `robocoder agents`, with configs for Codex CLI, Gemini CLI, Aider and Cursor agent CLI, tested with fake CLIs only (none of those CLIs were run for real). Not done: OpenHands, open-weight/OpenAI-compatible endpoint adapter, `C5` plugin rows.*
  - **What:** Add adapters for Codex CLI, Cursor CLI, Aider, OpenHands, and open-weight models (Qwen, DeepSeek) via an OpenAI-compatible endpoint—building only those whose CLI/API exists on this box and documenting the rest as bring-your-own-key adapters—plus declared `"agent + robotics plugin"` rows (`C5`).
  - **Why:** Comparing only `claude` and `agy` is too narrow for a reference benchmark; broad agent, open-weight, and plugin coverage makes the leaderboard authoritative.
  - **Done when:** Every adapter available on the box passes a `robocoder run` smoke test emitting standard result/telemetry fields, and unavailable targets are documented as bring-your-own-key adapters against the adapter contract.

- **(B) Hugging Face Space for leaderboard + replays** — `M`
  - **What:** Host the public leaderboard and interactive run replays on a Hugging Face Space built from saved result bundles.
  - **Why:** Gives Robocoder a permanent, zero-setup home where ML and robotics practitioners already browse benchmarks and demos.
  - **Done when:** A reproducible Space build/sync script packages `results/index.json` and the replay viewer and passes a local container smoke test matching HF Spaces runtime constraints.

- **(C) Launch kit (drafts only)** — `S`
  - **What:** Prepare DRAFTS ONLY in `docs/launch/` (never posted or submitted by bots): an X thread built around the head-to-head clip, a Show HN post, and an arXiv-style method write-up.
  - **Why:** High-signal launch copy tied to real metrics and clips maximizes reach when ready while keeping all external publishing strictly human-only.
  - **Done when:** `docs/launch/` holds reviewed drafts for the X thread, Show HN post, and method write-up with explicit human-only publishing notes and zero automated posting code.

**Additional Distribution, Ecosystem, and API items:**

- **C5** — Benchmark DeepMind `robotics-antigravity-plugin` (`agy` / agents with vs. without plugin as declared leaderboard rows; see [COMPETITORS.md](COMPETITORS.md#google-deepmind-robotics-antigravity-plugin)) — `S`
- **D1** — Harbor-shaped task directory (`task.toml` with limits, seeds, version, resource needs) — `M`
- **D2** — Stable versioned Python API (`evaluate`, `solve`) and result JSON schema — `S`
- **D8** — Task authoring guide + `robocoder task check` validator (reference pass, zero fail, deterministic reset, time limit, grader audit) — `S`
- **D3** *(P2)* — MCP server exposing `run_episode`, `get_report`, and `render` with a metered budget — `M`
- **D4** *(P2)* — Export runs to MCAP or Rerun `.rrd` for Foxglove, Rerun, and `mujoco.sysid` — `M`
- **D5** *(P2)* — Import script wrapping pinned MuJoCo Menagerie / LeRobot models in a task template — `M`
- **D7** *(P2)* — Lifecycle hooks at attempt start, episode end, and failure — `M`

## Better agent output

7. **Richer feedback (failure summary + key frames)** — `M` · [Appendix A1 #3](#a1-ranked-steal-list) (folds in failure taxonomy [A1 #17](#a1-ranked-steal-list) and **A4** harness-written progress notes, `S`; extended by `A1`, `A2`, `A10`)
   - **What:** Generate a compact plain-text physical failure summary (typed failure code, key state/error/contact trends), cross-attempt progress notes, and selected key frames after each attempt.
   - **Why:** Pass/fail and raw tracebacks leave agents guessing why a robot fell or missed; physics-grounded feedback is the main edge over a generic coding harness.
   - **Done when:** `FEEDBACK.md` includes a structured plain-text failure summary and key-frame PNGs across all tasks, covered by snapshot tests and verified end-to-end in `loop.py`.

8. **Task ladders (stand, walk, rough terrain)** — `L` · [Appendix A1 #6](#a1-ranked-steal-list)
   - **What:** Build progressive multi-rung task families (stand -> walk -> rough terrain) on a reusable task spec layout.
   - **Why:** Isolated tasks either saturate or stay at 0%; ladders show cleanly where each model's control capability breaks down.
   - **Partial (2026-12-14, harder-tasks ladder, not the locomotion ladder):** `cartpole_swingup` ([17493d0](https://github.com/jdoseph/robocoder/commit/17493d0)), `block_push_wall` ([84e7a91](https://github.com/jdoseph/robocoder/commit/84e7a91)) and `acrobot_swingup` ([4aa5622](https://github.com/jdoseph/robocoder/commit/4aa5622)) were added with tiers (`robocoder list` sorts by tier rank). Reference controllers pass 250/250 nominal and 250/250, 249/250, 250/250 held-out seeds. Calibration is claude haiku with 3 trials per task only (cartpole_swingup through the harness, the other two with haiku as a Claude Code subagent because the nested CLI could not log in), so it shows the tasks are not one-shot by haiku, not that they separate agents. The locomotion rungs below are still open.
   - **Done when:** A 3-rung locomotion ladder (`stand`, `walk`, `rough_terrain`) ships with MJCF scenes, passing `robocoder reference` controllers, failing zero-action tests, and a documented task-spec structure.

9. **Cost per success (`$` and minutes per solve)** — `S` · [Appendix A1 #9](#a1-ranked-steal-list), [Architecture: Leaderboard metrics](ARCHITECTURE.md#leaderboard-metrics)
   - **What:** Compute and rank agents by dollars per solved task and wall-clock minutes per solved task on the leaderboard (leaving missing telemetry blank, never estimated).
   - **Why:** Pass rate alone hides burn rate; users care what a solve costs in money and time.
   - **Done when:** `leaderboard.py` and `web/app.js` render `$/solve` and `min/solve` identically, with unit tests covering solved, unsolved, and missing-telemetry runs.
   - **Status: DONE for the leaderboard and viewer (cost / tokens per solve).** `cost / solve` and `tokens / solve` columns in `LEADERBOARD.md` and `#leaderboard`, defined in the `leaderboard.py` docstring: spend over all records of all runs, divided by solved complete trials, `unknown` unless every record is known, `no solves` at zero successes. Tests: `tests/test_cost_per_success.py` and `web/tests/cost-per-success.spec.mjs` (Python/JS parity). `agy` tokens are captured (`parse_agy_result`, `tests/test_agy_usage.py`); agy reports no `$`, so its `cost / solve` stays `unknown`. Not done: `min/solve`.

**Additional Agent quality items:**

- **A1** — Time-series feedback PNG plots (error, angle, contacts, actions) in `FEEDBACK.md` — `S`
- **A2** — Action diagnostics in feedback (clip frequency, peak action, smoothness per seed) — `S`
- **A3** — *DONE 2026-12-15, see Architecture: attempt memory.* Fork next attempt from best attempt so far (not latest) and tell the agent — `M`
- **A5** — Abstraction-level tracks reporting raw 50 Hz and optional higher-level action APIs separately — `M`
- **A10** — Event-based feedback frame selection (first contact, drop, fall, closest approach) over even spacing — `S`
- **A11** — Prompt, tool-limit, and turn-cap parity across all agent adapters, recorded in results — `S`
- **A6** *(P2)* — Metered practice rollouts on visible seeds counted in budget (requires jail) — `M`
- **A7** *(P2)* — Parallel candidate attempts (`N` candidates, keep best on visible seeds, charge all `N`) — `M`
- **A8** *(P2)* — Cross-task read-only skill library of earlier solved controllers (declared condition) — `S`
- **A9** *(P2)* — Optional two-step planner/executor split reported as a separate leaderboard row — `M`

## Viral

10. **Head-to-head 3D browser replay on the same seed** — `L` · [Appendix A1 #18](#a1-ranked-steal-list)
    - **What:** Synchronized side-by-side 3D MuJoCo replay in `web/` (using MuJoCo WASM `U10` from saved trajectories for static/HF Space hosting) comparing two agents on the same task and seed with scrubbed timeline, metrics, and optional pairwise vote (`C3`).
    - **Why:** Small GIFs hide spatial failure modes; interactive head-to-head 3D replays make model differences immediately obvious and shareable.
    - **Done when:** `web/` plays two saved trajectories side by side on the same seed in 3D with synchronized playback controls, verified by a Playwright test with zero console errors.

11. **"Watch it learn" timelapse clip export** — `S` · [Appendix A1 #18](#a1-ranked-steal-list)
    - **What:** Stitch attempts `1..N` of a run into one labeled MP4/GIF showing attempt number, failure reason, and metric progression through the solve.
    - **Why:** Seeing a robot go from immediate collapse on attempt 1 to clean control on attempt 4 is the clearest 15-second demo of agentic robot coding.
    - **Done when:** A CLI command exports a labeled multi-attempt MP4/GIF artifact from a saved run, verified by a test checking valid video output and expected attempt segments.

12. **Public "beat the frontier model" challenge (Rust sandbox if justified)** — `L` · [Architecture: Future Rust sandbox runner](ARCHITECTURE.md#future-rust-sandbox-runner), [Appendix A1 #7 & #20](#a1-ranked-steal-list)
    - **What:** Publish a verifiable public submission flow with a public/private hidden seed split (preferring running submitted agents over uploaded controllers) to beat frontier baselines, adding `robocoder-runner` in Rust (namespaces, Landlock, seccomp, cgroups) only if untrusted hosting or IPC measurements justify it.
    - **Why:** Public challenges drive external engagement, while gating the Rust runner on measured need avoids premature two-language complexity.
    - **Done when:** An external submission is graded end-to-end against held-out seeds into a verifiable leaderboard bundle; if Rust is triggered, `robocoder-runner` passes the `ControllerProcess` protocol tests and sandbox escape tests.

13. **SO-101 sim-to-real** — `M` · *PROGRESSED (2026-12-13): sim tasks `so101_reach` and `so101_pick_place` done (the latter shares the vendored model; real gripper contact, release check) (vendored Menagerie model ~2.6 MB incl. decimated meshes, LeRobot joint order and normalized `.pos` mapping, safety envelope in position mode, reference passes visible + held-out seeds). **Not done:** the LeRobot adapter test against real LeRobot, model fetched by script instead of vendored, any hardware run, calibration check (R6).* · [Architecture: Contracts](ARCHITECTURE.md#contracts) (requires P0 `R3` safety envelope and `R2` pre-flight check before any hardware run)
    - **What:** Add a pick or reach task using MuJoCo Menagerie's SO-ARM100/101 model, with an observation/action interface designed so the same `controller.py` can later drive a real SO-101 via Hugging Face LeRobot.
    - **Why:** Mapping a sim benchmark directly onto an affordable, widely owned desktop arm turns sim wins into real-world robot demos.
    - **Done when:** An `so101_reach` (or `so101_pick`) task fetches the pinned Menagerie model via script (no heavy meshes in git), passes `robocoder reference` and fails zero-action, and includes an adapter test verifying 1:1 joint state/action mapping to LeRobot SO-101 conventions.

**Additional Real-robot items (for #13):**

- **R1** — SO-101 system identification via `mujoco.sysid` (24 dynamics params + command delay from teleop log; feeds #3) — `M`
- **R2** — Pre-flight hardware check (port, calibration loaded, joint ranges, motor response, plain-English errors) — `M`
- **R4** — Sim rehearsal of the `R3` safety envelope reporting clamp trigger frequency — `S`
- **R5** *(P2)* — Real vs. sim synchronized overlay (joint states + camera video over sim replay) — `M`
- **R6** *(P2)* — Guided SO-101 calibration helper (incl. `wrist_roll` start position and leader/follower zero check) — `M`
- **R7** *(P2)* — Phone browser as run camera uploading real clips to the run page — `M`
- **R8** *(P2)* — Hardware-in-the-loop command/read latency measured and modeled as sim action delay — `S`
- **R9** *(P2)* — Export real rollouts in Hugging Face `LeRobotDataset` format — `S`

**Additional Community and viral items:**

- **C2** — Human vs. agent track ranking hand-written controllers alongside agents on equal tasks/budget — `S`
- **C1** *(P2)* — Weekly challenge rounds with public mid-week board and private final hidden-seed score — `M`
- **C3** *(P2)* — Pairwise human preference votes on anonymous head-to-head replays ranked by Bradley-Terry with CIs — `M`
- **C4** *(P2)* — Community task submissions auto-verified by grader audit (`T2`) and reference checks — `M`
- **C6** *(P2)* — Embeddable replay iframe/web component for external sites — `S`
- **C7** *(P2)* — Failure hall of fame gallery auto-curated by metrics (fastest fall, biggest overshoot) — `S`
- **C8** *(P2)* — Task of the day from user-submitted desk photos (after task builder `D`) — `L`

## P2

- **Microduck stand-up (sim only)** — `M` · [Appendix A1 #6](#a1-ranked-steal-list)
  - **What:** Add a sim-only stand-up/balance task using Pollen Robotics' Apache-2.0 Microduck MJCF (15 position actuators; open-loop `STAND` keyframe currently falls, so build a balancing reference controller first or fall back to starting from `SIT`; fetch ~25 MB meshes via a commit-pinned script).
  - **Why:** A recognizable open-source biped makes a strong later benchmark task once core scoring and viral items ship.
  - **Done when:** A commit-pinned fetch script retrieves the Microduck assets outside git, the reference controller passes `robocoder reference` across default seeds, and open-loop `STAND` / zero-action tests fail.
- so101_reach `ee_jac` removal: decision deferred (needs documented kinematic chain + numpy FK/IK reference; not done in the 2026-12-13 review pass).


## Appendix: research that still matters

Condensed from the former landscape, backlog-research and must-have docs (research dated 2026-12-13/14). Item IDs elsewhere in this file refer to it.

### A1. Ranked steal list

Numbers are the `#N` references used in the roadmap items above. Effort and sources were dropped; the mapped roadmap item holds the status.

1. Hidden verifier and held-out seeds. 2. Multiple trials, `pass@1`, `pass^k`, CIs. 3. Eureka-style physical feedback (time series plus key frames). 4. Anti-cheat and diff invariants. 5. Partial credit. 6. Harbor-shaped task directory (D1). 7. Per-trial isolation and pinned environment. 8. Headless-run hardening (nonzero exit, empty output, hangs as typed failures). 9. Cost, token and time per success. 10. Deterministic replay with linear trajectory. 11. Agent-agnostic adapter plus MCP sim tools (D3). 12. Fork from best attempt (A3). 13. Harness-written progress file (A4). 14. Parallel rollouts (O4). 15. Retry and resume sets (O1). 16. Re-grade stored runs (T3). 17. Failure taxonomy. 18. Review UI with triage. 19. CI mode (`robocoder ci`, regression gates against a stored baseline). 20. Open reproducibility bundle (T12). 21. Contamination control (T8, T9). 22. Lifecycle hooks (D7). 23. Planner/executor split (A9). 24. Compact API map (low value while the controller interface stays small).

### A2. What would make robocoder stand out

Judgments scoped to the sources read, not a survey of everything that exists.

1. **Physics-grounded fix loop:** feed back time series and frames after each attempt (A1 #3, #5). General coding harnesses do not.
2. **A leaderboard you can trust:** held-out seeds, hidden verifier, tamper checks, k trials, intervals, published as a bundle anyone can rerun (#1, #2, #4, #20).
3. **Head-to-head agents with cost per success** on the same physical tasks (#9, #11).
4. **A viewer that explains:** video, metric traces and controller diff on one timeline, with failure types and triage (#17, #18).
5. **A task format others can add to:** Harbor-shaped directory with versioning and re-grading (#6, #16).
6. Own proposal: a robustness battery re-running a passing controller under perturbed mass, friction and sensor noise.

**Signature idea (chosen over a live real-robot lab and a shared failure memory):** "sentence to robot to proof". Real-robot policy leaderboards (AutoEval, Baseline Robotics, RoboColosseum, RoboArena) need hardware and cannot replay bit-exactly; a public failure memory leaks task knowledge and helps every entrant equally; DeepMind's `robotics-antigravity-plugin` covers write, sim and run but offers no checkable certificate. See [COMPETITORS.md](COMPETITORS.md).

### A3. Findings and refinements to keep

- **MuJoCo Playground SO-101 sysid** fits 24 dynamics parameters plus command delay from one teleop log: the tool for R1 and for centring SO-101 domain randomization.
- **Real-arm pain points** (LeRobot issues #3193 wrist_roll calibration, #1483 `max_relative_target` defaults to None): motivate R2, R3, R6.
- **Abstraction level matters** (CaP-X): robocoder measures only raw 50 Hz control (A5).
- **Public/private split** as on Kaggle: public board on one hidden seed set, final ranking on a second set released at round end; prefer running the submitted agent over accepting a controller (item 12, C1).
- **Pairwise 3D comparisons produce fewer ties** (Arena): supports C3 and item 10. MuJoCo has official WASM bindings (WIP): U10.
- **Harness vs model:** Surge and Terminal-Bench reports say reasoning effort and harness choice move scores as much as the model; no scaffold or effort ablation exists on the board yet (open, not yet numbered).
- **CPU-only, seconds-per-eval design** is an advantage over GPU-bound benchmarks (CaP-X, ManiSkill); keep it.
- Pain points avoided by design: tests that reject correct solutions (verifier checks outcomes with tolerances, reference must pass), reward hacking (hidden verifier, held-out seeds, tamper checks), bare-percentage leaderboards (CIs), shared state between trials (fresh workdir), silent headless failures (typed agent errors), unsafe sandboxes (no network by default).
- Refinements: jail the agent CLI as well as the controller and record the jail mode; show the generated check in plain English before running; generate explanations from typed codes with templates first; add "agent + plugin" as a separate declared row (C5).

### A4. QA risk: bug classes to test

The 24 classes from the original review (code read at `610b365`; several since fixed, see [QA.md](QA.md) for current status): 1 static server exposure (fixed, O5); 2 agent errors consume attempts (fixed, T1); 3 best-run selection rewards reruns (fixed, T7); 4 held-out seeds public and fixed (T5 salt, needs a salted round); 5 held-out feedback coarse, hill-climbing by rerun; 6 wall-clock timeouts under load (fixed, T4; flake detector O8 open); 7 silent action clipping (A2); 8 episode end-condition boundaries; 9 substep rounding when timestep does not divide the control period; 10 rendering drops velocities; 11 clip playback speed varies with episode length; 12 clips only showed seed 0 (fixed `4943f21`); 13 controller reads unrestricted outside the jail; 14 ctypes and raw syscalls bypass the audit hook; 15 protocol reply-size cap; 16 numpy scalars in observations; 17 brittle result loading (O9); 18 Python/JS metric schema drift, needs a parity test per new metric; 19 result filenames use UTC dates; 20 token accounting gaps (missing telemetry must render `-`, never 0); 21 agent CLI changes between versions; 22 temp directory leaks on SIGKILL; 23 web input handling (special-character run ids, duplicates, missing fields); 24 concurrent runs writing `results/`.

Other open audit notes (checked 2026-12-14, re-check before acting): the verify-robocoder skill does not cover `#/play`; `docs/design/playground.md` slice 0 still says key redaction is "not present" though O10 landed; many GitHub issues whose fixes are committed may still be open.

### A5. Things not to build

- A live physical robot lab as the first signature (see A2).
- Elaborate multi-agent orchestration or big skill bundles (Surge measured 8x cost for no clear gain).
- More static anti-cheat rules as the main defence: the jail is the boundary, detectors are evidence.
- A public failure memory readable during scored rounds (offer only as a declared condition).
- Trusting self-reported benchmark wins: require certificates.
- Graders with unstated rules: every task brief must state exactly what the check tests.
- A Rust rewrite before public submissions exist (item 12 trigger).
- Microduck tasks, WASM execution and photo-to-task before trust and first use are solid (they remain listed as P2 above).
- Chasing task count for its own sake: new tasks help only if they separate agents.
- Naming: RoboHarness ships a model called "RoboCoder-27B"; check naming before launch.
