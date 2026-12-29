# Design: plain-English task builder (D) and zero-install web playground (E)

Status: **design history.** Most of it is built; what the web app does now is in [WEB_FIRST.md](../WEB_FIRST.md) and [TASKGEN.md](../TASKGEN.md). This was the required step before any user-facing build (see [HARNESS_ROADMAP.md](../HARNESS_ROADMAP.md) items D, E, H, I, U2, U3, D6).
Inputs: two independent critiques (Claude and agy/Gemini) of [HARNESS_ROADMAP.md](../HARNESS_ROADMAP.md), [FRONTEND.md](../FRONTEND.md). Raw text lives in `/workspace/robocoder-lanes/pg-claude.out` and `pg-agy.out` on the box (not committed).
Neither critic ran code; claims about the harness came from the docs and layout. Slice 0 (2026-12-14) checked them against the code, see [Slice 0 findings](#slice-0-findings).

## Decision gist

1. The LLM never writes MJCF or Python. It emits a typed JSON spec built from a catalog and composable check terms (D6), and a deterministic compiler produces the task. D6 is a prerequisite of D.
2. The agent is not run in the browser. The browser is a static UI; a separate Python server (`robocoder serve`) runs the loop, streams events over SSE, and keeps keys in memory only. `web/server.mjs` stays static.
3. Ship local-first (`robocoder serve` on localhost, BYO key), then a hosted mode only after sandbox hardening. User-built tasks never enter the main leaderboard.

## Where the critics agree

- **D6 first.** Spec = robot + catalog objects + D6 terms (`reached`, `held_for`, `not_touched`, `within_limit`, ...). No LLM-authored MJCF or Python `check()`. LLM output is untrusted input.
- **Preview and confirm gate** (U2, U3): rendered still, a plain-English check generated from the *compiled spec* (not the prompt), cost estimate, then run. The spec hash becomes the task version (T3).
- **Validation before showing a task:** scene loads, settles without NaN, goal not already satisfied at reset (zero-action must fail), bounded by `safety.toml`.
- **Do not build MuJoCo WASM (U10) for the MVP.** Use it later for replay only.
- **Keep `web/server.mjs` static.** The playground needs a separate server component (FRONTEND.md's "nothing writes to the server" no longer holds for it).
- **BYO key by default (H), no host key in the MVP.** Keys are never written to logs, `RunResult`, or disk; O10 (log redaction) is a blocker for H, tested with a canary key.
- **Defer desk-photo ingestion (C8).** Brittle, post-MVP.
- **User tasks stay off the main leaderboard.**
- **Public hosting is blocked on sandbox gaps:** cgroups, seccomp, egress limits, rate limits and queue (roadmap T4 and O-series).
- **Slice it:** each slice shippable on its own.

## Where they disagree, and the choice

| Topic | Claude | agy | Chosen |
|---|---|---|---|
| Build order | E before D (E with existing tasks is shippable; D is the riskiest) | D6 compiler first, then agent adapter, translator, UI | **E-shell first on existing tasks (Claude), but D6 compiler is the next slice, before any LLM translator.** E-shell is cheap and de-risks the layout. |
| Agent in the playground | Reuse CLI agents (`claude`, `agy`) on the server; "a browser agent is a different product" | New zero-tool `HttpLlmAgent` (Anthropic/OpenAI HTTP) that only returns `controller.py` text | **`HttpLlmAgent` (agy).** Host CLIs are bound to `$HOME` auth and need a shell sandbox; BYO key fits HTTP. Local mode may also expose CLI agents (open question 3). |
| Key handling | Key injected into the agent process env; verify the controller cannot read it | Key sent per request via header, held in RAM, never in env | **agy's.** With no agent process there is no env to leak. Strict provider host allowlist (no arbitrary `base_url`) against SSRF. |
| Sandbox model | Throwaway microVM/container (gVisor/Firecracker) around bwrap | Non-root container + cgroup v2 + seccomp-bpf + concurrency semaphore + 120 s TTL | **Container with cgroup v2 + seccomp (agy) as the minimum; microVM is the upgrade if hosted traffic is open.** Egress allowlist proxy is needed only where an agent calls a model; with `HttpLlmAgent` the model call happens in the API process, so the controller worker gets no network. |
| Streaming | SSE | SSE plus an `on_event` callback and cancel flag in `loop.solve` | **SSE with `on_event`/cancel in `solve`.** |
| Validation | Adds a solvability probe (planner/random policy) and a round-trip English-to-spec test; "unverified" label | Hard physical bounds in the schema (workspace annulus, mass/size, jaw width) | **Both:** bounds in the schema (cheap, deterministic) plus an "unverified" label where no reference/probe solves it. Round-trip test uses the template renderer on the spec side, not a second LLM call, in the MVP. |
| MVP breadth | One robot (`arm_reach`), reach and push; hosted mode as a later slice | Two rigs (`so101`, `arm_2link`), 4 objects, 6 check terms, keyless demo mode | **Start with one rig and reach/push goals (Claude), add the second rig and the keyless demo mode in the following slice.** |
| Held-out seeds | Not discussed | 2-3 visible seeds by default, opt-in "Verify robustness" with held-out seeds | **agy's.** Fast feedback by default; held-out stays an explicit, labelled action. |
| Hosted at all in v1? | Question: HF Space or `uvx`/Docker may satisfy "zero-install" | Question: local-first vs hosted | **Local-first plus a static replay viewer; hosted is gated on slice 6.** |

## UX flow

1. `#/play`: pick a robot, a starter chip (I), or type a goal. Paste a key (session memory only) or press **Run demo** (scripted controller, no key).
2. **Preview and confirm:** server compiles the spec; UI shows the initial-state render, the one-sentence generated check, tolerances as form fields (edits change the spec, not XML), and the cost estimate (U3). The user confirms; the spec hash is stored.
3. **Run:** three panes: goal/templates, live replay of the current attempt, and the `controller.py` diff against the previous attempt with the plain-English failure summary (F). Header: budget, spend, stop.
4. **Finish:** permalink and remix (J, G) later; export `controller.py` and spec JSON. Custom runs are excluded from `results/index.json`.

## Architecture

| Piece | Where |
|---|---|
| UI, diff view, replay | Browser, static, no build step (`web/`, new `#/play` route) |
| NL -> `CustomTaskSpec` JSON (structured output, at most 2 validation-repair retries) | Server |
| Compiler (rig templates + D6 check AST + auto `progress()` + rig `safety.toml`), generated into `tasks_user/<hash>/` | Server, pure Python |
| Agent: `HttpLlmAgent` sends TASK.md + FEEDBACK.md (+ key frames), extracts `controller.py` | Server API process |
| Controller execution | Server worker: existing bwrap + audit hook + `SafetyEnvelope` + anticheat; hosted adds container, cgroups, seccomp |
| Streaming | SSE from `robocoder serve` |
| Physics in the browser (WASM) | Not in the MVP |

Keys: browser memory (optional `sessionStorage`, never `localStorage`), sent per request over HTTPS in a header, never in URLs or permalinks, redacted by O10, covered by a canary-key test over every output file and log.

## MVP slice plan

> Update 2026-12-24: the read-only `#/play` page (`web/play.js`) was removed. The run form is `#/new`; the task page is `#/tasks` ([WEB_FIRST.md](../WEB_FIRST.md)). `#/play` below is history.

0. **Verify (S), done 2026-12-14:** see [Slice 0 findings](#slice-0-findings).
1. **E0 (S):** read-only playground shell: templates (I), replay of a saved run next to the code diff and F summaries on existing data. No execution. **Landed 2026-12-14 (`#/play`, `web/play.js`, `web/tests/playground.spec.mjs`):** templates are a static list of the seven tasks' goals; the failure pane shows the existing reason code + message, not yet the F plain-English summary (slice 2+).
2. **D6 + compiler (M), first cut landed 2026-12-14 (not user-visible):** `robocoder/spec.py` + `tests/test_spec.py` cover schema, bounds (annulus and `safety.toml` ee box), canonical hash (-0.0 normalized, duplicate keys rejected), English renderer and the zero-action gate for `arm_reach` reach. Slice 2 completed 2026-12-14: closed check-term AST (`reached`, `within_limit`, `held_for`, `all`, `any`; JSON only, bounded depth/size, hashed), `compile_task()` to an in-process runnable `TaskSpec` (`custom_<hash12>`, version = spec hash; temp dir holds scene copy + `spec.json` so `task_hash` covers the spec; not in `TASKS`), push goals, and `robocoder spec check`. **Push rig choice:** `arm_reach` has no pushable object and adding one would change its `task_hash`/version, so push goals use the existing `block_push` rig (spec goal `push`, target `[x, y, 0]`, `|x|,|y| <= 0.3`; the compiled reset re-draws the block until it starts > 0.3 m from the target). Still open: `not_touched` term, preview render, solvability probe.
   Original scope: `CustomTaskSpec` schema, catalog, one rig (`arm_reach`), reach and push, template English renderer, validation gate, unit tests. Form-built, no LLM.
3. **`HttpLlmAgent` + streaming `solve()` (M), landed 2026-12-14 (library only, no CLI/serve yet; fake-transport tests, never run against a real provider):** Anthropic/OpenAI adapter, O10 redaction and canary test, `on_event` and cancel in `solve`.
   **Update 2026-12-14 (`lane/customcli`):** custom specs are now runnable from the CLI (`robocoder run --spec`, `--task custom_<hash12>`, `eval --spec`, replay/regrade/leak-audit/leaderboard) through a spec registry in `results/custom_specs/`, and compiled tasks get a built-in-quality brief. This is the run path `serve` will call.
4. **`robocoder serve` + `#/play` run flow (M):** SSE, BYO key, cost estimate, preview/confirm, Playwright e2e against a scripted backend (no secrets in CI).
5. **NL translator (S):** structured output, repair loop, mocked round-trip tests; second rig (`so101`/`arm_2link`) and keyless demo mode.
   **Slice 5 backend + CLI design (2026-12-15, `lane/taskbuilder`; no web/ changes).** `robocoder spec draft "<goal>"` in `robocoder/specdraft.py`:
   - **Drafting.** With the API key of an HTTP provider set (`KEY_ENV` in `robocoder/specdraft.py`) (or `--offline` absent and a key present) the goal goes through `HttpLlmAgent.complete()` (same endpoint allowlist, no redirects, key redacted from errors; never in argv). The reply must be one JSON object; it is parsed only by `CustomTaskSpec.from_json` plus `validate_gate`, with at most 2 repair retries that feed the validation error back. Without a key (or `--offline`) a deterministic keyword fallback builds a spec for the two starter templates (reach, push) from direction words, an explicit `(x, y, z)` point, "within N cm/mm", and "N seconds"; it never silently substitutes for an explicit point that fails validation.
   - **Confirm gate.** The text shown is `render_english(spec)` of the *compiled* spec plus its hash, never the prompt or LLM prose. Saving needs an interactive `y` or an explicit `--yes`; with no TTY and no `--yes` nothing is written (exit 1).
   - **Save.** Exclusive create (`O_EXCL|O_NOFOLLOW`), canonical `to_json()`, then re-loaded through `load_spec_file` (the `spec check` path) before reporting success. Exit codes: 0 saved, 1 declined/unconfirmed, 2 draft or validation failed.
   - **Not in this slice:** second rig (`so101`), preview render, solvability probe, web form, `not_touched` term.
6. **Hosted hardening (M, launch gate):** container, cgroups v2, seccomp, T4 CPU-time timeouts, per-IP limits, queue, GC, kill switch; invite-only first.
7. **Later:** J/G permalinks and remix, more goal families, photos (C8), WASM replay/execution (U10).

## Slice 0 findings

Checked against `robocoder/sandbox.py`, `agents/base.py`, `loop.py` at d9d2732. Three gaps found here are fixed since: CLI agents get an environment allowlist (`dad8f19`), O10 redacts keys (`robocoder/redact.py`), and `solve()` has `on_event` and cancel.

- **Controller env scrubbing: holds.** The controller process gets a fixed env (`PATH`, `PYTHONHASHSEED`, `OPENBLAS_NUM_THREADS`, `OMP_NUM_THREADS`; `sandbox.py` ~L256). The no-bwrap fallback passes only the host `PATH`. No API key reaches the controller.
- **Agent env scrubbing: wrong for CLI agents.** `agents/base.py` (~L250) copies the whole `os.environ` and removes only `ROBOCODER_HELDOUT_SALT` and `ROBOCODER_HELDOUT_REPORTS_DIR`. Any provider key in the server's environment is inherited by a `claude`/`agy` subprocess. This supports `HttpLlmAgent` with per-request keys, and means exposing CLI agents in local mode (open question 3) needs an env allowlist first.
- **Log redaction (O10): not present for keys.** The only redaction in the code is of held-out seeds in leak-audit findings (`leakaudit.py`, `loop.py`). Nothing scrubs API keys from logs or `RunResult`; the canary-key test is still to be written.
- **`loop.solve` hooks: confirmed absent.** `solve()` has no `on_event`, cancel flag or callback; results are written at the end of each attempt. Slice 3 must add them.
- **`make_clip` seed choice: first failing seed, else seed 0** (`pick_clip_seed`; falls back to the next seed with a GIF). The seed is recorded as `AttemptRecord.clip_seed` and the viewer labels it (`clip: seed 2 (failed)`). Old runs lack `clip_seed` and always show seed 0.
- **Task registry:** tasks are Python packages under `robocoder/tasks/` exposing a `TaskSpec` of callables (`reset/observe/apply/check`). Slice 2 therefore compiles a spec in-process (`robocoder/spec.py`) rather than generating a package.

## Slice 4 design (serve + run flow)

Status: **steps 1, 3 and 4 (backend) built: serve shell + guards, run manager (`robocoder/runs.py`), SSE with `Last-Event-ID`, cancel token, canary audit; `estop` plumbed through every task and the held-out stage. Not built: step 2 (spec preview, estimate, bounded `_COMPILED`), step 5 (`#/play` run UI), clips endpoint, `/api/runs/{id}/clips`, idle-TTL cancel, `confirmed_spec_hash` (registered task ids only).** Inputs: two critiques of the slice 4 plan (Claude: `fm2/claudeC.out`, agy: `fm3/agyC.out`, on the box, not committed). Facts below were checked against the code at 4063162.

### Where the critics agree

- One Python `ThreadingHTTPServer` (`robocoder serve`) serves both `web/` and `/api/*`: one origin, no CORS headers. `web/server.mjs` stays the static dev/test server.
- Bind `127.0.0.1` only; non-loopback needs a loud explicit flag. Exact `Host` allowlist (`127.0.0.1:<port>`, `localhost:<port>`) against DNS rebinding.
- Every POST: exact `Origin`, `Content-Type: application/json`, per-process random CSRF token from `GET /api/session`. Headers `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, CSP `default-src 'self'`. Body cap (64 KiB).
- Key only in an `X-Api-Key` header on `POST /api/runs`, straight into `HttpLlmAgent`; rejected in query string or body. `log_message` overridden to log method, path (no query) and status. Errors never echo headers or raw exceptions. Browser keeps it in a JS variable or password input; never `localStorage`, URL or hash.
- Provider from the `ENDPOINTS` allowlist (`http_llm.py`), model by strict regex, no client `base_url`/`transport`/agent command. Unknown JSON keys rejected.
- Concurrency semaphore of 1 (MuJoCo/EGL contention), second start gets `429` (since W3a: 5 more starts queue, then `429`). `solve(on_event, cancel)` in one worker thread per run.
- SSE (not WebSocket): `Last-Event-ID` replay, 15 s keepalive, field whitelist, close on `run_finished`/`cancelled`. Bounded event buffer, finished-run TTL.
- Custom runs go to their own directory, never `results/index.json`. Redact SSE frames, snapshots and server-caught exceptions with `redact`/`redact_obj` (the loop already scrubs what it writes).
- Tests: no real LLM; canary-key grep over every file, SSE frame, snapshot and log line.

### Disagreements and resolution

| Topic | Claude | agy | Chosen (reason) |
|---|---|---|---|
| Spec preview/confirm | Slice 5 or later; slice 4 takes registered task ids only | In slice 4 | **In slice 4 (agy).** The slice plan above already lists "preview/confirm" under slice 4; slice 5 is the NL translator. Form-built custom specs are the only way to exercise slice 2 before then. |
| Cancel on SSE disconnect | Yes | No: only explicit cancel or idle TTL | **No (agy).** It defeats `Last-Event-ID` resume and reload recovery. Idle TTL: cancel if no client has been connected for 60 s. |
| `run_id` as the capability | Yes, id alone is enough to watch | Server mints 192-bit id plus a separate `cancel_token` | **agy.** `solve()` makes `uuid4().hex[:8]` (32 bits, `loop.py:290`); the server mints its own id and keeps the loop's as `solver_run_id`. Cancel needs the token, not just the id. |
| `--fake-transport` flag | Test-only CLI flag or guarded env var | Constructor injection from a test launcher | **agy.** No test switch in the production CLI; `serve_app(transport=...)` is a Python argument used by pytest and a tiny Playwright launcher. |
| Extra endpoints | Estimate only | Adds `/spec/preview`, `GET /runs/{id}`, `/clips/{name}` | **agy.** `attempt_finished` carries no code, diff or clip, so the UI refreshes from a redacted snapshot. |
| Static serving | Not discussed | Port the `server.mjs` allowlist; never `SimpleHTTPRequestHandler` defaults | **agy.** A default handler would expose `.git/` and `.robocoder/heldout_salt`. |
| Prompt cancel | Cooperative, show "cancelling…" | Also wire `estop` and abort the HTTP socket | **Both, in two stages.** Ship cooperative cancel with "cancelling…" first; abortable transport and `estop` plumbing are step 3 and may slip without blocking the slice. |
| Test-flag risk, SSE-as-secret | Lists them as risks | Lists omissions | Merged into the threat model below. |

### Reviewer claims checked

- **True:** `run_id` is 8 hex chars; `_COMPILED` in `spec.py` is an unbounded dict and each entry owns a temp dir; `index.html` has `<link rel="icon" href="data:,">`; `solve()` has `on_event` and `cancel`; `urllib_transport` already enforces `check_url`, no redirects, no proxies; `hide_salt_env` mutates `os.environ` (another reason for semaphore 1).
- **False:** Claude's "preview/confirm belongs to slice 5 or later" contradicts the plan (slice 4) and the roadmap above. agy's "wire `cancel` into `episode.py`'s `estop` hook" is incomplete: `run_episode(estop=...)` exists (`episode.py:60`) but `loop.py` never passes it, so `solve()` must be extended; today cancel is checked only before an attempt, after the agent call and after eval, not inside an episode.
- **Overstated:** agy's CSP point. `default-src 'self'` blocks the `data:,` favicon, which only costs a console error. Add `img-src 'self' data:` anyway so the Playwright "zero console errors" check stays meaningful.

### Threat model and mitigations

| Threat | Mitigation |
|---|---|
| DNS rebinding / cross-site POST starts a run on the user's key | Loopback bind, `Host` and `Origin` checks, CSRF token, no CORS, JSON-only POST |
| Key leak via logs, errors, SSE, snapshot, stored JSON, URL | Header-only key, quiet `log_message`, redaction on every outbound frame, canary test |
| Path traversal or secret exposure by the static handler | Allowlist `web/`, `results/`, `docs/`; reject `\`, NUL, `..`; `resolve().is_relative_to`; clips only via `/api/runs/{id}/clips/{name}` with a filename regex |
| SSRF through provider/model fields | Provider allowlist, model regex, unknown keys rejected |
| CPU/memory exhaustion | Semaphore 1, `max_attempts <= 8`, buffer and TTL caps, LRU on `_COMPILED` with temp-dir cleanup |
| Orphan runs keep spending the key | Idle-TTL cancel, explicit cancel, cancel token required |
| Custom task pollutes leaderboard | Separate `.robocoder/playground_runs/<run_id>/`; test that `results/index.json` is unchanged |
| Test seam shipping as a feature | Transport only injectable from Python, no CLI flag or env var |

### API shape

- `GET /api/session` -> `{csrf, tasks, providers, active_run_id}`; `play.js` feature-detects it (404 keeps read-only mode).
- `POST /api/spec/preview` `{spec}` -> `{spec_hash, english, unverified, preview_url}` via `CustomTaskSpec.from_json`, `validate_gate`, `render_english`; the initial-state PNG is new work (slice 2 left the preview render open).
- `POST /api/estimate` -> `{est_usd_low, est_usd_high, basis}`, `null` when pricing is unknown.
- `POST /api/runs` (`X-Api-Key`, `X-CSRF-Token`) `{task_id | spec, confirmed_spec_hash, provider, model, max_attempts}` -> `202 {run_id, cancel_token}`. A custom spec runs only if its hash equals `confirmed_spec_hash`.
- `GET /api/runs/{id}` -> redacted snapshot (status, attempts with code, diff, failure reasons, clip URLs); `GET /api/runs/{id}/events` -> SSE; `GET /api/runs/{id}/clips/{name}`; `POST /api/runs/{id}/cancel` (`X-Cancel-Token`) -> `204`.

### UX of the run pane

1. **Configure:** pick a registered task or fill the spec form; masked key input (`autocomplete="off"`, Clear button). **Preview** shows the initial render, the generated English check, an "unverified" tag for custom specs and the cost range or "unknown"; **Confirm** is required before **Run**.
2. **Live:** header shows phase (`calling model`, `evaluating`, `cancelling…`), attempt `k/N`, elapsed, tokens/cost, **Stop**. On `attempt_finished` the UI fetches the snapshot to fill the code diff, failure reason and clip (reusing `diffView`, `clipEl`, `failureP`); show the `clip_seed` label.
3. **Errors:** separate inline banners that keep the spec: 401/403 bad key, `agent_limit` quota, model timeout, server 429 "another run active", SSE drop "reconnecting…".
4. **Reload:** `{run_id, cancel_token}` (never the key) in `sessionStorage`; reload refetches the snapshot and resumes SSE.

### Test strategy

- **pytest, in-process server with injected fake transport (no LLM, no network):** Host/Origin/CSRF/body-cap rejections, bind address, traversal matrix (including `.robocoder/heldout_salt`), unknown-key and query-key rejection, 429, cancel mid-call and mid-eval, SSE order and `Last-Event-ID` replay, TTL and `_COMPILED` eviction, `index.json` untouched.
- **Canary-key test:** run with canary `sk-ant-CANARY...` through the fake transport (including a transport that echoes the key in an error), then grep every file under the run dir, every SSE frame, snapshots, error bodies and captured log output.
- **Playwright:** a launcher starts the server on an ephemeral port with the fake transport or `ScriptedAgent`: preview/confirm, live attempts, pass and clip, cancel, reload resume, bad-origin fetch fails, key absent from storage/URL/DOM, zero console errors. `playground.spec.mjs` still passes against static `server.mjs`.

### Build plan

1. **Server shell and guards (DONE):** `robocoder serve`, static allowlist, Host/Origin/CSRF/CSP/body cap, `/api/session`. Tests first: security and traversal suite.
2. **Spec preview and estimate:** `/api/spec/preview` with the initial PNG, bounded `_COMPILED`, `/api/estimate`. Tests: schema, gate, pricing cases.
3. **Run manager and cancel:** `POST /api/runs`, snapshot, clips, cancel with token, semaphore, isolated run dir, idle TTL; stretch: `estop` plumbing in `solve()` and abortable transport.
4. **SSE and canary audit:** `/events` with whitelist, replay, keepalive; canary suite over all sinks.
5. **`#/play` run UI:** feature detect, preview/confirm, key input, live updates, reload resume, banners. Playwright e2e plus read-only regression.
6. **Docs and isolation:** update slice 4 status here, confirm custom runs never touch `results/index.json`.

## Risks

- Impossible or trivial generated tasks pollute scores. Mitigation: schema bounds, zero-action-must-fail, "unverified" label, separate "community" namespace.
- Misunderstood goal. Mitigation: confirm gate with a check described from the compiled spec.
- Cost surprise. Estimate from real per-attempt token figures; say so when unknown.
- Hosted abuse (mining, scanning, prompt injection via goal text). Mitigation: no network for controller workers, caps, rate limits.
- Key leakage and user distrust of pasting keys. Canary test, provider allowlist, demo mode.
- CPU/EGL saturation causes false timeouts. Bounded queue, 2-3 seeds default, land T4 before hosting.
- Determinism between server and any future WASM build. Pin versions and label the engine.

## Open questions

1. Is a hosted playground in v1, or are local `robocoder serve`, an HF Space viewer, or a one-line Docker/`uvx` command enough for "zero-install"?
2. Free tier (host key, abuse control, budget cap) or BYO only? Current choice: BYO only.
3. Should localhost mode also expose `claude`/`agy` CLI agents next to `HttpLlmAgent`?
4. Should D6 stay builder-only so existing benchmark `task_hash` values do not churn, or be adopted for hand-written tasks too?
5. Persistence for permalinks/remix: retention, deletion, privacy.
6. First spec grammar: which robots and goal families give the best day-one result?
7. Does a reference solution or probe exist for generated tasks, or is "unverified" the best we can do?
