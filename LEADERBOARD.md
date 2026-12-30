# Leaderboard

> **PREVIEW: this leaderboard is not final. Unmet conditions: Every agent x task pair has k>=5 trials (9 of 21 agent x task pairs have fewer than 5 ranking-eligible trials); Every row records model, CLI version, budget and a hash-chained replay (59 of 151 rows lack provenance or a hash chain).**

- met: Every grader audit passes (robocoder audit) (45/45 audit controllers ok)
- met: Only salted held-out seeds are used (all results used salted seeds)
- UNMET: Every agent x task pair has k>=5 trials (9 of 21 agent x task pairs have fewer than 5 ranking-eligible trials)
- UNMET: Every row records model, CLI version, budget and a hash-chained replay (59 of 151 rows lack provenance or a hash chain)
- met: Step limits are CPU-time based (shipped in 29daac4)
- met: robocoder verify reproduces every published row on a clean checkout (all 86 published rows verified)

## Ranking (eligible results only)

| rank | agent | tasks | min trials / task | pass rate (95% CI) | mean score (95% CI) | status |
|---|---|---|---|---|---|---|
| 1 | agy (gemini-4-neon-high) | 8 | 1 | 100% [86%, 100%] | 100% [100%, 100%] | preview: insufficient trials (<5) |
| 2 | claude | 12 | 4 | 85% [73%, 92%] | 97% [94%, 100%] | preview: insufficient trials (<5) |

_0 public-dev and 58 legacy (salted, no provenance or chain) results are listed in the tables below but excluded from the ranking. 7 leak-flagged result(s) (the agent read or mentioned answer files) are excluded from the ranking too. Pass rate: pooled solved / complete trials with the Wilson 95% interval; mean score: normal-approximation 95% interval._

Per-trial ledger: [runs.csv](runs.csv).

## Overall

| agent | trials solved / complete | incomplete | agent errors | pass rate | mean attempts to solve | median wall time | tokens | cost | cost / solve | tokens / solve | held-out pass rate | partial credit | leak flags |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| agy (gemini-4-neon-high) | 24 / 24 | 41 | 106 | 100% | 1.1 | 8m56s | 4,305,816 | - | unknown | unknown | 100% | 100% | 1 / 65 |
| claude | 54 / 65 | 21 | 31 | 83% | 1.6 | 2m21s | 25,531,041 | $26.46 | unknown | unknown | 99% | 97% | 6 / 86 |

_Incomplete runs (agent crash or usage limit) are excluded from pass rate; they are not controller failures. Tokens and cost include them._

## Per task

| agent | acrobot_swingup | arm_reach | biped_balance | block_push | block_push_wall | cartpole_balance | cartpole_swingup | pick_place | so101_insert | so101_pick_place | so101_reach | so101_stack | so101_stack_three |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| agy (gemini-4-neon-high) | ⚠ incomplete: usage limit | ✓ 4/4 (1 att, 3m33s) | ✓ 2/2 (1 att, 28m52s) | ✓ 4/4 (1 att, 15m35s) | ⚠ incomplete: usage limit | ✓ 5/5 (1 att, 1m21s) | ⚠ incomplete: usage limit | ✓ 4/4 (1 att, 3m45s) | ✓ 2/2 (1 att, 8m57s) | ✓ 2/2 (1 att, 9m05s) | ✓ 2 att, 44m00s | ⚠ incomplete: agent crash | ⚠ incomplete: agent crash |
| claude | 3/5 (60%, best 4 att, 5m17s) | ✓ 5/5 (1 att, 22s) | 2/5 (40%, best 3 att, 2m36s) | ✓ 5/5 (1 att, 23s) | 4/5 (80%, best 1 att, 52s) | ✓ 5/5 (1 att, 17s) | ✓ 5/5 (1 att, 36s) | ✓ 5/5 (1 att, 28s) | 4/5 (80%, best 1 att, 2m00s) | 4/5 (80%, best 1 att, 1m41s) | ✓ 5/5 (2 att, 2m22s) | 4/5 (80%, best 1 att, 1m59s) | 3/5 (60%, best 1 att, 2m21s) |

## Trials

| agent | task | trials | pass@1 (95% CI) | pass^k |
|---|---|---|---|---|
| agy (gemini-4-neon-high) | arm_reach | 4 | 100% [51%, 100%] | - |
| agy (gemini-4-neon-high) | biped_balance | 2 | 100% [34%, 100%] | - |
| agy (gemini-4-neon-high) | block_push | 4 | 100% [51%, 100%] | - |
| agy (gemini-4-neon-high) | cartpole_balance | 5 | 100% [57%, 100%] | 100% |
| agy (gemini-4-neon-high) | pick_place | 4 | 100% [51%, 100%] | - |
| agy (gemini-4-neon-high) | so101_insert | 2 | 100% [34%, 100%] | - |
| agy (gemini-4-neon-high) | so101_pick_place | 2 | 100% [34%, 100%] | - |
| agy (gemini-4-neon-high) | so101_reach | 1 | 100% [21%, 100%] | - |
| claude | acrobot_swingup | 5 | 60% [23%, 88%] | 0% |
| claude | arm_reach | 5 | 100% [57%, 100%] | 100% |
| claude | biped_balance | 5 | 40% [12%, 77%] | 0% |
| claude | block_push | 5 | 100% [57%, 100%] | 100% |
| claude | block_push_wall | 5 | 80% [38%, 96%] | 0% |
| claude | cartpole_balance | 5 | 100% [57%, 100%] | 100% |
| claude | cartpole_swingup | 5 | 100% [57%, 100%] | 100% |
| claude | pick_place | 5 | 100% [57%, 100%] | 100% |
| claude | so101_insert | 5 | 80% [38%, 96%] | 0% |
| claude | so101_pick_place | 5 | 80% [38%, 96%] | 0% |
| claude | so101_reach | 5 | 100% [57%, 100%] | 100% |
| claude | so101_stack | 5 | 80% [38%, 96%] | 0% |
| claude | so101_stack_three | 5 | 60% [23%, 88%] | 0% |

_k = 5 (the most trials in any group); pass^k is the chance all k trials solve the task, '-' when a group has fewer than k trials. CI is the Wilson 95% interval._

## Known issues

- Round `r20261228` (claude and agy gemini-4-neon-high) is published as a PREVIEW. It is not a verified final round: gemini has fewer than 5 completed trials on most tasks.
- Earlier round `r20261220` (claude and gemini, k=5, salted seeds) has no published trials: the claude CLI hit its weekly usage limit on 2026-12-20, and the gemini agent quota was out too.
- Round `r20261227` is not finished and remains unpublished.
- `r20261228` gemini: 24 of 65 jobs were solved and 41 are incomplete. 17 jobs hit the agy quota (429 `RESOURCE_EXHAUSTED`, "Individual quota reached"), and 24 jobs hit the 600 s per-call agent limit. Across the round, 89 agy calls timed out without returning a controller, because agy's print mode writes only when a call finishes. Gemini was deliberately not rerun. Its incomplete jobs are not counted as failures, and every completed gemini job was solved, so its 100% pass rate covers only those 24 jobs and is not comparable with claude's.
- `r20261228` claude: the first pass hit the 5-hour usage limit on 2026-12-28. The 21 unfinished jobs were rerun from 2026-12-29 23:02 to 2026-12-30 01:18 ET with the same salt, seeds, harness (`bf34d87`) and settings. All 65 claude jobs then completed: 54 solved and 11 unsolved.
- `r20261228` stale incomplete rows: the 21 incomplete claude rows from the first pass, now replaced by reruns, and the 41 incomplete gemini rows are kept in `results/` as data. None of these 62 rows is ranked.
- `r20261228` watchdog flake: claude `so101_reach` row `68ef8e4927a04757` was solved, but failed replay verification when the round ran, because the controller's first reply takes about 0.6 s against a 0.5 s watchdog (GitHub issue #140). Current `robocoder verify` accepts it with notes: it reads VERIFIED in `runs.csv` and is included in the ranking. For the seeds near the watchdog limit, verification relies on the recorded outcome under GitHub issues #140 and #142.
- `r20261228` leak flags: 7 of 151 rows were flagged by the leak audit and are excluded from ranking. Claude has 6: 5 on `so101_pick_place` for mentioning `reference_controller` (the agent wrote that the file was not in its directory), and 1 on `block_push_wall` (`691b6798f8c2479a`, from the rerun) for a value matching a held-out seed. Gemini has 1 incomplete row on `so101_reach` (`604a6273f9ac4963`), also for a value matching a held-out seed.
- A future round may use a longer per-call limit for both agents. Any such change will apply to both, and this round's limits were not changed while it ran.
- Fixed: 9 of the 59 graded claude rows of round `r20261227` did not reproduce when `robocoder verify` re-ran them. The cause was host stalls that hit real-time limits, not the physics. A time limit now fails a seed only when a further run confirms it, and `verify` replays a stored `wall_timeout` to its recorded step (GitHub issue #137, closed). Without the held-out seeds, 2 of the 9 rows still read MISMATCH: a stall failed one seed of each wrongly, and rows are not rewritten.
- Fixed: Claude weekly-limit errors were recorded as `agent_error` instead of `agent_limit` (GitHub issue #110). Such trials are incomplete, not failures.
- The 10 public-dev rows of 2026-12-13 were taken off this board on 2026-12-27. They are kept, with their controllers and clips, in `results/archive/public-dev-2026-12-13/`.
- By design: when a seed stored as passed hits a real-time limit during `robocoder verify`, it is run again with 10 times the limit and accepted only if the outcome and both hashes agree, with a note. Verify then does not prove again that the controller met its deadline, also when it is too slow on every host; the graded run enforced it (GitHub issue #140).
- By design: when a seed stored as `safety_watchdog` or `step_timeout` meets the deadline during `robocoder verify`, it is run again up to the recorded step and accepted only if the controller misses a quarter of the deadline there and the outcome and both hashes agree, with a note. That it missed the whole deadline is taken from the record; such a seed is always a failure with score 0 (GitHub issue #142).
- By design: on a CPU for which glibc, numpy or OpenBLAS choose other maths routines, an honest row differs in the last bits. `robocoder verify` then accepts a seed, with a note, only if the outcome is equal and every stored value is within 1e-5 of a re-run driven by the recorded actions. For such a seed it proves the outcome and the stored values within 1e-5, not every bit; for large bundles, which store only some observations, not the trajectory hash. A few honest rows still read MISMATCH on such a CPU: large bundles that keep only hashes, and controllers that magnify rounding (GitHub issue #143).
- 58 of 151 row(s) in results/ are public-dev or legacy (no valid provenance or chain): they are excluded from the Ranking table and keep the preview label on.
- 62 incomplete trial(s) (agent crash or usage limit) are excluded from pass rates; tokens and cost still include them.
- 7 run(s) triggered the leak audit and are excluded from ranking.
- Held-out seeds stay private: running `robocoder verify` on a clean checkout without the round salt replays visible seeds bit-exactly and checks held-out digests only.
