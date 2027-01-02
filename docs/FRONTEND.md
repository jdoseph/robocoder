# Frontend

Status: built (`web/index.html`, `web/app.js`). The rest of this file is the original plan; where they differ, `app.js` wins.

Implemented notes:
- Leaderboard metrics mirror `robocoder/leaderboard.py`: best run per agent and task, pass rate over tasks, mean attempts over solved, median wall time of best runs, tokens and cost summed over all runs, held-out column is the mean `heldout_pass_rate` of best runs. Durations are rounded to whole seconds first (`1m00s`, never `1m60s`).
- The viewer shows `heldout_passed` / `heldout_pass_rate` per attempt and per run, and secondary partial credit (`score`) on the leaderboard (`Partial credit` after `Held-out`, `-` when unscored), run header, attempt buttons, and `#partial-credit` when present.
- Safety: `?data=` and clip paths must be same-origin relative URLs (no scheme, `//`, or backslashes); all text goes in via text nodes; malformed JSON, shapes, or hashes degrade to an error message.
- Regrade line: a previous grade with no recorded `task_version` reads `was solved under an unrecorded task version` (`tests/t3-regrade.spec.mjs`).
- Tests: `cd web && npm ci && npx playwright test` (uses system Chrome for H.264 clips; set `PW_PORT` to change the port; `tests/serve.spec.mjs` starts `robocoder serve` with `$ROBOCODER_PYTHON` or `python3`, which must import `robocoder`). The viewer also loads through `robocoder serve` (`/web/index.html`, same files, strict CSP: no inline script/style, checked for zero console errors); `tests/real-data.spec.mjs` runs against the real `results/index.json`.

## What it is

A static web app: HTML, CSS and plain JavaScript modules, no build step and no framework. Any static host serves it (`python -m http.server` is enough). It reads `results/index.json` and the files that index points to. Nothing writes to the server.

Two pages: the leaderboard and the episode viewer. The viewer is the reason the app exists. A pass rate says who won. Watching what each attempt did and how the code changed says why.

## Workbench shell (design B)

`docs/design/workbench-B.md` is the spec. `index.html` + `app.js` + `style.css` hold the shared shell; `workbench.js` (lazy-loaded) renders the Run screen (`#/run/<id>?a=<n>&s=<seed>`) and the Leaderboard screen. Fonts: Atkinson Hyperlegible Next and Mono, self-hosted under `web/fonts/` (OFL, `LICENSE-OFL.txt`), so the strict CSP holds and nothing is requested from a third party. Layout targets 1440x900 with no page scroll.

Decisions for the open questions: attempt summary is diff stats only; per-seed pass/fail is saved in `index.json` (`attempts[].seeds`); the FEEDBACK text path is saved (`attempts[].feedback`) and the Read feedback button is hidden when absent; no guide overlays in v1; below 1200 px the run list is a drawer, opened by the header button "Run list" (the "Runs" tab next to it is the page link; the button is hidden on pages without a run list, such as `#/leaderboard`, `#/jobs`, `#/tasks` and `#/new`, because there it has nothing to open and "Runs" already leads to the list, #145), and the Leaderboard panel drops below; New run is a form calling `POST /api/runs` under `robocoder serve` (session-only key in `X-Api-Key`, SSE tiles, Stop), else a link to the saved runs. Follow-ups (`tests/workbench-followups.spec.mjs`, `tests/live-run.spec.mjs`): the Run screen shows `attempt.explanation` (`#explanation`) under the heading and the held-out line as a count (`Passed 10 of 10 held-out seeds`, from `attempts[].heldout_total`; just `Passed held-out seeds` when no count was saved); `All runs` links to `#/leaderboard`; `#/new` and Read feedback ignore answers that arrive after the user moved on; the provenance gate mirrors `integrity.py` (clean harness, 40-hex sha). The live run is covered end to end against `robocoder serve` with a scripted LLM transport (`tests/support/scripted_serve.py`, test-only): POST /api/runs, SSE tiles, Stop, and a reload that re-attaches (the tab keeps only the run ids and cancel tokens in `sessionStorage`, never the API key; the event buffer replays from the first event; finished runs come back too while the server still has them; a reload in a tab that did not start the run does not re-attach). A run waiting in the queue reads "queued, position N" in the header line, run list and live block; `queued` events update it, a reload keeps following it, and Stop cancels it. The live block (`#live`) stays one connected node for the whole run, so its `role="status"` text is announced and Stop keeps focus when the run moves up or starts. Every run started in the tab stays in the run list at `#/run/<id>` with its own status and Stop; `#/run/live` shows the newest one at the time it is opened. Only the running run and the one on screen hold an event stream (browsers allow about 6 connections per host); other waiting runs are polled every 1.5 s, and read "connection lost" once the server no longer knows them. An attempt cut short when its run ends reads "stopped". Spec: `tests/workbench.spec.mjs` (1440x900 no scroll and zero console errors on both screens, a 1100px narrow test); `tests/test_attempt_seeds_feedback.py` covers the saved fields.

Leaderboard screen (`#/leaderboard`): the Agents table (`#agents`) and the By task grid (`#bytask`) each sit in their own `.scroller` box (`overflow-x: auto`), so on a phone the wide table scrolls inside its box and the page does not scroll sideways. Spec `tests/qa-sweep.spec.mjs` (390x844). Once every gate condition holds, the Agents table has a Rank column with the order of the ranking table (`rankingEntries` in `app.js`); before that it has the order of the Overall table. `#order-note` states the rule in use. Spec `tests/integrity-gate.spec.mjs`.

Agent errors (`tests/agent-error.spec.mjs`): when the call to the agent failed, the box shows `cause` from the event or the saved row (`agent_errors[].cause`, see ARCHITECTURE.md): the headline, one line on what to do, and a closed "Details" part with the redacted raw error and the code. The trial line and the run list say `stopped early: <reason>`, for example "stopped early: the agent couldn't authenticate". Rows without a `cause`, or with a malformed one, show their stored message and plain "stopped early". Details stay open when a live run redraws the page.

Model output (`web/pages/model-output.js`, `web/model-output.css`, `tests/model-output.spec.mjs`): the run page has a "Model output" button (`#btn-output`) next to the heading of each finished attempt, and "Show the model output" in the Details of a failed call. Both open one modal `<dialog>`: why the model stopped in plain words, agent, model and token counts, then the raw reply in a scrolling monospace block, then `controller.py` or the reason there is none; reply and code each have a Copy button. All of it is untrusted and goes in as text nodes. Tab goes round the dialog, Escape, Close and a click on the backdrop close it, and the focus returns to the button, also when a live run drew the page again meanwhile. A live run reads `GET /api/runs/<id>/outputs/<n>`, with `n` from `output` in the `attempt_finished` event. A saved run shows the counts, model and code of its row and says that the reply was not saved. When robocoder gave up before a model was called (`before_model`: no sandbox, the CLI is missing, a proxy is set), the dialog says that instead, with the reason, the fix and a link to the setup guide in the README (`web/pages/sandbox.js`, `tests/sandbox.spec.mjs`). The link and the install command are fixed in the script, never taken from a saved row.

Sandbox status: on `#/new`, the line `#nr-sandbox` in the "Who writes the code" cards (without cards, above Start once a CLI agent is chosen) says "Sandbox: ready (macOS sandbox)" or what is missing and how to fix it, from `sandbox` in `GET /api/session` (`sandbox.agent_jail_status`). With an API key no agent program runs.

## Data

The app fetches `results/index.json` (shape in ARCHITECTURE.md). Per run it has agent, model, task, solved, attempts used, wall seconds, and a list of attempts with passed flag, failure reason, failure message, clip path and controller path. The viewer fetches the clip and the controller `.py` text on demand. The diff is computed in the browser from two controller files, so the index stays small.

Leaderboard numbers are computed in the browser from the index: tasks solved over tasks attempted, pass rate, mean attempts to solve over solved tasks, median wall time. The Python side writes the same numbers to `LEADERBOARD.md`, so a test can compare the two.

## Pages

### Leaderboard (`index.html`)

- Preview banner (`#preview-banner`): shown while any scoring-integrity condition is unmet, one `li` per condition (`data-cond` = id, class `met`/`unmet`) with its detail. Conditions are computed in `gate()` in `app.js` from the loaded results (mirrors `robocoder/integrity.py`); the audit status comes from `gate.json` next to the data file (absent: shown as unmet, `fixtures/gate.json` for fixtures). Spec `tests/integrity-gate.spec.mjs`.
- Ranking table (`#ranking`, above the overall table): ranking-eligible results only (salted + provenance + chain), ordered by solved / jobs (`.solved-jobs`; missing trials up to 5 per task count as not solved, as in `leaderboard.ranking_table`), with completed / jobs (`.completed-jobs`), the pass rate of completed trials with its Wilson 95% interval, mean score with a normal-approximation interval (`meanCi`, mirrors `stats.mean_ci`), status `ranked` or `preview: insufficient trials (<5)`; `#ranking-note` counts the public-dev and legacy results that are excluded.

- Overall table: one row per agent and model. Columns: trials solved / complete, pass rate, mean attempts to solve, median wall time, tokens, cost, cost / solve, tokens / solve, held-out, partial credit. `cost / solve` and `tokens / solve` divide spend over every attempt and agent-error record of all runs by solved complete trials; `unknown` when any record lacks the figure or has a negative or non-finite value, `no solves` at zero successes (`perSolve` in `app.js`, mirroring `leaderboard.per_solve`; fixture `fixtures/cost-per-success.json`, spec `tests/cost-per-success.spec.mjs`). `Partial credit` is a secondary column after `Held-out` (never used for ranking): per-task mean of finite `score` over complete trials, averaged equally across tasks with at least one scored complete trial, formatted half-up as a whole percent (`-` when unscored), mirroring `robocoder/leaderboard.py` (`fixtures/partial-credit.json`, `tests/partial-credit.spec.mjs`). Sortable by clicking a header.
- Task matrix below it: rows are agents, columns are tasks. A cell reads `✓ 2 att, 3m10s` or `✗ 4 att`. Clicking a cell opens the viewer for that run. If an agent has several runs of a task, the cell shows the best one and a count.
- Trials table (`#trials`, below the matrix): one row per `(agent, model, task)` with trial count n, `pass@1 (95% CI)` such as `60% [23%, 88%]`, and `pass^k` (`-` when n < k); `#trials-note` states k. Computed by `trialsView` in `app.js`, mirroring `robocoder/stats.py`; covered by `tests/multi-trial.spec.mjs` with `fixtures/multi-trial.json` and by the Python/JS parity test in `tests/test_multitrial.py`.
- Filters: task and agent. Nothing else.
- Outside submissions (`#submissions`, last on the page, `web/pages/submissions.js`): "Show verdicts" reads `verdicts/index.json` next to the data file and lists each submission as verified or rejected, with the reasons. It never changes the ranking. Under `robocoder serve` without `--allow-non-loopback`, a "Publish new verdicts" form (`#verdicts-publish`) sends a chosen or pasted `index.json` to `POST /api/submissions/verdicts`, says which submissions were added, updated, not used or had duplicates removed, and reads the list again. The checkbox "Replace all published verdicts" (`#verdicts-replace`, off by default) replaces the index instead of merging; a chosen file that is not UTF-8 is refused, not repaired. The form is not shown on a static server or when `?data=` points to another folder. Nothing is fetched until the button is pressed. Publishing and the ranking rule: [SUBMISSIONS.md](SUBMISSIONS.md). Spec `tests/submissions-verdicts.spec.mjs`.

### Episode viewer (`#/run/<run id>`, rendered by `workbench.js`)

- Header: agent, model, task, solved or not, attempts used, wall time, commit, and `partial credit N%` when scored.
- Attempt strip: one tab per attempt, labelled with its number, pass or fail mark, timings, and partial credit `%` when scored. The selected attempt drives everything below.
- Clip: the H.264 clip (`<video>`) of the selected attempt, with a seed switcher. The clip shows one seed, the first that failed or else seed 0, and a chip names it.
- Clip of a browser run (`robocoder serve`): the `attempt_finished` event has `clip` (a number), and the video is `GET /api/runs/<id>/clips/<n>`. When the server could not make an MP4 (no ffmpeg), the event has `clip_gif` too: the page shows the animated GIF (`#stage img.clip`) with the reason, no time slider, and under reduced motion only after Play. The server deletes it with the run, 1 h after the run ended or when the server starts again. `robocoder serve` answers one byte range per request for clips and static files; without it a browser cannot seek in a video.
- No clip (`#no-clip`): the page gives the reason. For a browser run whose drawing failed, that is the event's `no_clip` (`headline`, `fix`, `detail`, worded by `explain_no_clip()` in `robocoder/runs.py`): drawing turned off with `MUJOCO_GL`, no graphics driver, or a wrong `MUJOCO_EGL_DEVICE_ID` or `PYOPENGL_PLATFORM`. A controller that fails while it is loaded has no video either, and the page says so. Attempts that are running, were stopped or had a failed agent call have their own text. A saved run stores no reason, so the page only says that no video was saved.
- Safety line (only when the attempt has `safety`): `Safety envelope: N% of steps clamped`, plus `tripped: <code>` in the failure colour when the envelope hard-tripped. Rendered by `safetyEl` in `app.js`; covered by `tests/safety.spec.mjs` with `fixtures/safety.json`.
- Partial credit line (only when the attempt has a finite `score`): `#partial-credit` (`Partial credit: N%`) beneath `#heldout`, omitted on unscored runs.
- Chain badge (`#chain-badge`, `data-status` `verified` | `unverified` | `broken`; absent when the run has no `chain`): `verifyChain` in `app.js` recomputes in the browser (SubtleCrypto sha256) the genesis, every attempt hash and `prev` link, the head, the sha256 of each attempt's `controller_code`, and fetches each `replay_file` (relative to the data file, same origin, no `..`) to check its sha256 and that the gunzipped bundle belongs to this run/attempt. Any mismatch is `broken` and each problem is listed in `#chain-problems` (messages match `robocoder/chain.py`). Bundles that cannot be fetched give `unverified` (not a pass). Not re-checked in the browser: `result_sha256` (needs Python float formatting) and bundle internals; run `robocoder verify` for those. Fixtures `fixtures/chainfx` (real scripted run, verifies) and `fixtures/chainbad` (one bundle byte flipped, one controller edited) come from `scripts/make_chain_fixture.py`; `tests/chain.spec.mjs` and `tests/test_web_chain_fixture.py` (Python agrees) cover them. For a regraded row the genesis is recomputed from `regrades[0].previous.task_hash` (the original task hash), as in `chain.origin_task_hash`; covered by two tests in `tests/chain.spec.mjs`.
- Diagnostics (`#diagnostics`, from the sha-verified bundle's `report.seeds[].diagnostics`, i.e. `SeedResult.diagnostics`): per visible seed, failing seeds first, the first failure (`step`, `t`, reason, state then), a signal/actuator table (min, max, final) and per-actuator clipping (`at_limit/steps`). If the attempt's bundle failed its sha256 check, `#diagnostics-note` says it is not shown. Held-out seeds are not in bundles, so they have no panel.
- Failure reason: the reason code, the one-sentence message from the report, and the metrics as a small table. For a passed attempt, the success message.
- Controller code: the attempt's `controller.py`, monospace, with line numbers. No syntax highlighting in v1.
- Diff vs previous attempt: unified diff with added and removed lines marked. Attempt 1 has no diff and shows only the code. A toggle switches between code and diff.

### Run details (`#/details/run/<run id>`, rendered by `runView` in `app.js`)

- Export to LeRobot (`#export-lerobot`, `web/pages/export.js`; only on `so101_reach` runs with an attempt): posts the run id to `/api/export/lerobot` and downloads the dataset zip. Progress, the downloaded file name or the server's reason show in `#export-lerobot-status` (`role="status"`); a static server gets "needs robocoder serve". Spec `tests/export-lerobot.spec.mjs` (real download, 1440 and 390 px, keyboard only).

## Components

There is no `web/components/` directory and no separate `data.js`, `stats.js`, `diff.js` or `format.js`. The table, task matrix, run header, attempt tabs, clip, failure panel, code view and diff view are functions inside `web/app.js` (for example `diffView`, `clipEl`, `failureP`, `safetyEl`, `trialsView`, `verifyChain`) and `web/workbench.js`.

## Replay badge
The run page shows `#replay-badge` for an attempt that has `replay` (from `robocoder/replay.py`): green "replay verified (bit-exact|tolerance)", red "diverged at step K", grey "no replay data" / "task changed"; nothing when the attempt was never checked. Fixture `web/fixtures/replay.json`, test `web/tests/replay.spec.mjs`.

## Anti-cheat badge
The run page shows `#anticheat` (badge `#anticheat-badge` plus findings list `#anticheat-findings` when non-clean) for an attempt that has `anti_cheat` (from `robocoder/anticheat.py`): subtle green `anti-cheat: clean`, amber `anti-cheat: suspicious` with findings, red `anti-cheat: cheat` with findings including line numbers and source (`static`/`runtime`); nothing when absent on legacy runs. Fixture `web/fixtures/anticheat.json`, test `web/tests/anticheat.spec.mjs`.

## Visual style

Dark background, near-black with a slight blue cast, and light grey text. One accent color, used for the selected tab, links, the sort indicator and pass marks. Failures use the same grey with a different glyph, not a second color, so the page keeps one accent. Diff additions and removals are told apart by `+` and `-` markers and a faint background tint, not red and green.

All numbers (rates, counts, times, metrics, line numbers) are monospace and right-aligned in tables, with tabular figures. Fonts are self-hosted under `web/fonts/`, nothing is fetched from a third party. Thin 1 px borders, no shadows, no rounded cards, tight spacing. A single column up to about 1100 px.

## Testing

- Playwright specs under `web/tests/` (see the Tests note under Implemented notes), run against fixtures and `robocoder serve`; Python tests cover the leaderboard numbers and the JS/Python parity of the stats.
- A fixture index and clips under `web/fixtures/` so the app runs before there are real results. Fixtures are never copied into `results/`.

## Not in v1

Side-by-side comparison of two agents on one task, accounts, and syntax highlighting.

## Web-first

Owner request of 2026-12-20: every CLI flow must be reachable from the web app. [WEB_FIRST.md](WEB_FIRST.md) has the CLI-vs-web parity table, the UI principles with sources, the target pages (`#/start`, `#/jobs`, `#/tasks`, `#/eval`, `#/suites`, `#/integrity`, `#/settings`) and the build slices. Slices W0a-W0c are built: central route table with per-route titles and `h1` focus (`web/pages/routes.js`), shared UI kit (`web/pages/ui.js` `emptyState`/`errorSummary`/`statusLine` and `web/pages.css`), and `#/new` moved out of `workbench.js` into `web/pages/new.js`. When a page is ready, focus goes to its heading, unless the user moved the focus while the page was loading (`focusH1` in `web/app.js`, #134). The jobs list (W5a), the start page (W6b) and the tasks pages (W7c) are built, see below. The remaining pages and backend slices are planned; the existing run viewer and leaderboard content stay.

### When the session cannot be read

- `sessionInfo()` in `web/pages/session.js` (`web/workbench.js` exports it too) gives the session, or `null` for a 404, which means that there is no API (a static server): the pages show their read-only text. Any other failure (a 500, a dropped request, no reply within 10 s, a reply that is not a session) throws "robocoder serve did not answer".
- Pages read it through `withSession()`. On a failure it shows that text (`role="alert"`) with a Retry button. Retry asks again: if it fails, focus stays on the button; if it works, the page shows and focus goes to its heading, unless the user had moved it to a control that is still there. The export button, the demo button and the task builder's requests show the same text, and pressing them again asks again.
- An error while the page is built after the session was read is not about the session, so there is no Retry. `withSession()` replaces the page with a card (`#render-error`): the heading "This page could not be shown", the text `Could not render: <message>` (`role="alert"`) and a link to the saved runs. If focus was on the page, it goes to that heading; after a Retry it goes there too. The heading shows the focus ring if the element that had focus showed it: a link, button or field with keyboard focus, or the page's own heading marked `.kbd-focus`. After a mouse click it shows no ring (#135).
- Spec `tests/session-error.spec.mjs` (`#/new`, `#/start`, `#/jobs`, `#/tasks`, `#/tasks/new` and one placeholder page, `#/settings`, at 1440 and 390 px by keyboard; mouse, late and missing answers, the export button, and errors while a page is built).

### Start page and demo (`#/start`, `web/pages/start.js`)

- One primary button, "Try a demo", a task choice (default `cartpole_balance`) and a link to `#/new`. The demo needs no API key: it runs the baseline, a controller that does nothing, so it does not solve the task.
- `startDemo` in `web/workbench.js` reads `GET /api/session` for the CSRF token, then sends `POST /api/runs` with `{"agent": "scripted", "task_id": ...}` and no `X-Api-Key` header. The cancel token goes to `sessionStorage` as for any run, so Stop and reload work. The page then opens `#/run/live`.
- When the demo has ended, the run page says what is next: a run with your own model at `#/new` (`#demo-next`).
- Refusals are shown as text on the page: 403 (server started with `--allow-non-loopback`), 429 (queue full), any other reply, and no answer. Under the static `web/server.mjs` the page is read-only and has no demo button.
- The empty runs page (`#no-runs`) has a "Try a demo" button that opens `#/start`; it does not start a run itself. Nothing redirects from `#/`.
- A fresh install has no `results/index.json`: a 404 for that default file counts as no runs, on both servers, and the header says "no results/index.json" (`web/app.js`, `tests/no-results.spec.mjs`). Bad JSON, any other status, no answer, and a 404 for an explicit `?data=` show "Could not load results" on every page. Both servers answer 403 for a file without read permission and 500 for other errors than a missing file, so those cases do not read as no runs.
- Spec `tests/start.spec.mjs` (real server; the whole path at 1440 and 390 px by keyboard, refusals, reload and Stop).

### New run form (`#/new`, `web/pages/new.js`)

- One column. Each field has its label above it, then a hint where one helps, then the control, all joined with `for` and `aria-describedby`. The styles are the `.wf-field` ones in `web/pages.css`.
- Model is a list of the models of the chosen provider, or of the CLI agent chosen on the form, with the default first and preselected. Another provider or agent brings its own list and default. The lists come from `models` in `GET /api/session`, and their only source is `MODELS` in `robocoder/agents/models.py`: change models there, not in the page.
- Provider lists every HTTP provider that `GET /api/session` names, by its name in `PROVIDERS` (`web/pages/session.js`, also used by the task builder). Another provider empties the API key field, because a key belongs to one provider. Spec `tests/providers.spec.mjs` (real server, 1280 and 390 px).
- "Another model" at the end of the list shows a Model id field, because the server accepts any well-formed id and models come out faster than this list changes. A CLI agent left on its default sends no `model`, except Grok Build, whose first entry is a real model (`grok-4.7`).
- Errors are checked on Start run and shown in plain words under their field. The first bad field gets the focus, and Advanced opens if it is in there. Only with two or more errors is there also a summary at the top, with a link to each field. Another provider, agent or model takes away the errors that no longer hold and keeps the rest.
- Spec `tests/new-run-models.spec.mjs` (fake API with made-up models; one test on a real server) and `tests/new-run.spec.mjs`.

### Connect OpenRouter (`#/new`, `web/pages/openrouter.js`)

- A card above Provider. "Connect OpenRouter" posts to `/api/openrouter/connect` and opens the address in the reply, only if it is OpenRouter's. The user signs in there and comes back to `#/new?agent=openrouter&openrouter=<outcome>`. The outcome is one of four fixed words; the page turns it into a text and removes it from the address. The task and attempts are kept in `sessionStorage` meanwhile, never a key.
- Connected: the card says "OpenRouter connected" and where the key is kept (in two halves, in the macOS Keychain or system keyring and in a private file, or whole in a file in the config folder; `kept_in` of `GET /api/session`), and has a Disconnect link, which deletes the key from this computer. The key at OpenRouter itself stays until the user removes it there, and the page says so. The API key field is optional; a typed key wins. With nothing else chosen, a connected OpenRouter is the preselected provider.
- With OpenRouter as provider, Model lists what `GET /api/openrouter/models` gives, in one `optgroup` per maker (Claude, GPT, Gemini, Grok and DeepSeek first, newest model first). Until it arrives, and if it fails, the short list of `models.py` shows. The default stays the first model of `models.py`.
- The page only learns whether and where a key is stored. Under `--allow-non-loopback` the card says why there is no button.
- Spec `tests/openrouter-connect.spec.mjs`: fake API at 1440 and 390 px, and the whole flow on a real server with a stubbed OpenRouter.

### Coding agents on this computer (`#/new`, `web/pages/cliagents.js`)

- "Who writes the code" has a radio card for the API provider and one for each CLI that `GET /api/cli-agents` reports, in plain words: "Claude Code: signed in, ready", "Codex: installed, not signed in", "Gemini CLI: not installed". Those that are not installed are in a closed list below the others.
- Ready ones can be chosen and need no key; the provider and key fields are hidden then. A CLI whose sign-in could not be checked can be chosen too.
- "Sign in" starts the CLI's own login on the server, and the card asks every 2 s until it ends. When that is not possible (no display, over SSH, or a CLI that signs in only in a terminal), the card has the one-line command with a Copy button. A CLI that is not installed has its install line. "Check again" asks the server for a new check.
- The cards replace the Agent list in Advanced. Without an answer from the server, that list stays.
- Spec `tests/cli-agents.spec.mjs` (fake API, 1440 and 390 px).

### New run with the server's key (`#/new`, `web/pages/new.js`)

- Under `robocoder serve --use-env-keys`, the key field is optional for each provider that `GET /api/session` marks `true` in `env_keys`, and the form says that the run uses the server's key. With an empty field no `X-Api-Key` header is sent; a key typed in the form is sent and wins. The page only gets booleans, never a key.
- Without the flag, and for providers without a server key, the key is required as before. If the server was restarted without the flag, the form asks for a key.
- The task builder (`#/tasks/new`) does the same for its provider drafters (see Task builder below).
- Spec `tests/env-keys.spec.mjs` (fake API, and a real server with a test key that must not reach the browser).

### Jobs (`#/jobs`, `web/pages/jobs.js`)

- Lists the jobs of `GET /api/runs` newest first: task, status in words (`Queued, position 2`, `Running`, `Finished, solved`, `Finished, 3 of 4 solved` when only some trials were, `Finished, not solved`, `Cancelled`, `Error: <type>`), provider, model and attempts. Each row links to `#/job/<id>`, a placeholder until W5b. The list does not update by itself: Refresh reads it again and keeps focus, and a `role="status"` line gives the count and the time. A saved custom task with a name shows as `name (id)`, and Refresh reads the names again too.
- Expired jobs are left out. The server lists a finished job past its 1 h TTL until the next `GET /api/runs/<id>` or new run, and the list has no finish time to filter on. So when any job is done the page asks for one job, which makes the server drop every expired one, and reads the list again. It picks a waiting or running job if there is one; if all jobs are done and the newest has expired, the browser console shows one 404.
- No jobs: a short text and New run. Under `--allow-non-loopback` (403) and when the list cannot be loaded: what to do. Under the static `web/server.mjs`: read-only text, with no call to `/api/runs`.
- The header links here (`#nav-jobs`, after Runs). The link is marked current on `#/jobs` and on `#/job/<id>`.
- Specs `tests/jobs.spec.mjs` (1440 and 390 px, keyboard only, expiry against the real server with a short TTL) and `tests/jobs-nav.spec.mjs` (the header link, down to 320 px).

- A job of several tasks or trials names the first task and how many more, the number of tasks and trials, and its attempts against the limit of all trials together: `1 task, 2 trials, 4 of 4 attempts`.

### A live run of several tasks or trials (`#/run/live`, `web/workbench.js`)

- `#strip` holds one row of attempt tiles per task and trial, with its state in words (`arm_reach, trial 2 of 2: running`). It is a scroll box that keeps its scroll position and focus on updates. The heading, status text and run list name the task and trial under way; an ended run says how many trials it solved.
- `?a=` counts on from one trial to the next, so the arrow keys move through all attempts. One task with one trial keeps the plain strip, and `?a=` is its attempt number.
- An attempt that starts again after a failed agent call keeps its number and its tile, also with one trial.
- The server keeps the last 2000 events of a run. After a reload, a trial or attempt whose events are gone reads `ended` or `no record`, and the run says "solved at least N".
- Spec `tests/multi-run.spec.mjs` (1440 and 390 px, and a real server).

### Tasks (`#/tasks`, `web/pages/tasks.js`)

- Lists the tasks of `GET /api/tasks`: built-in ones, then registered custom ones, each with its difficulty and goal. "Run <task>" opens `#/new?task=<id>`. It is shown for tasks in `GET /api/session` `tasks`, which is what `#/new` offers: the built-in tasks and the saved custom ones. Any other task shows its `robocoder run --task` command instead.
- The list is asked for only when the session has `capabilities`, which `robocoder serve` always sends. Under the static `web/server.mjs`: read-only text, with no call to `/api/tasks`.
- A saved custom task has "Rename" and "Delete" (not under `--allow-non-loopback`). Its name, if it has one, stands before the task id here. An empty name shows only the id again. A saved task on a Menagerie robot also has the license line of its robot card; a task on a built-in rig has none.
- Both open a modal `<dialog>`: the focus stays inside, Escape and Cancel close it and give the focus back. Delete starts on Cancel, so a second Enter deletes nothing. A refusal stays in the dialog, and closing it then reads the list again, because the task may be gone. After a success the list is read again and the status line says what changed; the focus goes to the renamed row, or after a delete to the "Custom tasks" heading (the page heading if none is left).
- Other pages show a named task as `name (id)`: the runs list and the run page (`#/`, `#/run/<id>`, live runs too), `#/leaderboard` with its published verdicts, `#/details` and its run pages, `#/jobs`, and the task choices of `#/start` and `#/new`. Built-in tasks and tasks without a name show the id alone, as does a deleted task once the names are read again. Links, requests and saved results keep the id.
- `taskLabel()` in `web/pages/session.js` makes that text from `task_names` in the newest `GET /api/session` answer. `loadTaskNames()` reads the names again when a runs, run, leaderboard or details page is opened, when the verdicts are shown, and when `#/jobs` loads or is refreshed, but only if a custom task may be shown. It waits at most 1 s; after that the page shows with the names it already has, or with ids if it has none, until it is drawn again. The results pages and the verdicts do not ask a static server.
- Specs `tests/task-manage.spec.mjs` and `tests/task-names.spec.mjs` (the names on the other pages).
- "Create a task" opens the builder. The 3D scene stays beside the list from 1101 px, above it on smaller screens.

### Task builder (`#/tasks/new`, `web/pages/tasks.js`)

- Robot is a group of radio cards. "Choose for me" is selected at the start and sends no `rig`, so the drafter picks `arm_reach` or `block_push` from the goal. The other cards are `arm_reach`, `block_push` and the robots of `GET /api/menagerie` (5 today). If that list does not load, a line under the cards says so and the built-in ones still work.
- A Menagerie card shows category, DoF, the credit line "<robot> by <author>, license <SPDX>", all of it one link to the pinned LICENSE, and "Cached" or "Not downloaded" with a button such as "Download 2.7 MB". Only that button downloads (`POST /api/menagerie/<robot_id>/fetch`); opening the page, choosing a card, drafting, previewing and confirming do not. The card says when the download runs, and then "Cached" or why it failed; after a failure the button can be pressed again. Draft task with a robot that is not downloaded sends nothing, and the error summary links to its card.
- Under `--allow-non-loopback` a Menagerie robot that is not downloaded cannot be chosen and has no button. Downloaded ones can be chosen.
- The draft and the preview of a task on a Menagerie robot have the same credit line below the spec JSON. The step after Confirm has it too. A task on a built-in robot has none. The link is made only for a `https://github.com/` address. The credit links here, on the cards and in the saved-tasks list have a visually hidden "(opens in a new tab)".
- Goal, robot and drafter go to `POST /api/spec/draft`. Keywords draft by default. Each HTTP provider is offered as a drafter and has an API key field. A typed key stays in it and is sent only in the `X-Api-Key` header; changing the drafter empties it. The key is required, except for a drafter that `GET /api/session` marks `true` in `env_keys` (`robocoder serve --use-env-keys`): with an empty field no header is sent and the draft uses the server's key; a typed key wins.
- The draft ("Check the task") shows the goal as typed, the task in English as compiled from the spec, the drafter's notes, the task id, the spec hash and the spec JSON.
- Below them are the fields "Tolerance (m)" (only for a goal that has one) and "Time limit (s)" and the button Preview, which sends the spec with these values to `POST /api/spec/preview`. A new tolerance also goes into the `reached` terms of the check that had the old one. An empty value, or one that is not above 0, sends nothing; a refused one shows the server's reason and keeps the draft and the fields.
- The reply replaces the draft as "Preview of the task", with the new English text, id and hash, the result of the do-nothing gate and the pictures: the GIF of the first seconds without a controller with Pause / Play, and "Show frames" (the contact sheet). Under `prefers-reduced-motion: reduce` it starts with the still. When the pictures were not drawn or do not load, a status line says so. When a picture does not load, the line replaces the pictures and their buttons, and takes the focus if it was on one of them.
- While a draft or preview runs, a Stop button stands right after the button that started it (Draft task or Preview). Stop closes the request, the server drops the work at its next check ([ARCHITECTURE.md](ARCHITECTURE.md)), and a late answer is not shown. Stop then goes away, the focus returns to the button that started the work, and a status line says "Draft stopped. Nothing was saved." or "Preview stopped. The task below is the last checked one." Edited values stay in their fields and still cannot be confirmed. Confirm has no Stop.
- Preview is optional, but Confirm and "Download spec" refuse a tolerance or time limit that was changed and not previewed; the error summary links to the field.
- Confirm sends the spec and the hash shown to `POST /api/spec/approve`, which checks both again and saves the task in `results/custom_specs/` ([TASKGEN.md](TASKGEN.md) section 5). Then the page shows "Task saved", the task id, "Run it" (`#/new?task=custom_<hash12>`) and, as a second choice, "Download spec".
- Under `--allow-non-loopback` the server does not save. The draft and its preview say so and have the spec file and the `robocoder run --spec` command in place of Confirm.
- One request at a time. Each request reads the session again, so a restarted server does not refuse the page. Errors go to the error summary, which takes focus; a finished step moves focus to its heading.
- Spec `tests/tasks.spec.mjs` (1440 and 390 px, keyboard only, markup in server strings, and a real server with its own root: save, "Run it", a run of the saved task, and `robocoder spec check` on the downloaded file), `tests/task-preview.spec.mjs` (the preview step, and Stop for a draft and a preview), `tests/taskgen-menagerie.spec.mjs` (robot cards, download, and the credit line on the cards, the draft, the preview, the step after Confirm and the saved-tasks list) and `tests/draft-env-keys.spec.mjs` (the optional key).

## Docs page on a phone

`docs/index.html` is written by `render_html` in `robocoder/leaderboard.py`; change that and run `robocoder leaderboard`, never edit the page by hand. Each table sits in its own scroll box (`<div class="scroll" role="region" aria-label="Overall table" tabindex="0">`), so the page never scrolls sideways at 390, 375 or 320 px and the keyboard can scroll a wide table. Tests: `tests/test_docs_page.py`, `web/tests/docs-page.spec.mjs`.

## Mascot

Built: the shared component (`web/mascot.js`, `web/mascot.css`, `web/mascot/` PNG assets, linked from `web/index.html`) and the run viewer (the 3D foreman above the run list, or `#run-foreman` in the `#runcard` header while that list is a closed drawer; both set by `runState()` from the whole run, not the selected attempt). The foreman head is the favicon of the web app and the docs page, and also the brand mark in the web app header, there without the light tile (`brand.png`). The other views, including empty, loading, error and "Page not found" (any unknown hash route), have one foreman each, except the details tables: see "Where foreman is" in [MASCOT.md](MASCOT.md). The site mascot is "foreman", a white capsule robot with an amber-eyed face screen and a terracotta hard hat. It shows run state next to the existing text: running (focused, amber ring), passed (happy, green check), failed (confused, red x), empty (sleepy). It is an inline SVG driven by `data-expr` and `data-chest` attributes, animated with CSS transforms and opacity only, with all motion off under `prefers-reduced-motion: reduce`. CSS lives in linked `web/mascot.css` (strict CSP, no inline styles). Spec: [MASCOT.md](MASCOT.md).

### Where foreman stands

One rule: **a view with the run list has the 3D foreman at the top of that list; every other view has one smaller foreman of its own. Never two at once.**

- **Runs (`#/`, `#/run/<id>`, `#/run/live`), 1200 px and wider:** `#home-foreman` is the first item of `#runlist`, 200 x 200 px, in the same place whatever the route or the state of the run. He shows the state of the run on screen. `runScreen()` in `workbench.js` puts him there without looking at the route. It is one node for the whole session, so another run or page does not load him again.
- **Runs below 1200 px:** the run list is a drawer, and he is in it, at its top. While the drawer is closed, the 2D face `#run-foreman` in the run card stands in for him (56 px, 40 px at 700 px and below), and nothing 3D is downloaded. An update of a live run leaves an open drawer open, with its focus and scroll position; going to another page closes it (#148).
- **Views without the run list** (Jobs, Leaderboard, Tasks, New run, no runs yet, unknown run, errors): one foreman in the page itself, listed under "Where foreman is" in [MASCOT.md](MASCOT.md). On Tasks he is part of the 3D scene.
- **No box:** `#home-foreman`, `#hero-foreman` on the docs page, the picture on `#/new` and the brand mark have no background, border or shadow, and the canvas is transparent (`alpha: true`, clear alpha 0), so he stands on the page colour with only the soft shadow under his wheel. His still pictures (`web/mascot/foreman-default.png`, `chest-*.png`, `pose-three-quarter.png`), shown while loading, under reduced motion and without WebGL, are transparent too. Retake them with `web/tests/support/foreman_posters.mjs` after a change to the model or the light.

Specs: `tests/foreman3d.spec.mjs` (same box on every run view, transparent wrapper, canvas and pictures), `tests/mascot-site.spec.mjs` (one foreman per view).

### 3D foreman

`web/foreman3d.js` draws `web/mascot/foreman.glb` with three.js in the docs hero and above the run list of the workbench. It plays the clips baked into the model with `THREE.AnimationMixer`; the model comes from `scripts/foreman_blender.py` (Blender, only to rebuild it). Behaviour and fallbacks: [MASCOT.md](MASCOT.md), "3D on the site".

**three.js 0.185.1 is vendored** in `web/vendor/three/`, not loaded from a CDN:

- `robocoder serve` sends `script-src 'self'`, so a CDN script is blocked there. Allowing one would weaken the CSP on the page that takes API keys.
- Subresource integrity does not cover it: `import()` takes no integrity value, and the import map that could carry one must be inline, which the same CSP blocks.
- The site makes no third-party requests, and it works offline.

| | bytes |
|---|---|
| `three.core.min.js` + `three.module.min.js` | 750,938 |
| `GLTFLoader`, `OrbitControls` and the two helpers GLTFLoader imports | 81,856 |
| all six modules | 832,794 (about 210 KB gzipped; `robocoder serve` does not compress) |
| `foreman.glb` | 295,964 |

Nothing is downloaded until the foreman scrolls into view, and three.js only if WebGL 2 works and reduced motion is off. `web/vendor/three/README.md` has the rebuild commands; `tests/test_foreman3d_site.py` pins each file's SHA-256.

### 3D scenes

`web/scenes3d.js` plays Blender-built models on two views: foreman with a clipboard on `#/tasks`, and the robot of the task in `#no-clip` on run pages. It uses the vendored three.js and the renderer, lights and shadow of `web/foreman3d.js`, with one canvas and one WebGL context for all scenes. A run page 1200 px or wider has a second context, for the 3D foreman; on home the task robot stays a picture. The nine models (`web/scenes/*.glb`, 623 KB together without the posters) and their PNG posters come from `scripts/scenes_blender.py` and `scripts/scene_posters.mjs`. Which scene shows where, loading and fallbacks: [MASCOT.md](MASCOT.md), "Scenes".

### The docs page

The docs page loads `../web/`, so serve the repo root with a static host (`python -m http.server`). Opened as a `file://` page it keeps the PNG. `robocoder serve` sends `docs/*.html` as plain text (only `web/` may run script on its origin), so there the 3D foreman is in the workbench only.
