# Web-first

Owner request, 2026-12-20 (Joseph): "we want this to be user friendly as possible so everything must be driven through the web application." This document audits what the web app can do today, picks the UI practice to follow, and slices the work so every CLI flow is reachable from the browser. Docs only; nothing here is built yet unless the table says "today".

Related: [FRONTEND.md](FRONTEND.md) (what the viewer is), [ARCHITECTURE.md](ARCHITECTURE.md) (serve guards, run manager, storage), [design/playground.md](design/playground.md) (serve/run design), [MASCOT.md](MASCOT.md) (parallel lane), [HARNESS_ROADMAP.md](HARNESS_ROADMAP.md) (priorities; this does not reorder them).

## 1. Principles adopted

Each is a rule we can test, with the source it comes from (all pages were read on 2026-12-20).

| # | Principle | What it means here | Source |
|---|---|---|---|
| P1 | Visibility of system status | Every run, queue position, verify or audit job shows its state in words, within about 1 s of a click. | [NN/g 10 heuristics](https://www.nngroup.com/articles/ten-usability-heuristics/) |
| P2 | Progress feedback by duration | Under 1 s: nothing special. 2-10 s: a small counter. Over 10 s (a run, an audit): show what is being processed (attempt 2 of 5, seed 3 of 10), not a bare spinner. | [NN/g response times](https://www.nngroup.com/articles/response-times-3-important-limits/) |
| P3 | Progressive disclosure, two levels | Basic form: task, agent, key, Start. "Advanced" holds trials, timeouts, jail, egress, held-out round. Never a third level. | [NN/g progressive disclosure](https://www.nngroup.com/articles/progressive-disclosure/) |
| P4 | Sensible defaults | Prefill the common value (first task, 3 attempts, 1 trial, egress allowlist, jail auto) instead of an empty form. | [NN/g defaults](https://www.nngroup.com/articles/the-power-of-defaults/) |
| P5 | Empty states teach and offer the next action | "No runs yet" has a Start run button and a demo run link; nothing is a blank box while loading. | [NN/g empty states](https://www.nngroup.com/articles/empty-state-interface-design/) |
| P6 | User control, error prevention, recovery | Stop on every job; a specific confirm only for irreversible actions (rotate salt, apply regrade); undo or a dry run otherwise. Dialog buttons name the outcome. | [NN/g confirmation dialogs](https://www.nngroup.com/articles/confirmation-dialog/), heuristics above |
| P7 | Error summary plus inline message | A rejected form focuses a summary that links to each bad field; wording matches the field's message; no echo of secrets. | [GOV.UK error summary](https://design-system.service.gov.uk/components/error-summary/) |
| P8 | Status messages are announced | Live run text uses `role="status"`; focus does not move. Errors that need action use `role="alert"`. | [WCAG 2.2 SC 4.1.3 (Understanding)](https://www.w3.org/WAI/WCAG22/Understanding/status-messages.html) |
| P9 | Keyboard first | Real DOM focus, visible focus ring, DOM order = tab order, no positive `tabindex`, roving tabindex inside tab strips and tables. | [WAI-ARIA APG keyboard interface](https://www.w3.org/WAI/ARIA/apg/practices/keyboard-interface/) |
| P10 | WCAG 2.2 AA | New in 2.2 and applicable: 2.4.11 Focus Not Obscured, 2.5.7 Dragging (no drag-only controls), 2.5.8 Target Size (24x24 CSS px), 3.3.7 Redundant Entry, 3.3.8 Accessible Authentication (the key field must allow paste; password-manager filling is decided in W4c). Reflow (1.4.10): no two-axis scroll at 320 px. | [WCAG 2.2](https://www.w3.org/TR/WCAG22/), [2.5.8](https://www.w3.org/WAI/WCAG22/Understanding/target-size-minimum.html) |
| P11 | Reduced motion | All non-essential motion (mascot, pulses, transitions) is off under `prefers-reduced-motion: reduce`; state stays visible as text. | [MDN prefers-reduced-motion](https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/At-rules/@media/prefers-reduced-motion) |
| P12 | Mobile-first, responsive | Single column first, panes added at wider widths; viewport meta present; test at 375 and 390 px. | [MDN responsive design](https://developer.mozilla.org/en-US/docs/Learn_web_development/Core/CSS_layout/Responsive_Design) |
| P13 | Live streams that survive reconnects | SSE with `id:` so `EventSource` reconnects and resumes with `Last-Event-ID`. HTTP/1.1 caps ~6 connections per browser and host, so one stream per page, closed on leave. | [MDN server-sent events](https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events/Using_server-sent_events) |
| P14 | Say what happens next | A started job ends on a page with its id, state, what will happen next and where results land (GOV.UK confirmation pattern); the URL is bookmarkable. | [GOV.UK confirmation pages](https://design-system.service.gov.uk/patterns/confirmation-pages/) |

Zero-setup onboarding is not a separate source: it is P4 + P5 + P14 applied to the first visit (section 3, `#/start`).

## 2. Parity audit

Method: `robocoder --help` and every subcommand's `--help` (17 top-level commands, plus `spec check|draft` and `heldout init-salt`), read against `robocoder/serve.py`, `robocoder/runs.py`, `web/index.html`, `app.js`, `workbench.js`. Web routes today:

- Hash routes: `#/` (newest run), `#/run/<id>?a=&s=`, `#/run/live`, `#/leaderboard?agent=`, `#/new?agent=&task=`, `#/details[/run/<id>]` (legacy leaderboard/viewer). Nav: Runs, Leaderboard, Tasks (`#/tasks`, a placeholder until W7c), New run.
- API (`robocoder serve` only): `GET /api/session` (csrf, task names, providers, active run id), `POST /api/runs`, `GET /api/runs/<id>`, `GET /api/runs/<id>/events` (SSE), `POST /api/runs/<id>/cancel`. Static: `/web/`, `/results/`, `/docs/`. No `GET /api/runs` list; no other endpoint. `web/server.mjs` is static only (no API; the New run page then says it is read-only).

**What New run can and cannot do today.** Can: one built-in task, provider `anthropic` or `openai` (HTTP LLM agent, no tools), free-text model, attempts 1-8 (form default 5, API default 3), key typed per run and sent only in `X-Api-Key`, live attempt tiles over SSE, Stop (cancel token in `sessionStorage`), a queue (1 running, 5 waiting, then 429 "queue is full"), re-attach after reload in the tab that started the run. Cannot: CLI agents (`claude`, `agy`, `scripted`, `agents/*.toml`), several agents or tasks or `all`, custom specs, trials, workers, resume, timeout/jail/egress/attempt-memory/held-out-round options, a run history list, or saving to `results/`. Web runs write to `.robocoder/playground_runs/<id>/`, are removed lazily (finished runs older than 1 h go on the next `get` or `start`; there is no timer and no startup sweep today), and never reach the leaderboard.

| Flow | CLI today | Web today | Gap |
|---|---|---|---|
| Browse tasks | `list` | `/api/session` task names in the New run form; `GET /api/tasks` has the goals but no page shows them | No task page yet (`#/tasks` is a placeholder). |
| Evaluate a controller | `eval [TASK] CONTROLLER... [--spec] [--seeds] [--out] [--no-render]` | none | Whole flow. |
| Validate a spec | `spec check SPEC` | none | Whole flow. |
| Draft a spec from English | `spec draft GOAL [--out] [--yes] [--offline] [--model]` | none | Whole flow (design/playground.md has `POST /api/spec/preview`, not built). |
| Start the server | `serve [--host] [--port] [--allow-non-loopback]` | n/a | A terminal is still needed once; no `--open`. |
| Reference controllers | `reference [--task]` | none | Whole flow. |
| Run an agent | `run --agent A[,B] (--task T[,T]\|all \| --spec F) [--max-attempts] [--model] [--timeout] [--no-attempt-memory] [--jail] [--egress] [--heldout-round] [--trials] [--workers] [--resume]` | `#/new`: 1 HTTP-LLM provider, 1 task, model, attempts, key; SSE; Stop | CLI agents, multi-agent/task, spec, trials, workers, resume, advanced flags, queue, history, official (leaderboard) mode. |
| Run a suite | `suite SUITE.toml [--status] [--dry-run] [--no-attempt-memory]` | none | Whole flow. |
| List agents | `agents [--json]` | `/api/session` lists providers only | No "is this binary on PATH" view. |
| Held-out salt | `heldout init-salt`, `heldout-salt [--new] [--force] [--path]` | none (the gate condition "Only salted held-out seeds are used" counts public-dev results; the tables do not label rows per mode) | Status (fingerprint), create, rotate. |
| Regenerate leaderboard | `leaderboard [--skip-audit] [--skip-verify] [--submissions-dir] [--verdicts]` | reads `results/index.json` and `gate.json` read-only; downloads index | Cannot regenerate; the "Regrade" button only shows "run `robocoder regrade` in your terminal". |
| Verify a result | `verify TARGET [--results-dir] [--no-replay]` | `#chain-badge` recomputed in the browser (hashes, links, bundle sha); replay not re-run | No full verify (replay, `result_sha256`); no trigger button. |
| Replay | `replay PATH [--seed] [--tolerance] [--json]` | `#replay-badge` from stored data | No trigger; no tolerance control. |
| Regrade | `regrade [--results-dir] [--task] [--agent] [--all] [--dry-run] [--heldout-round]` | note "N runs graded under older rules" + terminal hint | Dry run, apply. |
| Grader audit | `audit [--task] [--seeds] [--json]` | gate condition from `gate.json` | No run, no per-variant verdicts. |
| Leak audit | `leak-audit PATH [--task] [--heldout-round] [--json]` | per-row "leak-flagged" and a count column | No rescan; no findings view. |
| Env check | `env-check [--lock] [--json]` | none | Whole flow. |
| Export LeRobot dataset | `export-lerobot SOURCE --out OUT [--seeds] [--units] [--format] [--repo-id] [--only-passed] [--overwrite] [--json]` | none | Whole flow. |
| Outside submissions | none yet (roadmap C4/T8) | none | Not a parity gap; design when C4 starts. |

Short gap list: eval, spec check/draft, task builder, reference, CLI agents, multi-run/trials/suite, queue and history, official runs, salt, leaderboard regenerate, full verify/replay, regrade apply, audit, leak-audit, env-check, setup status, no-terminal launch.

## 3. Target information architecture

Hash routes stay (static-hostable viewer). Routes that need the server show the read-only fallback with one line on how to start `robocoder serve`. Existing ids and routes are kept (mascot brief rule, existing specs must pass).

| Route | Page | Primary action | CLI flows covered |
|---|---|---|---|
| `#/start` (new; linked from the `#no-runs` empty state, which stays) | First run | "Try a demo" (the `scripted` baseline agent on a built-in task; no key) then "Use my own model" | onboarding, `agents` |
| `#/` , `#/run/<id>` | Runs / viewer | Watch and compare attempts (exists) | read side of `run`, `replay`, `verify` |
| `#/new` | New run | Start run: task(s), agent(s), key; Advanced disclosure (trials, attempts, timeout, jail, egress, attempt memory, held-out round, resume, official toggle) | `run`, `reference` (agent = "reference"), `agents` |
| `#/jobs`, `#/job/<id>` | Jobs | Follow queue/live job, Stop, Retry; `#/run/live` redirects here | `run`, `suite`, `verify`, `audit`, `regrade`, `leak-audit` output |
| `#/tasks`, `#/tasks/new` | Tasks and builder | Pick a task; build one: plain-English goal, preview of the check in words, confirm | `list`, `spec check`, `spec draft`, `run --spec` |
| `#/eval` | Try a controller | Paste or upload `controller.py`, pick task/seeds, Evaluate | `eval`, `replay` (of the result) |
| `#/suites` | Suites | Pick `suites/*.toml`, Dry run, Run (always resumes), status table | `suite` |
| `#/leaderboard` | Leaderboard | Rank and filter (exists); "Refresh leaderboard" job | `leaderboard` |
| `#/integrity` | Integrity | Per-row Verify (full), Replay, Audit, Leak-scan, Regrade (dry run first) | `verify`, `replay`, `audit`, `leak-audit`, `regrade` |
| `#/settings` | Setup and health | Fix list: agents on PATH, env-check, jail, salt fingerprint, "Create salt" | `agents`, `env-check`, `heldout`, `heldout-salt` |

Cross-page rules: one stream per page (P13); every page has an empty state with an action (P5); each job page shows state as text plus the stop control (P1, P6); titles update per route and focus moves to the `h1` on navigation (P9).

## 4. Launching runs safely from the web

Reuse and extend `robocoder/runs.py`; do not add a second runner.

- **Queue.** Keep one worker (MuJoCo/EGL and salt env are process-wide). A FIFO queue (cap 5, then 429; shipped in W3a) replaced the 429 on a second start. A job has `kind` (`run`, `eval`, `suite`, `verify`, `replay`, `audit`, `leak_audit`, `regrade`, `env_check`), state (`queued|running|finished|cancelled|error`) and a minted 192-bit id and cancel token, as today.
- **Request shape.** Fields are whitelisted per kind; unknown fields stay 400. No file paths from the browser: tasks and results are chosen by id, specs by `spec_hash`, controllers by upload body (size-capped, 64 KiB, written inside the job directory only), suites by name from `suites/`.
- **Keys.** Either (a) `X-Api-Key` header per request, held only on the agent instance, never in a URL, body, disk, log or response (today's rule, canary-tested); or (b) the server's own environment (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`), used only when started with an explicit `robocoder serve --use-env-keys`. `/api/session` then reports a boolean per provider, never a value. The browser never stores a key in `localStorage`/`sessionStorage`/cookies; the field is `autocomplete="off"` today, which may stop password managers filling it; paste works. W4c decides (WCAG 3.3.8). CLI agents (`claude`, `agy`) use the host's own login, so they need no key in the request; they run under the same jail and egress policy as `robocoder run`.
- **Official vs try-out.** Default is try-out: output goes under `.robocoder/playground_runs/`, never `results/`, as today. The Advanced "official" toggle runs the same code path as `robocoder run` (salted held-out, trials, provenance, chain), writes to `results/`, and is refused with a plain message when no salt exists, when the tree is dirty, or for an unregistered spec. It never counts toward the ranking unless it meets the existing gate.
- **Progress.** SSE as today (`id:`, keepalive, `Last-Event-ID`, closes after `run_finished`), extended with `queued` and per-seed `eval_progress` events; field whitelist plus `redact_obj` on every event. `GET /api/runs` (the job list, redacted) lets a reload or another tab find jobs. Run ids are the capability for `GET /api/runs/<id>`, so the list is loopback-only (403 under `--allow-non-loopback`), not per-caller. Only the starting tab holds the cancel token.
- **Guards kept unchanged.** Loopback bind unless `--allow-non-loopback`; exact Host allowlist; Origin on `/api/*`; for POST: exact Origin, `application/json`, per-process CSRF token, `Content-Length` cap, no query string; no CORS; strict CSP (no inline script or style); fixed error text; access log is method, path, status. New endpoints go through the same `_api` guard chain, with a test that every `/api/*` POST route rejects a missing CSRF token.
- **Non-loopback is read-only plus try-out.** `GET /api/session` hands the CSRF token to any client that can reach the port (`robocoder/serve.py:223-227`), so with `--allow-non-loopback` the token is not a secret. Under that flag the server refuses with a fixed 403: env-key mode (`--use-env-keys` fails at startup), CLI agents (host login), official runs and anything that writes `results/`, salt create/rotate, regrade apply, uploaded-controller eval, the job list, and every other mutating `kind`. Only today's try-out HTTP-LLM run with a per-request `X-Api-Key` stays. A separate server secret would lift this; none exists.
- **Uploaded controllers run untrusted code.** `robocoder eval` has no jail flag, and `jail=auto` falls back to none when `bwrap` is missing (`robocoder/sandbox.py` `resolve_jail_mode`; `isolation_mode()` reports `bwrap+audit_hook`, `unshare+audit_hook` or `audit_hook`). The UI shows the effective mode before Evaluate, and the server refuses browser-uploaded controllers unless `bwrap` is available or the request carries an explicit `allow_weak_isolation` opt-in the UI shows with its risk.
- **Destructive actions.** Rotate salt (`--force`) needs a typed confirmation and says what it invalidates; regrade apply needs the dry-run result on screen first; neither is available over `--allow-non-loopback` (see above).

## 5. Slices (Neon)

Rules: one slice = one commit; the named failing test is written first and shown failing for the stated reason (Acceptance is checked after); `cd web && npx playwright test` and `python -m pytest tests/` stay green; every page test asserts zero console errors under both `web/server.mjs` and `robocoder serve`, at 1440 px and 390 px, with a keyboard-only path and `prefers-reduced-motion`. "Mascot" column: **C** = edits a file the mascot lanes also edit (`web/index.html`, `web/app.js`, `web/workbench.js`, `web/style.css`, `web/mascot.*`, `web/mascot/`, `docs/index.html`, `robocoder/leaderboard.py`) and must be serialized with them; **-** = no overlap. Every new `/api/*` route is also covered by section 4's guard tests.

Naming: all job endpoints stay under `/api/runs`. `POST /api/runs` gains a `kind` field (default `run`, so today's callers and tests are unchanged); `GET /api/runs/<id>`, `/events` and `/cancel` serve every kind. There is no `/api/jobs`; the list is `GET /api/runs` (loopback-only, section 4). `#/jobs` is only a page name.

| # | Slice | File scope | Depends | Failing test first | Acceptance | Mascot |
|---|---|---|---|---|---|---|
| W0a | Route table, h1 focus, titles | `web/workbench.js` `parseHash`/`route`, `web/app.js` router and `setNav`, `web/index.html` (link `pages.css`), new `web/pages/routes.js` | none | new `web/tests/webfirst-routes.spec.mjs`: each section 3 route renders one `h1`, focus lands on it, title changes (red: no such routes) | existing specs pass unmodified. The table lives in `web/pages/routes.js` (route name, pattern, nav entry, lazy `import()` of the page module); `parseHash`, `route` and `setNav` read it, so every later page slice registers by editing only `routes.js` and its own page file, never `workbench.js` or `app.js` | **C** |
| W0b | UI kit | new `web/pages/ui.js` (`emptyState()`, `errorSummary()`, `statusLine()`), new `web/pages.css`, new `web/tests/ui-kit.spec.mjs` | none | fixture page: `errorSummary` focuses and links to fields; `statusLine` has `role="status"` (red: module missing) | no inline style, zero console errors | - |
| W0c | Move New run out of `workbench.js` | `web/workbench.js` (delete `newRunScreen`), new `web/pages/new.js` | W0a, W0b | none new: `web/tests/live-run.spec.mjs` and `workbench.spec.mjs` (New run cases) must stay green (pure move) | `#nr-*` ids unchanged; `git diff` shows no behavior change | **C** |
| W1 | Parity guard | new `tests/test_web_parity.py` | none | reads argparse subcommands, fails if one is missing from the section 2 table; shown red against a copy of this file with a row deleted | green on this file | - |
| W2a | Tasks and agents facts | `robocoder/serve.py`, new `robocoder/webapi.py`, new `tests/test_serve_facts.py` | none | `GET /api/tasks` (id, goal, rig, built-in/custom) and `GET /api/agents` (name, kind, on PATH, needs key) return 404 today | no secret values; guards as other GETs; bad method 404 | - |
| W2b | Session capabilities | `robocoder/serve.py`, `tests/test_serve_facts.py` | W2a | `/api/session` has no `capabilities` or per-provider key-source booleans | booleans only, never a value; `isolation_mode()` string included | - |
| W3a | FIFO queue | `robocoder/runs.py`, new `tests/test_serve_queue.py` | W2b | second start returns 429 today; expect `queued` with position, cap 5 then 429, cancel of a queued job | canary-key grep clean | - |
| W3b | Expiry and startup sweep | `robocoder/runs.py`, `tests/test_serve_queue.py` | W3a | with a stale dir under `.robocoder/playground_runs/` and a fresh manager, the dir still exists (red); and a finished run past TTL is still listed until the next `get`/`start` | startup removes leftover run dirs; expiry stays lazy and is documented as such | - |
| W3c | Job list | `robocoder/serve.py`, `tests/test_serve_queue.py` | W3a | `GET /api/runs` is 404 today; expect a redacted list on loopback and 403 under `--allow-non-loopback` | ids only appear in that list | - |
| W3d | Loopback-only gate | `robocoder/serve.py`, `robocoder/runs.py`, `tests/test_serve_queue.py` | W3a, W4a | with `allow_non_loopback=True`, a start with `kind != run`, `--use-env-keys` or a CLI agent returns 400 "unknown field" today (`kind` and CLI agent fields are not in `BODY_KEYS`, `robocoder/runs.py:26,131`); once W4a adds them it would return 200, so the red test is written against W4a's whitelist and expects the fixed 403 | try-out HTTP-LLM run with `X-Api-Key` still allowed | - |
| W4a | Run request v2 (backend) | `robocoder/runs.py` `BODY_KEYS`/`validate`, `tests/test_serve_runs.py` additions | W3c | body with `tasks` list, `trials`, `agent: claude` is 400 today | whitelisted per kind; CLI agents use the same jail/egress as `robocoder run`; non-loopback refusal is W3d's: W4a and W3d merge together, never W4a alone (it would open CLI agents and `kind` to non-loopback) | - |
| W4b | New run form v2 | `web/pages/new.js`, `web/pages.css`, new `web/tests/new-run.spec.mjs` | W0c, W4a | basic form shows 4 controls only; Advanced holds the rest (two levels); defaults prefilled; error summary focuses the bad field | keyboard-only start; two starts show queue position | - |
| W4c | Key field decision | `web/pages/new.js`, `web/tests/new-run.spec.mjs` | W4b | key never in `sessionStorage`, URL or console (red if a regression is injected) | decide `autocomplete` (today `off`, `web/workbench.js:491`, which can stop managers filling it) and record the choice here; paste must work (WCAG 3.3.8) | - |
| W5a | Jobs list page | new `web/pages/jobs.js`, `web/tests/jobs.spec.mjs` | W0b, W3c | `#/jobs` lists queued/running/finished jobs, empty state has an action | read-only fallback text under `server.mjs` | - |
| W5b | Job page, live monitor, move live state | `web/workbench.js` (`live` state, `#/run/live` handling in `parseHash`/`route`), `web/pages/jobs.js` | W5a, W0c | `#/job/<id>` text updates under `role="status"` without focus move; SSE reconnect resumes with no duplicate tile; `#/run/live` redirects | Stop has a specific label; reload re-attaches; existing live specs pass | **C** |
| W6a | Keyless demo job | `robocoder/runs.py` (`scripted` agent job), `tests/test_serve_runs.py` | W3a | demo start with no key and no network is 400 today | finishes, writes only under `playground_runs/` | - |
| W6b | Start page and "Try a demo" | new `web/pages/start.js`, `web/workbench.js` (`#no-runs` block, ~178), new `web/tests/start.spec.mjs` | W0b, W6a | empty `results/`: `#no-runs` still shows "No runs yet." and its "New run" link (`web/tests/workbench.spec.mjs:77-83` unchanged) and now also a "Try a demo" button; `#/start` has one primary button | demo ends on the viewer with "what happens next" text (P14); no redirect from `#/` | **C** |
| W7a | Spec check endpoint | `robocoder/webapi.py`, new `tests/test_serve_spec.py` | W2a | `POST /api/spec/check` is 404 today; invalid spec returns the CLI's reason | no file paths accepted | - |
| W7b | Spec draft endpoint | `robocoder/webapi.py`, `tests/test_serve_spec.py` | W7a | `POST /api/spec/draft` offline by default; LLM only with key header | nothing registers before confirm | - |
| W7c | Tasks page and builder | new `web/pages/tasks.js`, `web/tests/tasks.spec.mjs` | W0b, W2a, W7b | English goal -> check preview and hash -> Confirm -> "Run it" opens `#/new?task=custom_<hash>` | task list reuses W2a's `GET /api/tasks` (no second endpoint) | - |
| W8a | Eval job (backend) | `robocoder/runs.py`, `robocoder/webapi.py`, new `tests/test_serve_eval.py` | W3d | `kind: eval` with a controller body is 400 today; with `bwrap` unavailable (monkeypatched `bwrap_available`) it must be refused unless `allow_weak_isolation: true`; 64 KiB cap; non-UTF-8 rejected | result records the effective `isolation_mode()`; loopback-only | - |
| W8b | Try a controller page | new `web/pages/eval.js`, `web/tests/eval.spec.mjs` | W0b, W8a | page shows the effective isolation mode before Evaluate; weak mode needs an explicit checkbox naming the risk | per-seed result table | - |
| W9a | Verify and replay jobs | `robocoder/runs.py`, `robocoder/webapi.py`, new `tests/test_serve_integrity.py` | W3d | `kind: verify`/`replay` is 400 today | exit status mapped to VERIFIED/MISMATCH text | - |
| W9b | Audit and leak-audit jobs | `robocoder/runs.py`, `tests/test_serve_integrity.py` | W9a | same, for `audit`, `leak_audit` | per-variant verdicts returned | - |
| W9c | Regrade job | `robocoder/runs.py`, `tests/test_serve_integrity.py` | W9a | apply without a prior dry-run id is 400 | dry run first; apply loopback-only | - |
| W9d | Integrity page | new `web/pages/integrity.js`, `web/tests/integrity.spec.mjs` | W0b, W9c | per-row Verify, Replay, Audit, Leak-scan, Regrade; apply needs the diff on screen then typed confirmation | - | - |
| W9e | Wire-in to existing pages | `web/workbench.js` (regrade hint ~437-444), `web/app.js` (`#chain-badge`, ~548) | W9d | `#chain-badge` gets a "Run full verify" button that opens the job; the Regrade button opens `#/integrity` instead of the terminal hint | existing specs (`t3-regrade.spec.mjs`, `chain.spec.mjs`) change only where they assert the terminal hint | **C** |
| W10a | Health endpoint | `robocoder/webapi.py`, new `tests/test_serve_health.py` | W2b | `GET /api/health` (agents, env-check, jail, salt fingerprint) 404 today | salt value never in a response or log (canary grep) | - |
| W10b | Salt create and rotate | `robocoder/webapi.py`, `tests/test_serve_health.py` | W10a, W3d | create twice is idempotent; rotate without typed confirmation is 400; non-loopback is 403 | says what rotate invalidates | - |
| W10c | Settings page | new `web/pages/settings.js`, `web/tests/settings.spec.mjs` | W0b, W10b | fix list shows agents on PATH, jail, salt fingerprint, Create salt | - | - |
| W11a | Suites backend | `robocoder/runs.py`, new `tests/test_serve_suites.py` | W3d | list `suites/*.toml` by name; dry run equals `suite --dry-run` | run always resumes | - |
| W11b | Suites page | new `web/pages/suites.js`, `web/tests/suites.spec.mjs` | W0b, W11a | status table matches `suite --status` | - | - |
| W12a | Factor the run function | `robocoder/cli.py`, `tests/` existing | none | none new: existing CLI tests must stay green (pure refactor) | `robocoder run` output byte-identical on a fixed seed | - |
| W12b | Official run (backend) | `robocoder/runs.py`, new `tests/test_serve_official.py` | W12a, W10b, W4a | an official start (`official` is not in `BODY_KEYS` until W4a/W12b) is 400 "unknown field" today; once the field exists, a start without salt, on a dirty tree or with an unregistered spec must return the refusal text, not 200 | lands in `results/` with provenance and chain; `robocoder verify` passes; loopback-only | - |
| W12c | Official toggle | `web/pages/new.js`, `web/tests/new-run.spec.mjs` | W12b, W4b | toggle hidden under `server.mjs`, shows the refusal reason when blocked | - | - |
| W12d | Leaderboard refresh job | `robocoder/runs.py`, `robocoder/leaderboard.py` (only if a hook is needed), `tests/test_serve_official.py` | W12a, W3d | `kind: leaderboard` is 400 today | regenerates `results/index.json` and `docs/index.html`; loopback-only | **C** |
| W12e | Refresh button | `web/pages/leaderboard-refresh.js`, `web/workbench.js` (mount in `leaderboardScreen()`, ~375), `web/tests/leaderboard-refresh.spec.mjs` | W12d, W0a | button shows job state, then reloads data | `leaderboardScreen()` gets one mount point and a call into the module; existing leaderboard specs unchanged | **C** |
| W13a | A11y sweep, new files | new `web/tests/a11y.spec.mjs`, `web/pages.css` | W4b-W12e | per route: Tab reaches every control in DOM order; focus not obscured by the sticky header (2.4.11); targets >= 24x24 (2.5.8); no horizontal scroll at 320/375/390 | optional `@axe-core/playwright` dev dependency (ask Joseph first; changes `package.json`) | - |
| W13b | A11y fixes in shared CSS | `web/style.css` | W13a | any failure from W13a that needs `style.css` | - | **C** |
| W14 | Docs close-out | `docs/FRONTEND.md`, `docs/ARCHITECTURE.md`, `docs/HARNESS_ROADMAP.md`, this file | all | W1 fails if a new subcommand is undocumented | status column and section 2 re-audited | - |

Order (dependency-first): W0a, W0b, W0c, W1, W2a, W2b, W3a, W3b, W3c, W4a, W3d, W4b, W4c, W5a, W5b, W6a, W6b, then W7a-c, W8a-b, W9a-e, W10a-c, W11a-b in any order, then W12a-e, W13a-b, W14.

### Collision note (mascot lanes)

Mascot slices 1-7 ([docs/MASCOT.md](MASCOT.md); the integration brief lives with the Neon kit) touch `web/index.html` (stylesheet link, brand mark, favicon), `web/app.js` (loading, `#ranking-empty`, 404), `web/workbench.js` (viewer reactions near `live.listeners`, `#no-runs`, `#no-results`, leaderboard header, ~183), `web/style.css`, `web/mascot.*`, `web/mascot/` (assets), `docs/index.html` and `robocoder/leaderboard.py` (hero, favicon link, asset copy).

Colliding web-first slices: **W0a, W0c, W5b, W6b, W9e, W12d, W12e, W13b**. Reasons: W0a edits the router and `index.html`; W0c removes code from `workbench.js`; W5b changes the live-run handling mascot slice 3 hooks into; W6b adds a button at `#no-runs`, which mascot slice 4 decorates; W9e edits `workbench.js` and `app.js`; W12d may touch `leaderboard.py` and regenerates `docs/index.html` (mascot slices 2 and 6); W12e adds a mount in `leaderboardScreen()` in `workbench.js`, next to the leaderboard header mascot slices touch; W13b edits `style.css`. Rule: one lane edits those files at a time; rebase and re-run the full Playwright suite after each. W0a-W0c should land together, before mascot slice 3 or after slice 7, never interleaved. Everything else touches only new files, `robocoder/*.py`, `tests/` and docs, and can run in parallel with mascot work. Later mascot decoration should call `emptyState()` once W0b exists, instead of editing each page.

## 6. Fit with existing docs

- [FRONTEND.md](FRONTEND.md): the existing run viewer and leaderboard content stay; routing and the shell (router, nav, `#/run/live`, empty state) may change per W0 and W5-W6. Its rules stay (text nodes only, same-origin URLs, no inline script/style, self-hosted fonts, one accent colour, no page scroll at 1440x900).
- [ARCHITECTURE.md](ARCHITECTURE.md): the serve guards and `RunManager` described there are the base; section 4 extends them without relaxing any. `web/server.mjs` stays static. Storage layout (`results/`, `.robocoder/playground_runs/`, `results/custom_specs/`) is unchanged; the only new writes are the opt-in official run and the leaderboard refresh, both to existing paths.
- [design/playground.md](design/playground.md): W7 implements its unbuilt `POST /api/spec/preview` step (spec check, English, confirm); W4-W5 build the run UI that file left open (its read-only `#/play` page was removed 2026-12-24).
- [HARNESS_ROADMAP.md](HARNESS_ROADMAP.md) "Usable by an average person": serves (D) plain-English task builder, (E) zero-install web playground and (H) bring-your-own key directly, and (G) mobile layout via W13. It does not change the approved priority list (scoring integrity first).
