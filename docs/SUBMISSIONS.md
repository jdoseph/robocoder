# Outside Submissions

Outside contributors can submit verifiable `robocoder` runs by opening a pull request that adds a replay bundle under `submissions/<name>/`. There is no backend server: GitHub Actions checks every submission PR on a clean checkout with `robocoder verify` and emits a machine-readable JSON verdict.

## Bundle Layout

Place each submission in its own folder under `submissions/<name>/`:

```text
submissions/
  <name>/
    result.json
    replays/
      <run_id>/
        attempt_1.json.gz
        attempt_2.json.gz
        ...
```

Rules for `<name>` and bundle contents:

- `<name>` must start with an ASCII letter or digit and contain only letters, digits, `.`, `_`, or `-` (max 128 characters), and must not use reserved root names (`README.md`, `.gitkeep`, `index.json`, `verdicts.json`). Example: `2026-12-20_alice_cartpole_balance_a1b2c3d4`.
- `result.json` is the `RunResult` JSON file written by `robocoder run` (copied from `results/<date>_<agent>_<task>_<run_id>.json`).
- `replays/<run_id>/attempt_<n>.json.gz` are the compressed attempt replay bundles written by `robocoder run` under `results/replays/<run_id>/`. Every `replay_file` path listed in `result.json`'s `chain.attempts` must exist under `submissions/<name>/`.
- Symlinks and path traversal (`..`, absolute paths, backslashes) are rejected.
- Do not edit `result.json` or any `.json.gz` bundle after `robocoder run`; the hash chain binds all verdicts, scores, costs, tokens, wall time, leak audits, provenance, and replay bytes.
- Never commit `.robocoder/` (including `.robocoder/heldout_salt` or `.robocoder/heldout_reports/`); bundles containing `.robocoder/` are rejected with `leak_flag`. Replay bundles contain visible-seed trajectories and held-out outcome digests only, never held-out seed values or salts.
- Do not modify files outside `submissions/<name>/` (other than non-symlink `submissions/README.md` or `submissions/.gitkeep`) in a submission PR. The CI workflow rejects submission PRs that also touch harness, task, or workflow files.

## Creating and Checking a Submission Locally

1. Run your agent on a clean checkout of `robocoder` (uncommitted edits under `robocoder/` set `harness_dirty: true` and will be rejected):

   ```bash
   robocoder run --agent claude --task cartpole_balance
   ```

2. Package the run into `submissions/<name>/`:

   ```bash
   NAME="2026-12-20_myhandle_cartpole_balance_<run_id>"
   mkdir -p "submissions/$NAME/replays"
   cp "results/<result_file>.json" "submissions/$NAME/result.json"
   cp -r "results/replays/<run_id>" "submissions/$NAME/replays/<run_id>"
   ```

3. Validate locally before opening your PR (`--submission` is a boolean mode flag alongside the positional bundle path):

   ```bash
   robocoder verify "submissions/$NAME" --submission --verdict-out "verdict.json"
   ```

   - Exit `0`: `VERIFIED` (human-readable summary printed, JSON verdict written to `verdict.json`).
   - Exit `2`: `REJECTED` (every rejection reason printed with its code and message, JSON verdict still written to `verdict.json`).
   - Pass `--json` to print the machine-readable JSON verdict directly to stdout.

4. Open a pull request adding only `submissions/<name>/`.

## What CI Checks (`.github/workflows/submissions.yml`)

When a PR touches `submissions/**`, `.github/workflows/submissions.yml` runs on `ubuntu-latest` with read-only permissions (`contents: read`). **Before** installing or importing any code from the PR checkout, a stdlib-only pre-install scope check diffs the PR with `git diff --no-renames` against the merged base (`HEAD^1`) and rejects any PR that modifies files outside `submissions/`, adds stray files directly under `submissions/`, or uses symlinks. Only after the PR passes the scope check does the workflow install the locked dependency set from `requirements.lock`, verify the environment with `robocoder env-check`, enable the `bwrap` sandbox jail, and run `robocoder verify --submission` on every added or updated `submissions/<name>/` directory.

A submission is **VERIFIED** only if every check passes:

| Check | Rejection code | What causes rejection |
|---|---|---|
| Submission folder name | `invalid_submission_name` | Empty, hidden (`.` prefix), spaces, path separators, or disallowed characters |
| Required files & containment | `missing_files` | Missing folder, missing `result.json`, missing `replays/...` bundle, symlinks anywhere in the bundle, or `replay_file` escaping `submissions/<name>/` |
| Result schema & size caps | `invalid_result` | Malformed/deeply nested JSON, invalid `RunResult` structure, missing `run_id`, `result.json` > 16 MiB, or compressed replay bundle > 8 MiB |
| Task & version match | `unknown_task`, `task_version_mismatch` | Unknown or non-official (custom) task name, regraded run (`regrades` non-empty), missing/wrong `task_version`, or missing/mismatched `task_hash` against the current repo |
| Leak audit | `leak_flag` | Missing `leak_audit`, any `status != "clean"` (including `flagged`) on the run summary, any attempt, or any agent error, or private `.robocoder/` files bundled inside `submissions/<name>/` |
| Hash chain | `bad_hash_chain` | Missing/malformed chain, older `digest_version`, modified `result.json` fields (`result_sha256` mismatch), broken attempt link/head hashes, or modified replay bytes |
| Provenance | `incomplete_provenance` | Missing provenance, unresolved model, missing CLI version or `max_attempts`, dirty harness checkout (`harness_dirty != false`), or non-40-hex `harness_git_sha` |
| Deterministic replay & held-out consistency | `replay_mismatch` | Re-running each stored controller inside the sandbox on the official visible seeds (`0, 1, 2`) disagrees with stored pass/fail, `action_log_sha256`, `trajectory_sha256`, score consistency (including unsolved visible-only score recomputation), or held-out bundle digests (`heldout_passed`, `heldout_pass_rate`, and row-to-last-attempt consistency) |

Any pre-committed `verdict.json` inside `submissions/<name>/` is ignored; CI always computes verdicts fresh from `result.json` + `replays/` and uploads them in the `submission-verdicts` workflow artifact (`verdicts/<name>.json` per submission plus `index.json`).

## Machine-Readable Verdict JSON

`robocoder/submissions.py` emits strict JSON (no `NaN`/`Infinity`) with `schema_version: 1`:

```json
{
  "schema_version": 1,
  "submission": "2026-12-20_alice_cartpole_balance_a1b2c3d4",
  "status": "VERIFIED",
  "reasons": [],
  "notes": [
    "held-out seeds not re-run (public-dev or no held-out verdict)",
    "verified on visible seeds (heldout_mode='public-dev'); not ranking-eligible until graded with salted held-out seeds"
  ],
  "run_id": "a1b2c3d4e5f60718",
  "agent": "claude",
  "model": "claude-sonnet-4-6",
  "task": "cartpole_balance",
  "task_version": 4,
  "task_hash": "...",
  "solved": true,
  "score": 1.0,
  "heldout_mode": "public-dev",
  "heldout_verified": false,
  "ranking_eligible": false,
  "seeds_replayed": 3,
  "verified_at": "2026-12-20T00:30:00Z"
}
```

When rejected, `status` is `"REJECTED"`, `heldout_verified` and `ranking_eligible` are always `false`, and `reasons` contains one or more `{"code": "...", "message": "..."}` entries explaining every failure in plain English.

## Ranking Rule

**Only `VERIFIED` submissions may ever be ranked.** `robocoder.submissions.is_verified_submission(verdict)` checks `status == "VERIFIED"` with no rejection reasons, and `robocoder.submissions.can_rank(verdict)` additionally requires `ranking_eligible == true` (salted held-out seeds verified against a matching local salt so `heldout_verified == true`, complete provenance, clean leak audit, and a complete run).

Because outside submitters and public PR CI runners do not hold the maintainer's private held-out salt, self-submitted PR runs (even ones claiming `heldout_mode: "salted"`) always receive `heldout_verified: false` and `ranking_eligible: false` in PR CI. Official leaderboard ranking requires maintainer-side verification with the official held-out salt.

A maintainer adds verified submissions to the ranking in `LEADERBOARD.md` with:

```bash
robocoder leaderboard --submissions-dir submissions --verdicts verdicts/index.json
```

- `--verdicts` is the `index.json` written by the maintainer's own verification run. A missing, malformed, or non-`schema_version: 1` index, or one with `scope_errors`, ranks nothing.
- `--submissions-dir` re-checks each bundle's hash chain and fields against its verdict. Without it, the verdicts index is trusted as is.
- Agent and model names are not checked. Ranked submissions are in separate rows, labelled `submitted: <agent> (<model>)` (without the model if none is named), and never count toward a row of our own runs, even if they use the same names. Submissions with the same agent and model name share a row.
- Rejected and unverified submissions are never ranked; the ranking note only counts them.
- `run_id` is chosen by the submitter, so a rejected submission never affects another row. A submission reusing the `run_id` of a row in `results/` is ignored, identical verified copies count once, and verified submissions that share a `run_id` but disagree on the outcome are all left out.

## Verdicts in the Web Viewer

The leaderboard page (`#/leaderboard`) ends with an "Outside submissions" section (`web/pages/submissions.js`). "Show verdicts" lists each submission's name, agent, model, task and status, with the reasons for each rejected one. Each entry is marked "Submitted", and the section says that agent and model names are not checked. It does not change the ranking.

To publish verdicts:

1. Start `robocoder serve`, open the leaderboard page and press "Show verdicts".
2. Under "Publish new verdicts", choose the `index.json` from the `submission-verdicts` workflow artifact (or from your own verification run), or paste its text.
3. Press "Publish verdicts". The page says which submissions were added and which were updated, and shows the new list.

This sends the text to `POST /api/submissions/verdicts`, which checks it and merges it into `results/verdicts/index.json`. The artifact of a pull request has only the submissions of that pull request, so publish one artifact after the other to show several pull requests together.

- Verdicts are merged by `submission` (the folder name). A sent verdict replaces the published one of the same submission, unless both have a `verified_at` time and the sent one is older. Other published verdicts stay. If nothing is published yet, the sent index is saved as it is.
- If the published index has a submission more than once, a merge keeps one verdict of it by the same rule, and the page and the reply (`duplicates`) name the submission. The workflow writes one verdict per folder, so this needs an index made by hand: put there directly, or published when it was saved as sent.
- "Replace all published verdicts" (header `X-Publish-Mode: replace`; the default is `merge`) saves the sent index instead of merging it. Use it to remove verdicts.
- If the published index cannot be read (malformed, a symlink, or with `scope_errors`), or the merged one would be over 16 MiB, a merge is refused with 409 and nothing is written. Correct the file or replace it.
- `results/verdicts/` is in `.gitignore`.
- The server applies the checks of `robocoder leaderboard --verdicts`: an index that is malformed, over 16 MiB, not `schema_version: 1`, or that has `scope_errors` is refused with the reason, and the published one stays.
- It is loopback only. The form is not shown on a static server, with `--allow-non-loopback`, or when `?data=` makes the page read another folder; the endpoint answers 403 with `--allow-non-loopback`.
- To show the verdicts on a static site, copy `results/verdicts/index.json` there with the other results.

The viewer looks for `verdicts/index.json` next to the results file it loaded, so with `?data=<dir>/index.json` it reads `<dir>/verdicts/index.json`. Without that file, the section says that no verdicts are published.

- "Verified, ranking-eligible" uses the same rule as `can_rank`. It is only a label: the ranking still comes from `robocoder leaderboard`.
- Malformed entries are left out and counted. `robocoder leaderboard` refuses an index that has one, so no other submission in it is shown as ranking-eligible.
- If the index has `scope_errors`, they are listed and no submission is shown as ranking-eligible.
- The section is also shown while there are no results.
