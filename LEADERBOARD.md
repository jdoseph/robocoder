# Leaderboard

> **PREVIEW: this leaderboard is not final. Unmet conditions: Only salted held-out seeds are used (10 of 10 results used public-dev seeds); Every agent x task pair has k>=5 trials (10 of 10 agent x task pairs have fewer than 5 ranking-eligible trials); Every row records model, CLI version, budget and a hash-chained replay (10 of 10 rows lack provenance or a hash chain); robocoder verify reproduces every published row on a clean checkout (no published (ranking-eligible) rows to verify).**

- met: Every grader audit passes (robocoder audit) (34/34 audit controllers ok)
- UNMET: Only salted held-out seeds are used (10 of 10 results used public-dev seeds)
- UNMET: Every agent x task pair has k>=5 trials (10 of 10 agent x task pairs have fewer than 5 ranking-eligible trials)
- UNMET: Every row records model, CLI version, budget and a hash-chained replay (10 of 10 rows lack provenance or a hash chain)
- met: Step limits are CPU-time based (shipped in 29daac4)
- UNMET: robocoder verify reproduces every published row on a clean checkout (no published (ranking-eligible) rows to verify)

## Ranking (eligible results only)

_No ranking-eligible results yet (needs salted held-out seeds, provenance and a hash chain)._

_10 public-dev and 0 legacy (salted, no provenance or chain) results are listed in the tables below but excluded from the ranking. Pass rate: pooled solved / complete trials with the Wilson 95% interval; mean score: normal-approximation 95% interval._

Per-trial ledger: [runs.csv](runs.csv).

## Overall

| agent | trials solved / complete | incomplete | agent errors | pass rate | mean attempts to solve | median wall time | tokens | cost | cost / solve | tokens / solve | held-out pass rate | partial credit | leak flags |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| agy | 3 / 3 | 0 | 0 | 100% | 1.0 | 4m32s | - | - | unknown | unknown | 100% | - | - |
| claude | 2 / 2 | 0 | 0 | 100% | 1.5 | 33s | 265,902 | $0.18 | $0.09 | 132,951 | 100% | - | - |
| scripted | 0 / 5 | 0 | 0 | 0% | - | 2s | - | - | unknown | unknown | - | - | - |

_Incomplete runs (agent crash or usage limit) are excluded from pass rate; they are not controller failures. Tokens and cost include them._

## Per task

| agent | arm_reach | biped_balance | block_push | cartpole_balance | pick_place |
|---|---|---|---|---|---|
| agy | ✓ 1 att, 4m32s | - | ✓ 1 att, 6m18s | ✓ 1 att, 1m45s | - |
| claude | ✓ 2 att, 38s | - | - | ✓ 1 att, 28s | - |
| scripted | ✗ 1 att | ✗ 1 att | ✗ 1 att | ✗ 1 att | ✗ 1 att |

## Trials

| agent | task | trials | pass@1 (95% CI) | pass^k |
|---|---|---|---|---|
| agy | arm_reach | 1 | 100% [21%, 100%] | 100% |
| agy | block_push | 1 | 100% [21%, 100%] | 100% |
| agy | cartpole_balance | 1 | 100% [21%, 100%] | 100% |
| claude | arm_reach | 1 | 100% [21%, 100%] | 100% |
| claude | cartpole_balance | 1 | 100% [21%, 100%] | 100% |
| scripted | arm_reach | 1 | 0% [0%, 79%] | 0% |
| scripted | biped_balance | 1 | 0% [0%, 79%] | 0% |
| scripted | block_push | 1 | 0% [0%, 79%] | 0% |
| scripted | cartpole_balance | 1 | 0% [0%, 79%] | 0% |
| scripted | pick_place | 1 | 0% [0%, 79%] | 0% |

_k = 1 (the most trials in any group); pass^k is the chance all k trials solve the task, '-' when a group has fewer than k trials. CI is the Wilson 95% interval._

_10 run(s) were graded under older or unknown task rules; run `robocoder regrade` to rescore them._

## Known issues

- No verified public round has been published yet. Round `r20261220` (claude and gemini, k=5, salted seeds) has no published trials: the claude CLI hit its weekly usage limit on 2026-12-20, and the gemini agent quota is out until about 2026-12-27.
- Claude weekly-limit errors were recorded as `agent_error` instead of `agent_limit` ([#110](https://github.com/jdoseph/robocoder/issues/110)); such trials are incomplete, not failures.
- 10 of 10 row(s) in results/ are public-dev or legacy (no valid provenance or chain): they are excluded from the Ranking table and keep the preview label on.
