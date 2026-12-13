# eval-a-controller

## Sub-features
- Multi-seed evaluation (`--seeds 0,1,2`, default 0,1,2); passes only if every seed passes.
- Rendering (frames, contact sheet, gif) per seed, or off with `--no-render`.
- `report.json` with controller sha256, isolation mode, wall time and per-seed failure reasons.
- Markdown summary on stdout. Exit code 0 on pass and 1 on fail.

## How to get to it (user POV)
A person writes `controller.py` defining `control(obs, t) -> list[float]` and runs `robocoder eval <task> <controller.py>`.

## Driving it with this harness
`scripts/drive_eval.sh $EVID/eval cartpole_balance` evals the reference controller on seeds 0,1 and lists the files written. To check a failing path, eval a stub (`return [0.0]*n`) and expect exit 1 with a reason such as `pole_fell`. Evidence: `report.json` parses with `passed`, and `seed_N/episode.gif` and `contact_sheet.png` are non-empty. Look at the contact sheet PNG, not just the file size.

## Gotchas
- Needs `MUJOCO_GL=egl`; without it rendering fails or hangs. `--no-render` skips that need.
- The default `--out` is `runs/eval_<task>` relative to cwd. Always pass `--out`.
- Unknown task names raise a KeyError listing the valid names.
