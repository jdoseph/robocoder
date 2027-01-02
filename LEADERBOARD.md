# Leaderboard

> **PREVIEW: this leaderboard is not final. Unmet conditions: Only salted held-out seeds are used (no results yet); Every agent x task pair has k>=5 trials (no results yet); Every row records model, CLI version, budget and a hash-chained replay (no results yet); robocoder verify reproduces every published row on a clean checkout (no published (ranking-eligible) rows to verify).**

- met: Every grader audit passes (robocoder audit) (45/45 audit controllers ok)
- UNMET: Only salted held-out seeds are used (no results yet)
- UNMET: Every agent x task pair has k>=5 trials (no results yet)
- UNMET: Every row records model, CLI version, budget and a hash-chained replay (no results yet)
- met: Step limits are CPU-time based (shipped in 29daac4)
- UNMET: robocoder verify reproduces every published row on a clean checkout (no published (ranking-eligible) rows to verify)

## Ranking (eligible results only)

_No ranking-eligible results yet (needs salted held-out seeds, provenance and a hash chain)._

_Rank order: solved / jobs. Every agent has at least 5 jobs on each task that one of our agents has an eligible trial on; trials that are missing (not run, incomplete or excluded) count as not solved._

_0 public-dev and 0 legacy (salted, no provenance or chain) results are listed in the tables below but excluded from the ranking. Pass rate: pooled solved / complete trials with the Wilson 95% interval; mean score: normal-approximation 95% interval._

Per-trial ledger: [runs.csv](runs.csv).

## Overall

| agent | trials solved / complete | incomplete | agent errors | pass rate | mean attempts to solve | median wall time | tokens | cost | cost / solve | tokens / solve | held-out pass rate | partial credit | leak flags |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|

_Incomplete runs (agent crash or usage limit) are excluded from pass rate; they are not controller failures. Tokens and cost include them. Agents are ordered by pass rate with at least 5 trials expected on every task: trials that are missing (incomplete or never run) count as not solved in the order, not in the pass rate shown._

## Per task

| agent |
|---|

## Known issues

- Rules for rounds from 2027-01-02 on: every agent call may take 1200 s (600 s before), and web search and web pages are off for all agents. A row in which an agent used a web tool anyway is flagged and not ranked. Each row stores both rules; rows from before keep the rules they were made with.
- No verified public round has been published yet. Round `r20261220` (claude and gemini, k=5, salted seeds) has no published trials: the claude CLI hit its weekly usage limit on 2026-12-20, and the gemini agent quota was out too. Both are back: claude ran again from 2026-12-26, and a gemini test call worked on 2026-12-28. Round `r20261227` is not finished and not published.
- Fixed: 9 of the 59 graded claude rows of round `r20261227` did not reproduce when `robocoder verify` re-ran them. The cause was host stalls that hit real-time limits, not the physics. A time limit now fails a seed only when a further run confirms it, and `verify` replays a stored `wall_timeout` to its recorded step (GitHub issue #137, closed). Without the held-out seeds, 2 of the 9 rows still read MISMATCH: a stall failed one seed of each wrongly, and rows are not rewritten.
- Fixed: Claude weekly-limit errors were recorded as `agent_error` instead of `agent_limit` (GitHub issue #110). Such trials are incomplete, not failures.
- The 10 public-dev rows of 2026-12-13 were taken off this board on 2026-12-27. They are kept, with their controllers and clips, in `results/archive/public-dev-2026-12-13/`.
- By design: when a seed stored as passed hits a real-time limit during `robocoder verify`, it is run again with 10 times the limit and accepted only if the outcome and both hashes agree, with a note. Verify then does not prove again that the controller met its deadline, also when it is too slow on every host; the graded run enforced it (GitHub issue #140).
- By design: when a seed stored as `safety_watchdog` or `step_timeout` meets the deadline during `robocoder verify`, it is run again up to the recorded step and accepted only if the controller misses a quarter of the deadline there and the outcome and both hashes agree, with a note. That it missed the whole deadline is taken from the record; such a seed is always a failure with score 0 (GitHub issue #142).
- By design: on a CPU for which glibc, numpy or OpenBLAS choose other maths routines, an honest row differs in the last bits. `robocoder verify` then accepts a seed, with a note, only if the outcome is equal and every stored value is within 1e-5 of a re-run driven by the recorded actions. For such a seed it proves the outcome and the stored values within 1e-5, not every bit; for large bundles, which store only some observations, not the trajectory hash. A few honest rows still read MISMATCH on such a CPU: large bundles that keep only hashes, and controllers that magnify rounding (GitHub issue #143).
