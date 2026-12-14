# robocoder: must-have features

Written 2026-12-14 ~08:50 JST from a read-only scan at `317c1cd` and fresh outside research; claims re-verified against `origin/main` at `b10abf8` on 2026-12-14 (items that changed since are marked **FIXED** or **UPDATED**). Backlog IDs (T*, A*, U*, R*, C*, D*, O*) refer to [BACKLOG_RESEARCH.md](BACKLOG_RESEARCH.md); letters (A)-(J) and numbers 1-13 refer to [HARNESS_ROADMAP.md](HARNESS_ROADMAP.md).

## Section 0: Signature idea

The user wants robocoder to be unlike anything else. Three candidate identities were checked against prior art.

**(a) A real-robot leaderboard: a live-streamed physical SO-101 lab where any agent's code runs on real hardware remotely and is scored by camera.**
Already done in substance, for robot *policies*. Closest:
- [AutoEval](https://auto-eval.github.io/): "autonomously evaluates generalist robot policies in the real world 24/7 ... Users can submit policies through an online dashboard, and get back detailed evaluation report (success rates, videos, etc.)."
- [Baseline Robotics](https://baseline-robotics.com/): "Benchmark robot policies on real hardware. Submit a policy and we run it on a station, billed by the minute."
- [RoboColosseum](https://robocolosseum.ai/): real-robot leaderboard across 327 scenes on Franka, SO-ARM101 and YAM; "Every run, failures included, is published on Hugging Face."
- [RoboArena](https://robo-arena.github.io/): distributed real-world evaluation by volunteer labs.
None of these score *code written by coding agents*, so there is a narrow gap. But it needs hardware nobody on the project owns, a human to reset scenes, and it cannot be replayed bit-exactly, which cuts against the trust angle. Verdict: not first.

**(b) A shared failure memory: every run's failures become a public dataset that makes the next agent better.**
Already done in pieces. Closest:
- [Robota-RSI](https://arxiv.org/abs/2612.13193) (NVIDIA, Dec 2026): "Coding agents revise harness instructions and executable tools using execution feedback while model weights remain fixed ... raises Opus 5.5 success from 9.1% to 49.4%."
- [S-Code verified experiences](https://arxiv.org/abs/2612.07455) (Dec 2026): a coding harness that "turns an agent's verified repairs into short reusable lessons", +10.6 to +12.0 points.
- [ExpeL](https://arxiv.org/html/2308.10144): agents learn from past experiences across tasks.
- Backlog A8 already lists a cross-task skill library.
A public memory also helps every entrant equally and leaks task knowledge, so it weakens a leaderboard. Verdict: good feature, weak identity.

**(c) Sentence to robot to proof: a plain-English goal produces code, a sim, a real run, and a verifiable certificate of the score.**
The front half exists. DeepMind's [robotics-antigravity-plugin](https://github.com/google-deepmind/robotics-antigravity-plugin) (566 stars) says: "Your agent writes the controller, tests it in MuJoCo simulation, and runs the same code on a real robot arm." The back half, a certificate anyone can check, is not offered by any robotics benchmark found. The general idea exists for ML benchmarks: [BenchCT, "Certificate Transparency for ML Benchmarks"](https://arxiv.org/abs/2612.10314) (Dec 2026) produces "a publicly verifiable certificate of the model's performance", using confidential VMs, for MMLU, HumanEval and SWE-bench Lite. robocoder already has most of the machinery: deterministic replay with a per-step hash chain, a pinned dependency lock, task versions, and salted held-out seeds. What is missing is packaging it: leaderboard rows carry `"replay": null` and no replay logs are kept under `runs/` or `results/`.

**Recommendation: (c), narrowed to "every score comes with a proof anyone can re-run".** Suggested sentence: *Type what the robot should do; watch AI agents write the code; every score ships with a certificate anyone can re-simulate and check.* Reasons: it builds on code already in the repo, it is the trust angle that separates robocoder from the DeepMind plugin and CaP-X, and it does not need hardware. Add (a) later as "the certificate, checked on a real SO-101", and use (b) only as an opt-in, declared condition.

## Section 1: Shipped vs. missing

**Overnight (2026-12-13 09:40 JST to 2026-12-14 08:26 JST): 181 commits, about 50 of them fixes** (count taken at `317c1cd`). Shipped:
- Trust: per-trial bubblewrap jail, CI on 3.12/3.13, agent errors separated from failures (T1), mean-over-trials ranking (T7), salted held-out seeds (T5), grader audit suite (T2), task versioning and regrade (T3), multi-trial pass@1 with Wilson CI and pass^k, domain randomization on held-out seeds, partial credit, static and runtime anti-cheat, leak audit (T6), deterministic replay with randomization and latency, dependency lock and `env-check` (O3).
- Ops: `run --resume` and `robocoder suite` with crash-safe state and per-job locks (O1), exit codes, secret redaction (O10) and about 15 redaction/symlink hardening fixes.
- Robots: SO-101 reach and pick-and-place in sim, safety envelope parts 1-2 (R3 sim slice).
- Agents: config-driven TOML adapters for Codex, Gemini CLI, Aider and Cursor.
- Playground: read-only `#/play` shell (slice 1), typed custom task spec with check terms and `robocoder spec check` (slice 2), `HttpLlmAgent` with streaming and cancel (slice 3, library only), slice 4 design for `robocoder serve` (not built). Since `317c1cd`: `robocoder run --spec` / `--task custom_<hash12>` (`54aefdf`).
- 28 feature videos in `docs/videos/` (26 at `317c1cd`).

**Since the scan (`317c1cd` to `b10abf8`), audit bugs 1, 5, 6 and 9 below were fixed:** attempt clip shows the first failing seed (`4943f21`), per-step controller timeouts use CPU time with wall clock as a backstop (`29daac4`, follow-up `b10abf8`, #76), CLI agents get an environment allowlist (`dad8f19`), and the so101_reach reference handles targets behind the base with the xfail removed (`dc692e8`).

**Tests at `317c1cd` (run on a copy in `/tmp/rc-scan`; not re-counted here, see [QA.md](QA.md) for the current run):** pytest 1653 passed, 1 skipped (wheel packaging test, passes when enabled with `ROBOCODER_TEST_WHEEL=1`: 4 passed), 1 xfailed (the so101_reach reference weakness, since fixed in `dc692e8`). Playwright 46 passed. verify-robocoder: doctor OK, `drive_eval.sh cartpole_balance` exit 0, viewer drive on real `/results/index.json` with 0 page errors and 0 failed requests. CI on GitHub is green at `317c1cd`.

**The gap that matters most: the leaderboard has not moved.** `results/` still holds the same 10 runs from the morning of 2026-12-13. All are `heldout_mode: public-dev` (no salt file exists on the box), every cell has 1 trial, `model` is `"default"`, `max_attempts` is null, and `replay` is null. Only agy, claude and scripted appear; claude has 2 of 7 tasks; neither SO-101 task has any agent run; no adapter agent has ever run for real. LEADERBOARD.md says "10 run(s) were graded under older or unknown task rules". The harness got much more trustworthy overnight, but it has produced no new evidence.

**Half-done:** playground (slices 1-3 landed, no run flow, no plain-English translator), R3 (no collision checks, no hardware backend), adapters (fake-CLI tests only), anti-cheat (no observation-perturbation check).

**Missing from the backlog's own list:** T10 budget/CLI version recording, T12 reproducibility bundle, A1/A2/A10 feedback plots and diagnostics, F plain-English explanations, B HF Space, C5 plugin comparison.

**Housekeeping:** all 76 GitHub issues (#1 to #76) are open as of this check, including #62-#67 whose fixes are committed.

## Section 2: Ranked must-haves

| # | Must-have | Effort | Status |
|---|---|---|---|
| 1 | A real leaderboard round | M | RE-PRIORITIZE (open v1 item, multi-trial #2) |
| 2 | Score certificates (replay bundle per row) | M | RE-PRIORITIZE T12 |
| 3 | Tasks that separate agents, plus a ladder | L | RE-PRIORITIZE ladder #8, T9 |
| 4 | Record the full evaluation budget and versions | S | RE-PRIORITIZE T10, A11 |
| 5 | Playground run flow (`robocoder serve`) | M | QUEUED (E, slice 4) |
| 6 | Plain-English task builder and explanations | M | QUEUED (D slice 5, F, U6) |
| 7 | Better feedback: event frames, plots, action diagnostics | S-M | RE-PRIORITIZE #7, A1, A2, A10 |
| 8 | ~~CPU-time timeouts~~ (T4 DONE `29daac4`); parallel trials: `--workers` exists, rate-limit and load caveats remain | S | PARTLY DONE |
| 9 | Verify adapter agents for real; record CLI versions | S | RE-PRIORITIZE (A) |
| 10 | Harness-written attempt memory and fork from best | S-M | RE-PRIORITIZE A3, A4 |
| 11 | Measure harness vs model (effort and scaffold ablation) | S | NEW |
| 12 | Agent egress control (env allowlist DONE `dad8f19`; egress allowlist DONE) | M | DONE (host lists unverified per CLI) |
| 13 | Goal preview and cost estimate before a run | S-M | RE-PRIORITIZE U2, U3 |
| 14 | Task authoring checker `robocoder task check` | S | RE-PRIORITIZE D8 |
| 15 | Hugging Face Space viewer with certificates | M | QUEUED (B) |
| 16 | DeepMind plugin comparison rows | S | RE-PRIORITIZE C5 |
| 17 | Shareable replay links and clip export | M | QUEUED (G) |
| 18 | Human vs agent track | S | RE-PRIORITIZE C2 |
| 19 | Private task set | M | RE-PRIORITIZE T8 |
| 20 | SO-101 hardware path: collision checks, LeRobot backend, pre-flight | L | RE-PRIORITIZE R3, R2, #13 |

1. **A real leaderboard round.** Run every agent on all 7 tasks, k >= 5 trials, with a salted held-out round, and publish it. *Why:* a harness with no current scores cannot be "the best"; the CIs on the board today are [21%, 100%]. *Evidence:* `results/index.json` (all `public-dev`, `trial: 0`); LEADERBOARD.md trials table. Roadmap "Real claude runs on block_push, pick_place, and biped push" is still open.

2. **Score certificates.** For each leaderboard row, publish a bundle: controller file and sha256, task version and hash, lock file hash, held-out round id and salt fingerprint, seed list commitment, per-seed action logs and hash chains, plus one command (`robocoder verify <bundle>`) that re-simulates and reports verified/diverged. *Why:* this is the signature idea, and replay already exists. *Evidence:* `results/index.json` has `"replay": null` on every attempt; `find runs results -name '*.gz'` returns 0. [BenchCT](https://arxiv.org/abs/2612.10314): "Any third party must trust they performed a faithful audit."

3. **Tasks that separate agents, plus a ladder.** Frontier agents solve cartpole, arm_reach and block_push on the first attempt, so the board cannot rank them. Add harder tasks (contact-rich SO-101 stacking, biped walking, tasks that need frames) and ladders of increasing difficulty. *Why:* "Terminal Bench 4 Is Saturated" ([link](https://preferencemodel.com/blog/terminal-bench-4-is-saturated/)); CaP-X needed 100+ tasks. *Evidence:* LEADERBOARD.md, agy 1 attempt on all three tasks.

4. **Record the full evaluation budget and versions.** Store max attempts, seed counts, timeouts, jail mode, agent CLI name and version, and model id in every result. *Why:* runs are only comparable at equal budget, and the CLIs change often. *Evidence:* `results/index.json` shows `"model": "default"`, `"reported_model": null`, `"max_attempts": null`.

5. **Playground run flow.** Build slice 4 as designed: loopback `robocoder serve`, BYO key in a header, SSE, preview/confirm, cancel. *Why:* this is the "average human" entry point. *Evidence:* `docs/design/playground.md` "Slice 4 design ... Status: design only, not built"; no `serve` subcommand in `robocoder/cli.py`.

6. **Plain-English task builder and explanations.** Slice 5: goal text to validated spec JSON, with the English check rendered from the compiled terms; failure reasons shown as plain sentences. *Why:* non-experts describe goals, not specs. Keep explanations templated from typed codes so they cannot contradict the verdict.

7. **Better feedback.** Pick frames at events (first contact, drop, fall), add PNG plots of error and actions, and report action clipping. *Why:* CaP-X found "structured execution feedback, visual differencing" substantially improve robustness ([arXiv:2603.22435](https://arxiv.org/abs/2603.22435)). A Reddit builder of an overnight MuJoCo loop wrote that visual feedback gives "better qualitative feedbacks for next trial" ([r/robotics](https://reddit.com/r/robotics/comments/1romucz/autonomous_overnight_experiment_loop_for_robot/)). *Evidence:* frames are evenly spaced (e.g. `frame_0000, frame_0015, ...`), and no plotting code exists in `robocoder/*.py`.

8. **CPU-time timeouts, then parallel trials.** *Why:* k=5 across many agents makes the box busy, and wall-clock limits then turn passes into timeouts. **UPDATED:** the CPU-time half is done: `29daac4` charges each step to the CPU time of the controller process tree (read from `/proc`, `process_tree_cpu` in `robocoder/sandbox.py`) with the wall clock only as a backstop, and `b10abf8` (#76) makes the timeout message name the backstop when `/proc` is unreadable. Still open: `--workers` already runs a process pool, but it does not cap agent API rate limits, and a per-task CPU budget has not been measured under heavy load on a shared box.

9. **Verify adapter agents for real.** Install and run Codex, Gemini CLI, Aider and Cursor at least once each, and fix the flags. *Why:* "more agents on the board" was approved, but the configs are "tested here only against fake CLIs" (README). None of those binaries is installed on the box.

10. **Harness-written attempt memory and fork from best.** Give each attempt a short lessons file and start from the best attempt so far. *Why:* results should not depend on each CLI's own memory; S-Code reports gains from verified lessons.

11. **Measure harness vs model.** Report rows for the same model at different reasoning efforts and with or without a robotics plugin. *Why:* Surge found "letting Claude think harder beat all of them" and a 37-skill harness "cost 8× as much, and still performed worse" ([Surge](https://surgehq.ai/blog/benchmarking-coding-agent-harnesses)). A post on Terminal-Bench 4.0 says the same model scored differently under two harnesses ([X](https://x.com/stretchcloud/status/2122174822046187639)). This tells the user where effort is worth spending.

12. **Agent egress control and env allowlist.** Restrict agent CLI network to model APIs, and pass CLI agents an allowlisted environment. *Why:* Cursor found agents retrieve answers from the web, and "agentic coding benchmarks also need controlled runtime environments" ([Cursor](https://cursor.com/blog/reward-hacking-coding-benchmarks)). **UPDATED:** the environment half is done: `dad8f19` replaced the copy of `os.environ` with `BASE_ENV_ALLOW` plus per-agent `env_allow` in `robocoder/agents/base.py` (`ROBOCODER_HELDOUT_*` is never passed). **Egress is done:** under the bwrap jail the agent runs with no network interfaces and reaches only its model API hosts through an allowlist CONNECT proxy (`--egress off` to opt out, recorded in provenance; `robocoder/egress.py`, [ARCHITECTURE.md](ARCHITECTURE.md)). Still open: verify host lists against real CLI runs.

13. **Goal preview and cost estimate before a run.** Show the initial scene and the English check, and a cost range, before spending calls. Already in the slice 4 design.

14. **`robocoder task check`.** Reference passes, zero-action fails, deterministic reset, grader audit, for contributed and generated tasks.

15. **Hugging Face Space.** Host the viewer and certificates where the robotics crowd is.

16. **DeepMind plugin comparison.** Rows with and without the plugin.

17. **Shareable replay links and clips.** Phone-friendly, with the certificate attached.

18. **Human vs agent track.** Cheap and easy to share; CaP-X reports a 56-point gap to humans.

19. **Private task set.** Needed once submissions open.

20. **SO-101 hardware path.** Collision checks, a LeRobot backend, pre-flight and calibration checks. Last, because nobody has the arm yet.

## Section 3: Bugs found

1. **FIXED (`4943f21`): a failed attempt's clip could show a pass.** `make_clip` always encoded seed 0. In `runs/20261213_090625_claude_arm_reach/attempt_1`, seeds 0 and 1 passed and seed 2 failed, so the clip `results/clips/a012a578_a1.mp4` showed a success for a failed attempt. `pick_clip_seed` in `robocoder/loop.py` now picks the first failing seed (else seed 0), the choice is recorded, the viewer shows it, and `tests/test_clip_seed.py` covers it. The already-published clip file in `results/` was last changed in `67759e5` and was not regenerated.
2. **Held-out scoring on the public board is the public fallback.** Every result is `public-dev`, and no `.robocoder/heldout_salt` exists. The rotation feature (T5) is built but unused for published results.
3. **Published results are not replayable.** `"replay": null` on every attempt in `results/index.json`, and no replay logs under `runs/` or `results/`. Anyone checking a row has to trust it.
4. **Budget and model not recorded.** `"max_attempts": null`, `"model": "default"`, `"reported_model": null` in the published results (T10).
5. **FIXED (`29daac4`, follow-up `b10abf8`): wall-clock step timeouts.** T4. Load could cause false failures; the step limit is now CPU time of the controller process tree, tested in `tests/test_sandbox.py`.
6. **FIXED (`dad8f19`): CLI agents inherited the whole environment.** `filtered_env` in `robocoder/agents/base.py` now passes only an allowlist; tests in `tests/test_agent_env_allowlist.py`.
7. **Short run ids.** `robocoder/loop.py:296` uses 8 hex chars (still true). The slice 4 design already plans a separate server id and cancel token; keep that.
8. **Unbounded compiled-spec cache.** `robocoder/spec.py:582` `_COMPILED` never evicts (still true) and each entry owns a temp dir. Known in the slice 4 design; fix before serving.
9. **FIXED (`dc692e8`): so101_reach reference was fragile.** It stuck on about 0.5% of seeds (pan pinned at a limit) because targets behind the base were not handled. The reference now handles them and the xfail in `tests/test_so101_reach.py` is gone.
10. **Fixed issues left open.** All 76 GitHub issues are open, including ones fixed in commits (#62-#67). Still true. Close them so QA status is readable.
11. **Verify skill does not cover the playground** (still true: no `#/play` or `play.js` in `.cursor/skills/verify-robocoder/*.md`). `.cursor/skills/verify-robocoder/` never mentions `#/play` or `play.js`.
12. **Stale design notes.** `docs/design/playground.md` slice 0 says log redaction for keys is "not present", but O10 landed later. Minor.
13. **Result filenames use UTC dates** (QA class 19), still open per [QA.md](QA.md).

## Section 4: Things not to build

- **A live physical robot lab as the first signature.** AutoEval, Baseline Robotics, RoboColosseum and RoboArena already run remote real-robot evaluation, it needs hardware and human resets, and real runs cannot be replayed exactly.
- **Elaborate multi-agent orchestration, planner/reviewer stacks, or big skill bundles.** Surge measured a 37-skill setup costing 8x with no clear gain; Berkeley-style "Harness Tax" posts report up to 5.1x cost for the same model ([X](https://x.com/PatchOnChain/status/2131872490024833370)).
- **More static anti-cheat rules as the main defence.** The repo already needed fixes for bypasses (#17, #18, #25) and false positives (#16, #20, #23, #26). Keep the jail as the boundary and detectors as evidence.
- **A public failure memory that every entrant can read during scored rounds.** It leaks task knowledge and helps everyone equally. Offer it only as a declared condition.
- **Trusting self-reported benchmark wins.** "The top three submissions to Terminal-Bench 2 are guilty of cheating" ([Davis Brown et al.](https://davisrbrown.com/blog/cheating-agents.html)). Require certificates instead.
- **Graders with unstated rules.** Terminal-Bench 4 had 41 of 65 tasks where "models could do honest, correct work and still fail, because the grader checked a rule the instructions never clearly stated." Every task brief must state exactly what the check tests.
- **A Rust rewrite now.** The README's trigger (public submissions) has not happened.
- **Microduck tasks, WASM execution, photo-to-task.** Large, and not needed for trust or first use.
- **Chasing task count for its own sake.** More tasks help only if they separate agents; CaP-X's scale is not the differentiator.
- **Name confusion.** RoboHarness ships a model called "RoboCoder-27B" ([HF](https://huggingface.co/papers/2610.14018)). Check naming before launch.
