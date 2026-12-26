# Leaderboard

> **PREVIEW: this leaderboard is not final. Unmet conditions: Only salted held-out seeds are used (no results yet); Every agent x task pair has k>=5 trials (no results yet); Every row records model, CLI version, budget and a hash-chained replay (no results yet); robocoder verify reproduces every published row on a clean checkout (no published (ranking-eligible) rows to verify).**

- met: Every grader audit passes (robocoder audit) (41/41 audit controllers ok)
- UNMET: Only salted held-out seeds are used (no results yet)
- UNMET: Every agent x task pair has k>=5 trials (no results yet)
- UNMET: Every row records model, CLI version, budget and a hash-chained replay (no results yet)
- met: Step limits are CPU-time based (shipped in 29daac4)
- UNMET: robocoder verify reproduces every published row on a clean checkout (no published (ranking-eligible) rows to verify)

## Ranking (eligible results only)

_No ranking-eligible results yet (needs salted held-out seeds, provenance and a hash chain)._

_0 public-dev and 0 legacy (salted, no provenance or chain) results are listed in the tables below but excluded from the ranking. Pass rate: pooled solved / complete trials with the Wilson 95% interval; mean score: normal-approximation 95% interval._

Per-trial ledger: [runs.csv](runs.csv).

## Overall

| agent | trials solved / complete | incomplete | agent errors | pass rate | mean attempts to solve | median wall time | tokens | cost | cost / solve | tokens / solve | held-out pass rate | partial credit | leak flags |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|

_Incomplete runs (agent crash or usage limit) are excluded from pass rate; they are not controller failures. Tokens and cost include them._

## Per task

| agent |
|---|

## Known issues

- No verified public round has been published yet. Round `r20261220` (claude and gemini, k=5, salted seeds) has no published trials: the claude CLI hit its weekly usage limit on 2026-12-20, and the gemini agent quota is out until about 2026-12-27.
- Claude weekly-limit errors were recorded as `agent_error` instead of `agent_limit` (GitHub issue #110); such trials are incomplete, not failures.
- The 10 public-dev rows of 2026-12-13 were taken off this board on 2026-12-27. They are kept, with their controllers and clips, in `results/archive/public-dev-2026-12-13/`.
