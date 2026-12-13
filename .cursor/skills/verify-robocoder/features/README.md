# robocoder features

| feature | surface | cost | file |
|---|---|---|---|
| eval-a-controller | `robocoder eval` | free, seconds | eval-a-controller.md |
| reference-suite | `robocoder reference` | free, about 1 min | reference-suite.md |
| agent-run-loop | `robocoder run --agent ...` | scripted free; claude and agy cost money | agent-run-loop.md |
| leaderboard | `robocoder leaderboard` | free; writes tracked files | leaderboard.md |
| episode-viewer | `web/` static site | free | episode-viewer.md |

Tasks (5): cartpole_balance, arm_reach, block_push, pick_place, biped_balance. Each lives in `robocoder/tasks/<name>/` with `reference_controller.py`.
