# Leaderboard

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
