# Hand-written known issues (included in LEADERBOARD.md and docs/index.html by `robocoder leaderboard`)
- No verified public round has been published yet. Round `r20261220` (claude and gemini, k=5, salted seeds) has no published trials: the claude CLI hit its weekly usage limit on 2026-12-20, and the gemini agent quota was out too. Both are back: claude ran again from 2026-12-26, and a gemini test call worked on 2026-12-28. Round `r20261227` is not finished and not published.
- Open: 9 of the 59 graded claude rows of round `r20261227` do not reproduce when `robocoder verify` re-runs them; the cause is not known (GitHub issue #137).
- Fixed: Claude weekly-limit errors were recorded as `agent_error` instead of `agent_limit` (GitHub issue #110). Such trials are incomplete, not failures.
- The 10 public-dev rows of 2026-12-13 were taken off this board on 2026-12-27. They are kept, with their controllers and clips, in `results/archive/public-dev-2026-12-13/`.
