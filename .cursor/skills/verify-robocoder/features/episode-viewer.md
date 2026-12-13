# episode-viewer

## Sub-features
- Leaderboard table `#leaderboard` (pass rate, tasks solved, mean attempts, median wall, tokens and cost if present) and the per-task matrix `#matrix`.
- Run page `#/run/<run_id>`: attempt buttons `button[data-attempt]`, `video` clip, `#failure` reasons, `#diff` (`.add` and `.del` lines) against the previous attempt, `#code`.
- Data source via `?data=<path>`. The default is `../results/index.json`. A "fixture data" badge appears in `#source` for fixtures.

## How to get to it (user POV)
Open `http://localhost:4173/web/index.html` (or `?data=/web/fixtures/index.json`), click a cell in the matrix, then click attempts.

## Driving it with this harness
`scripts/start_viewer.sh`, then `node scripts/drive_viewer.mjs $EVID/viewer` (fixture data) or `... /results/index.json` (real data). The script clicks the first matrix link and every attempt button, and records the pressed state, failure text, diff line count and video src in `viewer_state.json` next to the screenshots. Always look at at least one screenshot. Then `scripts/stop_viewer.sh`.

## Gotchas
- The fixture clip URLs resolve to `/web/fixtures/fixtures/clips/*.mp4` (404 on 2026-12-13). `viewer_state.json` records them in `failedRequests`, and they do not fail the script. Only uncaught JS errors do.
- The attempt-1 diff is empty by design (`diffLines: 0` is not a bug). Attempt 2 has `.add` and `.del` lines.
- The server needs the repo root as its base (it serves `/web/...` and `/results/...`). Starting it from elsewhere is fine because the root is resolved from the script path.
- `web/playwright.config.mjs` uses a fixed port 4173 with `reuseExistingServer: false`, so stop our viewer before running the repo's own spec.
- Do not edit `web/`; other agents work there.
