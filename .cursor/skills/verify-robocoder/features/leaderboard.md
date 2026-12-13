# leaderboard

## Sub-features
- `robocoder leaderboard` aggregates `results/*.json` into `LEADERBOARD.md`, `docs/index.html` and `results/index.json`.

## How to get to it (user POV)
After runs finish, a person regenerates the board to publish (`docs/` is the published site).

## Driving it with this harness
It overwrites tracked files (`LEADERBOARD.md`, `docs/index.html`), and other agents work in this repo at the same time. Prefer a throwaway copy: `cp -r $REPO $EVID/repo_copy` (excluding .git is fine), then `cd $EVID/repo_copy && robocoder leaderboard`. Check that the printed run count matches `ls results/20*.json | wc -l`, and that `results/index.json` parses. To see the output in the browser, run the viewer with `/results/index.json` (see episode-viewer.md).

## Gotchas
- The paths are cwd-relative. Running it in `$REPO` modifies the working tree, so only do that if the user wants it.
- The `robocoder` on PATH is an editable install pointing at `$REPO`, but the cwd decides where files are written.
