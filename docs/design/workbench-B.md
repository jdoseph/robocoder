# robocoder Workbench (version B) — implementation handoff

Dec 15, 2026 · @jdoseph

## Summary

Build two screens for the robocoder web viewer, Run and Leaderboard, in the Workbench style (version B). Both replace the current pages in `web/` and must fit a 1440×900 window with no page scroll.

- **Design source:** the canvas [robocoder mockups](https://claude.ai/artifact/5LcyTepycsbbJEaYQokA9f), artboards “B: Workbench — Run” (`B_Home.dc.html`) and “B: Workbench — Leaderboard” (`B_Episode.dc.html`). The canvas is the visual reference; this doc is the spec.
- **Repo:** [jdoseph/robocoder](https://github.com/jdoseph/robocoder). Current frontend lives in `web/` (`index.html`, `app.js`, `workbench.js`, `style.css`) and is documented in `docs/FRONTEND.md`.
- **In scope:** the shared shell, the Run screen, the Leaderboard screen, their live and empty states, and wiring to existing data.
- **Not in scope:** directions A and C on the canvas, the Playground screen, the phone layout, and any change to scoring or the harness.

The Run screen's sample content (attempt summary, seed 3 failure, scores) is illustrative. Every number on the Leaderboard mockup comes from the current `LEADERBOARD.md`.

## Design tokens

Use these exact values as CSS custom properties. Safety yellow is the only accent; green and orange mean pass and fail and are never decorative.

| Token | Value | Use |
| --- | --- | --- |
| `--bg` | #F1F2EF | Page background behind the cards |
| `--surface` | #FFFFFF | Cards, selected nav tab, secondary buttons |
| `--ink` | #1C1D1A | Primary text, focus ring, selected outlines |
| `--ink-2` | #3B3D37 | Body copy inside cards |
| `--muted` | #5C5E57 | Secondary text, inactive nav |
| `--faint` | #6A6C64 | Empty values (“Not recorded”, “—”) |
| `--line` | #E6E7E2 | Dividers and table rules |
| `--control-border` | #CFD1CA | 1.5 px border on secondary buttons |
| `--accent` | #F2B705 | Primary buttons, play button, live dot. Text on it is `--ink` |
| `--accent-hover` | #F5C431 | Primary button hover |
| `--accent-tint` | #FBEFC4 | Running attempt tile, “Not ranked yet” band |
| `--accent-tint-2` | #FFFBEB | Selected table row |
| `--pass` | #2F7D4F | Pass icons and pass text |
| `--pass-tint` / `--pass-ink` | #DCEBDF / #1F5A37 | Solved squares in the By task grid |
| `--fail` | #B5430F | Fail icons |
| `--fail-tint` / `--fail-ink` | #F8E6DC / #8E340B | Failed attempt tiles, failure callout, failed squares |
| `--sim-bg` / `--sim-grid` | #E9EAE5 / #DCDDD6 | Simulator background and 40 px grid |

**Type.** [Atkinson Hyperlegible Next](https://fonts.google.com/specimen/Atkinson+Hyperlegible+Next) (400, 500, 700) for all UI text. [Atkinson Hyperlegible Mono](https://fonts.google.com/specimen/Atkinson+Hyperlegible+Mono) (400, 500) only for code and identifiers: task names, agent names, failure lines, file names. Turn on `font-variant-numeric: tabular-nums` at the root.

| Role | Size / weight | Where |
| --- | --- | --- |
| Page title | 28 / 700 | “Leaderboard” |
| Run title | 22 / 500 mono | Task name on the Run card |
| Section heading | 17–18 / 700 | “Attempt 4 passed 2 of 3 seeds”, “Agents”, “By task” |
| Body | 15 / 400, line-height 1.45 | Default |
| Small | 14 / 400 | Secondary lines, legends |
| Big stat | 44 / 700, line-height 1 | Selected agent’s pass rate |

**Shape and depth.** Cards: radius 14, shadow `0 1px 2px rgba(28,29,26,.06)`, no border. Buttons and tiles: radius 8. Callouts: radius 10. Gaps between cards 12 px; card padding 24 px (Run) or 28×32 px (Leaderboard main).

**Motion.** Buttons press to `scale(.97)` over 140 ms `cubic-bezier(.2,.8,.2,1)`. The live dot pulses opacity over 1.6 s. Nothing else animates. Under `prefers-reduced-motion: reduce`, turn both off.

## Shared shell

Both screens use one shell: a 60 px header, then a row of white cards on the grey background that fills the rest of the window. The page itself never scrolls.

- **Root:** `height: 100vh; min-height: 860px; display: flex; flex-direction: column`. Below 860 px tall, let the page scroll rather than squash.
- **Header (60 px, no card):** logo mark and “robocoder” (18 / 700) on the left. Then a nav with Runs, Leaderboard and Tasks; the current tab gets a white pill with the card shadow and `aria-current="page"`, the others are `--muted`. On the right, one primary button, “New run”, which opens the new-run flow.
- **Body:** `display: flex; gap: 12px; padding: 0 12px 12px`. Cards fill the height (`min-height: 0` on flex children so inner regions can scroll).
- **Overflow rule:** content that can grow (the run list, a long table) scrolls inside its own card. The window never scrolls at 1440×900 or larger.
- **Narrower than 1200 px:** the Run screen’s run list collapses to an icon rail or a drawer, and the Leaderboard side panel moves under the main card. Exact breakpoint behaviour is an open question below.

*Diagram: Both screens fit one window: a header, then a row of cards (screen layouts at 1440×900 · not to scale)*

The simulator is the one large surface on the Run screen; everything else stays narrow and fixed so the clip gets the room.

## Run screen

The Run screen answers one question: what is this run doing, and why did the last attempt fail? It has three regions left to right: the run list (248 px), the run card (440 px), and the simulator (fills the rest).

### Run list (no card, 248 px)

- One row per run, newest first, at most 4–6 visible, then an “All runs” link pinned to the bottom. The list scrolls inside itself if it grows.
- Each row: a status mark, the task name (mono, 500), and one line of `--muted` 14 px text: “\<agent>, \<state>”.
- Status marks: running = 9 px yellow dot with a 2 px ink ring, pulsing; solved = green check; failed = orange ×. Each mark has an accessible name (“Solved”, “Failed”).
- State text: “attempt 5 of 5” (running), “solved in 2”, “failed”.
- The selected run is a white pill with the card shadow and `aria-current="true"`. Rows are links, so the URL holds the selected run.

### Run card (440 px)

Top to bottom, with 20 px between blocks:

1. **Title:** the task name (22 / 500 mono) and one line under it: “\<agent> (\<model>) is on its last attempt.”, or “solved the task on attempt N.”, or “ran out of attempts.”
2. **Attempt strip:** one tile per allowed attempt (`max_attempts`), in a 5-column grid. Failed = fail tint and fail ink; passed = pass tint; running = accent tint; not started = outline only. The attempt being shown gets a 2 px ink border and `aria-current="step"`. Tiles are links; each has an accessible name like “Attempt 4, failed, showing”.
3. **Attempt result:** a heading such as “Attempt 4 passed 2 of 3 seeds”, then one or two sentences on what the agent changed and what happened (see open questions), then the **failure callout** (fail tint, radius 10): “Seed 3 failed at 12.46 s” in 700 fail ink, and the failure line in mono beneath it.
4. **Two secondary buttons:** “View code changes” and “Read feedback”. Each opens a panel over the simulator area (not a modal) with the diff or the feedback text and a close button.
5. **Live status, pinned to the bottom** above a divider: pulsing dot, “Attempt 5 is running.” in 700, the current step in `--muted`, and a “Stop” button. Announce changes with `role="status"`. Hide this block when the run is finished.

Passed attempts show no failure callout; the heading reads “Attempt N passed all 3 seeds” and, when held-out results exist, a pass-tint line “Passed 10 of 10 held-out seeds”.

### Simulator (fills the rest)

- The clip or render fills the card above a 72 px control bar, letterboxed on `--sim-bg` with the 40 px grid. Use the attempt’s `clip` video; draw nothing over it except optional guide overlays.
- **Guide overlay (task-specific, optional for v1):** the allowed band and the measured value at the failure moment, as in the mockup (“allowed ±0.2” in pass green, “0.31 rad” in fail ink).
- **Control bar:** a 44 px round yellow play/pause button (the play triangle nudged 1 px right), a time scrubber (`accent-color: --ink`), “12.46 of 14 s”, and one button per visible seed (44×36 min). Seed buttons use pass or fail colour for their number, and the selected seed gets a 2 px ink border with `aria-pressed="true"`.
- Opening a run on a failed attempt jumps the scrubber to the failure time on the failing seed.

### States

| State | What changes |
| --- | --- |
| Running, agent working | Live block shows “The agent is writing the controller…”; the newest tile is accent tint |
| Running, evaluating | Live block shows “Running 3 seeds in the sandbox…” |
| Solved | No live block. Title line says it solved; last tile is pass tint |
| Out of attempts | No live block. Title line says it ran out; offer “Start a new run” as the only primary action |
| Agent error or usage limit | Callout uses fail tint with the error text and “Resume run”; this is not a controller failure |
| No clip | Simulator shows “No video for this attempt. Rendering needs EGL (`MUJOCO_GL=egl`).” centred, plus the metrics |
| No runs yet | Run list and card replaced by one card: “No runs yet.” and the “New run” button |

## Leaderboard screen

The Leaderboard shows which agents solve which tasks, and says plainly that nothing is ranked until the integrity gate passes. It has two cards: the main card (fills the width) and the selected-agent panel (340 px).

### Main card, top to bottom (28 px between blocks)

1. **Title row:** “Leaderboard” (28 / 700), the line “Which agents can write controllers that work, including on seeds they never saw.”, and a secondary “Download results” button on the right (downloads `results/index.json`).
2. **Gate band** (accent tint, radius 10): heading “Not ranked yet”, the line “Rankings start when all 6 integrity checks pass. N pass so far.”, a six-segment meter (28×10 segments, ink = passed, white with an inset outline = not yet, `role="img"` with label “N of 6 checks passing”), and a “See what’s missing” disclosure that expands the six conditions in place with their details. When all six pass, the band is removed and the tables show ranks.
3. **Agents table**, seven columns: Agent (mono), Solved (“3 of 3”), Pass rate, Avg attempts, Median time (“4m 32s”), Cost per solve, Held-out. Rows are selectable; the selected row has `--accent-tint-2` across all cells and `aria-selected="true"`, and drives the side panel. No side bar or left-border highlight on the row. Missing cost reads “Not recorded”; missing numbers read “—” in `--faint`.
4. **By task grid:** rows = agents, columns = tasks that have at least one run (task names in mono 13 px, truncate with ellipsis and full name in a tooltip). Each cell is a 44 px tall square: solved = pass tint with the attempt count in 700 pass ink; failed = fail tint with a × icon; not run = a 1.5 px inset outline, no fill. Solved and failed squares are links to that run on the Run screen; each has an accessible name like “claude, arm\_reach: solved in 2 attempts”. A legend under the grid explains the three square types.

### Selected-agent panel (340 px)

- Agent name (22 / 500 mono) and its adapter (“Claude Code, built-in adapter”).
- Pass rate as the big stat, then one sentence that turns the Wilson 95% interval into words: “With this few trials the true rate could be anywhere from 34% to 100%.”
- Cost per solve and tokens per solve.
- Its runs as rows (status mark, task name, attempts), each a link to the Run screen.
- One primary button pinned to the bottom: “Run \<agent> on more tasks”, which opens the new-run flow with that agent preselected.

### States

| State | What changes |
| --- | --- |
| Gate not met | Band shown; no rank numbers anywhere |
| Gate met | Band removed; Agents table gains a rank column and sorts by pooled pass rate, as `robocoder/leaderboard.py` does |
| Runs graded under older task rules | A one-line note under the By task grid: “N runs were graded under older task rules.” with a “Regrade” button |
| No results | Main card shows “No results yet.” and “Start a run”; side panel hidden |
| Many tasks (more than fit) | The By task grid scrolls horizontally inside the card; the Agent column stays fixed |

## Data sources

Everything both screens need already exists in `results/index.json`, `gate.json` and the `robocoder serve` API. Keep the current rules in `docs/FRONTEND.md`: same-origin URLs only, text inserted as text nodes, and malformed data shown as an error message.

### Saved runs (`results/index.json`, an array of runs)

| UI element | Field |
| --- | --- |
| Run list row, run title | `task`, `agent`, `model`, `solved`, `attempts_used` |
| Attempt tiles | `attempts[].attempt`, `attempts[].passed`; tile count from the run’s max attempts (`run_started.max_attempts` when live) |
| Failure callout | `attempts[].message`, e.g. “seed 0: pole angle reached 0.37 rad at t=0.42 s (limit 0.35)”. Split the seed prefix into the heading and show the rest in mono |
| Failure kind | `attempts[].failure_reasons`, e.g. `pole_fell`, `timeout`, `torso_pitch` |
| View code changes | `attempts[].diff_from_previous`; full file in `controller_code` |
| Simulator clip | `attempts[].clip`, `clip_seed`, `clip_seed_passed` |
| Held-out line | `attempts[].heldout_passed`, `heldout_pass_rate`; run-level `heldout_mode` (`public-dev` vs salted) |
| Partial credit, tokens, cost | `attempts[].score`, `input_tokens`, `output_tokens`, `cost_usd` |
| Run time | `total_wall_seconds`, rounded to whole seconds before formatting |

### Leaderboard

Reuse the existing browser-side calculations in `web/app.js`, which mirror `robocoder/leaderboard.py`: best run per agent and task, pooled pass rate with the Wilson 95% interval, `perSolve` for cost and tokens per solve, and `gate()` for the six conditions. Audit and verify status come from `gate.json` next to the data file. Do not recompute these in a new way.

### Live runs (`robocoder serve`)

- Start: `POST /api/runs`. Stream: `GET /api/runs/<id>/events` (server-sent events). Stop: `POST /api/runs/<id>/cancel`. Session: `/api/session`.
- Event types and their fields come from `EVENT_FIELDS` in `robocoder/runs.py`: `run_started` (task, agent, model, max\_attempts), `attempt_started`, `agent_done` (seconds, tokens, cost), `eval_done` (passed, seconds, seeds), `attempt_finished` (passed, score, error, message), `cancelled`, `run_finished` (solved, attempts\_used, stopped\_reason).
- Live block copy follows the events: after `attempt_started` show “The agent is writing the controller…”, after `agent_done` show “Running seeds in the sandbox…”, on `attempt_finished` update the tile and the result block.
- The “Stop” button calls cancel and changes to “Stopping…” until `cancelled` or `run_finished` arrives.

## Accessibility and interaction

These are requirements, not polish. The existing Playwright suite in `web/tests/` should gain checks for the first four.

- **Keyboard:** every control is a real `<button>` or `<a href>`, reachable by Tab in reading order. Focus shows a 3 px `--ink` outline with 2 px offset (`:focus-visible` only). Left and right arrows move between attempts, as the current viewer does.
- **Colour is never the only signal:** every pass or fail state also has an icon or a word, and an accessible name.
- **Contrast:** text meets 4.5:1 on its background, including `--muted` on white and fail ink on fail tint. Recheck any token you change.
- **Live updates:** the live block is `role="status"`; attempt results announce once when `attempt_finished` arrives.
- **Targets:** at least 44×44 px for the play button and back links; seed buttons at least 44×36.
- **Hover** styles only under `@media (hover: hover)`. Buttons get the press scale; nothing else moves.
- **URLs hold state:** selected run, attempt, seed, and selected agent are in the URL so links can be shared and Back works.
- **Copy:** sentence case, plain verbs, labels that name the action (“View code changes”, “Stop”, “Run claude on more tasks”). Errors say what happened and what to do next.
- **Security, unchanged from today:** no inline script or style under `robocoder serve`’s strict CSP, same-origin data URLs only, all text via text nodes. The mockups use inline styles for speed; production moves them to `style.css`.

## Open questions

These need a decision before or during the build. Each names what the mockup assumed.

- [x] **Attempt summary sentence.** The mockup shows “The agent tightened the balance switch and added a rail guard.” No saved field holds this. Options: omit it, show the diff stats only (“+9 −4 in controller.py”), or ask the agent for a one-line summary and store it on the attempt.
- [x] **Per-seed results.** The attempt strip and seed buttons need pass or fail for every visible seed. `eval_done` carries `seeds` live, but saved attempts only keep the first failure in `message`. Confirm whether to save per-seed results to `index.json`.
- [x] **Read feedback.** `FEEDBACK.md` is not in `index.json` today. Either save it per attempt or drop the button for saved runs.
- [x] **Guide overlays.** The allowed-band overlay on the simulator needs per-task geometry. Ship v1 without it, or add it for `cartpole_balance` and `cartpole_swingup` first?
- [x] **Narrow windows.** Pick the breakpoint and behaviour below 1200 px wide (run list as a rail or a drawer; Leaderboard panel below or as a drawer).
- [x] **New run flow.** “New run” and “Run \<agent> on more tasks” need a destination. Today that is the read-only Playground preview. Decide whether v1 links there or opens a small form that calls `POST /api/runs`.

## Decisions (built)

- **Attempt summary:** diff stats only, e.g. “+9 -4 in controller.py”. No stored summary sentence.
- **Per-seed results:** saved per attempt in `index.json` as `attempts[].seeds` (`seed`, `passed`, `failure_reason`, `sim_time`; visible seeds only). Additive; no scoring change.
- **Read feedback:** the FEEDBACK text is saved at `feedback/<run_id>_a<n>.md` under the results dir and its path is `attempts[].feedback`. The button is hidden when the field is absent.
- **Guide overlays:** v1 ships without.
- **Narrow windows:** below 1200 px the run list becomes a drawer (`#drawer-toggle`) and the Leaderboard side panel drops below the table.
- **New run:** under `robocoder serve`, a small form calls `POST /api/runs` (session-only key in `X-Api-Key`, never stored; SSE live attempt tiles; Stop calls cancel). Without a server it links to the Playground preview.

**Out of scope:** directions A and C, the phone layout, the Playground and custom-task builder, any change to scoring, ranking, or the integrity gate.
