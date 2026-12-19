# Launch post draft

Status: draft for Joseph. Not posted anywhere. Written 2026-12-19 against the repo at that date.

How to read it: every sentence about the verified public round carries **[after verified round]**. Do not publish those sentences until the round has run, `robocoder verify` passes on every published row from a fresh clone, and the numbers are filled in. Anything in `{braces}` is a placeholder for a number that does not exist yet.

## Where things stand today (check before posting)

| item | state in the repo now | source |
|---|---|---|
| Leaderboard label | PREVIEW | `LEADERBOARD.md`, README gate block |
| Published rows | 10 results, all from 2026-12-13 (agy 3, claude 2, scripted 5) | `results/*.json` |
| Seeds on those rows | public-dev, so anyone can reproduce them, and they prove little about held-out skill | gate: "10 of 10 results used public-dev seeds" |
| Hash chain and provenance on those rows | none | gate: "10 of 10 rows lack provenance or a hash chain" |
| k per agent and task | below 5 everywhere | gate: "10 of 10 agent x task pairs have fewer than 5" |
| Ranking | empty, no row is ranking-eligible | `LEADERBOARD.md` |
| `robocoder verify` | implemented (`robocoder/verify.py`: chain, provenance, replay of the stored controller on its stored seeds) but not yet run over a published row | `docs/QA.md`, README gate block |
| Round script | exists (`scripts/run_round.sh`, `docs/ROUND.md`) | repo |
| Verified public round (claude + gemini, k=5, salted seeds) | not run, not published | none |
| `runs.csv` ledger | not in the repo | none |
| Gemini | a ready adapter config exists in `agents/`, tested only against fake CLIs | README |

Wording to avoid until the round is done: "verified leaderboard", "ranked", "claude beats gemini", "reproducible by anyone" (salted held-out seeds need the salt holder, see `docs/QA.md`).

## The line

> The only AI robotics leaderboard where every score comes with a proof you can re-run.

Two cautions on this line:

- It is a claim about other leaderboards. "Only" is not something this repo shows; `docs/COMPETITORS.md` is the place to check it before publishing, and if there is any doubt, change "the only" to "a".
- It is true only once the verified round is out. Today it describes the design, not the board. **[after verified round]**

## Draft post

### A leaderboard where the score comes with a proof

An AI writes the code that drives a robot. robocoder runs that code in the MuJoCo physics simulator, shows the AI what happened, and lets it fix the code and try again. Then it records how that went.

Most leaderboards give you a number. We want to give you a number and a way to check it. Each row in the robocoder leaderboard is meant to ship with:

- the controller code the agent wrote, for every attempt;
- the seeds it ran on and a hash of each run's actions and trajectory;
- the model, CLI version and attempt budget;
- a hash chain over all of it.

`robocoder verify <row>` re-checks the chain, then re-runs the stored controller on the stored seeds and compares pass/fail and hashes with what was recorded. If anything differs, it says MISMATCH and exits non-zero.

That machinery is in the repo today. The published leaderboard does not use it yet.

### What is published right now

The board is labelled PREVIEW, and the label lists what is missing. The 10 rows on it are from 2026-12-13, before the hash chain existed. They use public-dev held-out seeds, record no hash chain, and have fewer than 5 trials per agent and task. None of them is ranking-eligible, so the ranking is empty. They are there as an early look, not as results to cite.

### What we are about to publish

A public round, run once and in the open: **[after verified round]**

- agents: claude and gemini, through the same CLI adapter layer, same tasks, same attempt budget;
- k=5 trials per agent and task;
- held-out seeds drawn from a secret salt for the round, so the agent never sees them and nobody can tune to them;
- every row sealed with provenance and a hash chain;
- `robocoder verify` run on every row from a fresh clone, with the output published;
- a `runs.csv` ledger listing every run in the round, including failures and incomplete runs, so nothing is dropped quietly.

Results: {claude: x of y tasks solved, gemini: x of y tasks solved} **[after verified round]**

### What "proof you can re-run" does and does not mean

Be exact about this in the post, because it is where the claim can be over-read.

- Visible seeds: anyone can re-run them. Clone the repo, run `robocoder verify results/<row>.json`, and get VERIFIED or MISMATCH. **[after verified round]** for the published rows.
- Held-out seeds: these come from a private salt, so a third party cannot replay them without it. A third party can check the chain and the visible half. The salt holder can check the rest. The salt can be published after the round closes so the held-out half is re-runnable too. That is a decision for Joseph, not something the repo does today.
- The hash chain is tamper-evident, not a signature. The seals are plain sha256, so someone who rewrites a row and recomputes every hash gets a chain that passes; the replay and the cross-checks against the stored bundle are what catch that, and `docs/QA.md` lists the gaps that remain (for example, nothing replays cost, token counts or wall time, and an unsolved row's score is only checked against its last attempt).
- Scores are for the harness as written: these tasks, this sandbox, this attempt budget. They say how well an agent does the loop robocoder runs. They do not measure robotics in general, and they are simulation only.

### How it works, briefly

1. Pick a task. There are ten, from `cartpole_balance` (easy) to `acrobot_swingup` (expert).
2. A coding agent gets the brief and writes `controller.py`.
3. The controller runs in a bubblewrap jail with no network and no view of the simulator state, and static and runtime anti-cheat checks run on it.
4. The agent gets a report: pass or fail per seed, a one-line failure reason, metrics, and rendered frames.
5. After a pass on the visible seeds, the controller is checked on held-out seeds the agent never sees.
6. The run is saved as JSON with its replay bundle.

### Try it

```
git clone https://github.com/jdoseph/robocoder
cd robocoder
robocoder list
robocoder verify results/<row>.json
```

(Use the setup steps in the README for the Python environment. `verify` on the current Dec 13 rows is not meaningful: they have no chain.) **[after verified round]** for the verify line to be a useful example.

### Known limits (keep this section in the post)

- Simulation only. Nothing here touches a real robot.
- Small task set and small k. Five trials per pair is the minimum we accept, not a strong sample.
- The grader audit passes on 21 of 21 audit controllers, which shows the graders accept known-good and reject known-bad controllers. It does not show the tasks are well chosen.
- Agents run through their own CLIs, so results depend on the CLI version and model setting, which is why they are recorded per row.
- Anti-cheat and the jail raise the cost of cheating; `docs/QA.md` lists the bugs found and fixed, and the ones still open.

## Short versions

Headline options:

- "A robotics leaderboard where every score has a proof you can re-run" **[after verified round]**
- "robocoder: AI writes robot code, and the score ships with its receipts" **[after verified round]**

One-liner for a thread opener (works today, says nothing about the future round):

> robocoder lets an AI write robot controller code, run it in MuJoCo, read the failure report and retry. The repo includes a command that re-runs a stored result and checks it against its hash chain. Our public board is still a PREVIEW; a verified round is next.

## Before posting: checklist

1. Run `scripts/run_round.sh` for claude and for gemini with k=5 and a fresh `ROUND_ID`. Confirm exit code 0 for both.
2. Confirm the README gate block no longer says PREVIEW and every condition is met. If it still says PREVIEW, the post must say so.
3. From a fresh clone, run `robocoder verify` on every published row and save the output.
4. Add or generate the `runs.csv` ledger and link it. It does not exist yet.
5. Fill in the `{braces}` and delete every **[after verified round]** tag.
6. Check "the only" against `docs/COMPETITORS.md`.
7. Decide whether to publish the round's salt after it closes.
