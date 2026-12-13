---
name: verify-robocoder
description: Verify changes to robocoder, a Python CLI harness (MuJoCo tasks, controller eval, agent solve loop, leaderboard) plus a static web viewer (web/, served by node web/server.mjs). Use when asked to confirm that eval, reference, run --agent scripted, leaderboard or the episode viewer really works, or to capture evidence for one of them.
---

# verify-robocoder

Two surfaces: the `robocoder` CLI (`robocoder/cli.py`) and the static viewer (`web/index.html` + `app.js`, no build step). Scripts are in `scripts/`. Feature notes are in `features/README.md`.

All scripts source `scripts/env.sh`. It sets `REPO=/workspace/robocoder`, `VENV=/tmp/verify-robocoder-venv` (outside the repo), `PWDIR=/tmp/verify-robocoder-pw`, `MUJOCO_GL=egl`, `PORT=4173` and `EVID_ROOT=/tmp/verify-robocoder`. Override any of them via the environment.

## Launch

1. `scripts/setup.sh` is idempotent. It creates the venv, runs `pip install -e $REPO pytest`, and installs `playwright-core` in `$PWDIR`. The viewer's own `web/node_modules` is not needed because the drive script uses the system `/usr/bin/google-chrome`.
2. CLI: `. scripts/env.sh` puts `robocoder` on PATH with `MUJOCO_GL=egl`. Run it from `$REPO`. `run`, `leaderboard` and the default `eval --out` write to cwd-relative `runs/`, `results/`, `LEADERBOARD.md` and `docs/`.
3. Viewer: `scripts/start_viewer.sh` runs `node web/server.mjs` from the repo root, detached, and writes its pid to `$EVID_ROOT/viewer.pid`. It exits 0 once `http://localhost:4173/web/index.html` returns 200 and the log says `serving /web/, /results/, /docs/ from <repo> on 4173`. It refuses (exit 2) if something else already serves that port; pick another with `PORT=4180`. The server only serves `/web/`, `/results/`, and `/docs/` (everything else returns 404), so pages live under `/web/...`.

## Doctor

`scripts/doctor.sh` is read-only. It checks that the venv imports mujoco, `robocoder list` prints 7 tasks, a tiny EGL render returns a 64x64x3 image, playwright-core and chrome exist, and (if the viewer was started) that port 4173 is owned by the pid in our pidfile. If the port is served by something that is not ours, it fails. Exit 0 means ready. A "WARN viewer not started" line is normal before step 3 of Launch.

## Drive

CLI (from `$REPO`, after `. scripts/env.sh`):
- `robocoder list`
- `robocoder eval cartpole_balance robocoder/tasks/cartpole_balance/reference_controller.py --seeds 0,1 --out $EVID/eval` (exit 0 means passed)
- `robocoder reference [--task T]` (no render, about 1 min for all tasks)
- `robocoder run --agent scripted --task arm_reach --max-attempts 1` (free; see features/agent-run-loop.md)
- `robocoder leaderboard` (rewrites tracked files; see its feature doc)

Viewer: `node scripts/drive_viewer.mjs <evidence_dir> [data_path]` uses Playwright with the real selectors: `#leaderboard tbody tr`, `#matrix a`, `.attempts button[data-attempt=N]`, `#failure`, `#diff .add/.del`, `video[src]`, `#code`, `#source` (shows "fixture data"). Hash routes are `#/` and `#/run/<run_id>`. `?data=` takes a path served by the server, for example `/web/fixtures/index.json` (default) or `/results/index.json`. The repo's own spec is `web/tests/viewer.spec.mjs`, run with `cd web && npm ci && npx playwright test`; it needs Playwright's bundled browser.

Shortcut for one feature: `scripts/drive_eval.sh <evidence_dir> [task]`.

## Evidence

Create `EVID=$EVID_ROOT/$(date +%Y%m%d_%H%M%S)/` and put everything there:
- `eval/`: `report.json`, `seed_N/{episode.gif,contact_sheet.png,frame_*.png}`, plus the printed markdown and exit code.
- `viewer/`: numbered screenshots (`01_leaderboard.png`, `02_run.png`, `03_attemptN.png`) and `viewer_state.json` (DOM state observed after each click).
- Proof standard: use the real user path (the CLI command, or a real browser click on the real page). Capture the action and the resulting state: the exit code and report, or the screenshot plus the DOM value read back. Verify that files exist and are non-empty (`ls -l`, `report.json` parses). Do not claim success from a command's exit code alone, and say which of the checks were skipped.

## Cleanup

`scripts/stop_viewer.sh` kills only the pid in our pidfile, and only if its command line contains `web/server.mjs`. Never `pkill node`. Never delete `$EVID_ROOT/<stamp>/`. The venv and playwright dir can stay as a cache. If a `run` or `leaderboard` dirtied the repo, report it and do not revert other agents' work.

## Helpers

| script | invocation |
|---|---|
| setup.sh | `scripts/setup.sh` |
| start_viewer.sh / stop_viewer.sh | `scripts/start_viewer.sh`, `scripts/stop_viewer.sh` (`PORT=4180` to override) |
| doctor.sh | `scripts/doctor.sh; echo $?` |
| drive_eval.sh | `scripts/drive_eval.sh $EVID/eval cartpole_balance` |
| drive_viewer.mjs | `node scripts/drive_viewer.mjs $EVID/viewer [/results/index.json]` |
