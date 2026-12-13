"""Leaderboard aggregation and rendering.

Metric definitions (shared with web/app.js):
- Agent label: ``agent`` when ``model`` is empty, None, or ``"default"``;
  otherwise ``"{agent} ({model})"``.
- Complete trials per (agent, task): runs that are not incomplete (incomplete
  runs have ``stopped_reason`` set and ``solved`` False, e.g. ``agent_limit`` or
  ``agent_error``). Incomplete runs are excluded from solve-rate, attempt, wall,
  and held-out denominators; a task with only incomplete runs is excluded from
  the task denominator and shown as ``incomplete (<stopped_reason>)`` in the
  per-task matrix.
- Best run per (agent, task): used only to pick the representative run for
  per-cell detail and links (never for headline ranking). Solved beats
  completed-unsolved beats incomplete; ties break by fewer ``attempts_used``,
  shorter ``total_wall_seconds``, then smaller ``run_id``.
- Trials solved / complete: total solved complete trials over total complete
  trials across all tasks for the agent.
- Pass rate (headline): for each task with at least one complete trial, the
  fraction of complete trials solved (``k / n``); averaged equally across those
  tasks, rounded half-up to a whole percentage, or ``"-"`` when no task has a
  complete trial.
- Mean attempts to solve: arithmetic mean of ``attempts_used`` over all solved
  complete trials (1 decimal place, half-up), or ``"-"`` if no trial was solved.
- Median wall time: median of finite ``total_wall_seconds`` over all complete
  trials (rounded half-up to whole seconds, formatted as ``XmYYs`` or ``Xs``),
  or ``"-"``.
- Tokens: sum of ``(input_tokens or 0) + (output_tokens or 0)`` across all
  attempts and agent errors of all runs for the agent where either count is
  present, or ``"-"``.
- Cost: sum of finite ``cost_usd`` across all attempts and agent errors of all
  runs for the agent (2 decimal places, half-up), or ``"-"``.
- Held-out pass rate: per-task mean of finite ``heldout_pass_rate`` over
  complete trials, averaged equally across tasks with at least one finite
  ``heldout_pass_rate`` (whole percentage, half-up), or ``"-"``.
- Per-task matrix cell: ``"-"`` if no runs; ``"incomplete (<stopped_reason>)"``
  if only incomplete runs; for 1 complete trial, ``"✓ <att> att, <dur>"`` or
  ``"✗ <att> att"``; for ``n >= 2`` complete trials with ``k`` solved,
  ``"✓ k/n (<att> att, <dur>)"`` when ``k == n``, ``"✗ 0/n (<att> att)"`` when
  ``k == 0``, or ``"k/n (<pct>%, best <att> att, <dur>)"`` when ``0 < k < n``.
- Trials table (per ``(agent label, task)`` group of complete trials): ``trials`` = n;
  ``pass@1 (95% CI)`` = ``"<c/n pct> [<lo>, <hi>]"`` with the Wilson 95% interval
  (``robocoder.stats``); ``pass^k`` = ``C(c,k)/C(n,k)`` as a whole percentage, where ``k`` is the
  largest n of any group on the board, or ``"-"`` when the group has fewer than ``k`` trials.
  Rows sort by ascending label then task. Groups with only incomplete runs are omitted.
- Ordering: overall rows by descending headline pass rate (agents with no
  complete trials last) then ascending agent label; per-task matrix rows by
  ascending agent label and columns by ascending task name.
"""

from __future__ import annotations

import html
import math
import statistics
import warnings
from collections import defaultdict
from dataclasses import asdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from robocoder.stats import pass_at_1, pass_hat_k, wilson_interval
from robocoder.tasks import TASKS
from robocoder.taskversion import task_hash
from robocoder.types import RunResult, to_strict_json

INDEX_NAME = "index.json"
Table = tuple[list[str], list[list[str]]]


def _round_half_up(value: float, places: int = 0) -> Decimal:
    return Decimal(value).quantize(Decimal(10) ** -places, rounding=ROUND_HALF_UP)


def fmt_fixed(value: float, places: int) -> str:
    return f"{_round_half_up(value, places):.{places}f}"


def fmt_pct(ratio: float) -> str:
    # Snap to 6 decimals first so float noise from different summation orders (Python vs
    # web/app.js) cannot push an exact .5 tie to different sides (issue #6).
    return f"{int(_round_half_up(round(ratio * 100, 6), 0))}%"


def load_results(results_dir: Path) -> list[RunResult]:
    if not results_dir.exists():
        return []
    runs: list[RunResult] = []
    for p in sorted(results_dir.glob("*.json")):
        if p.name == INDEX_NAME:
            continue
        try:
            runs.append(RunResult.from_json(p.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError) as exc:
            warnings.warn(f"skipping invalid result file {p}: {exc}", stacklevel=2)
    return sorted(runs, key=lambda r: (r.started_at, r.run_id))


def label(run: RunResult) -> str:
    return run.agent if not run.model or run.model == "default" else f"{run.agent} ({run.model})"


def fmt_duration(seconds: float | None) -> str:
    if seconds is None or not math.isfinite(seconds):
        return "-"
    s = int(_round_half_up(seconds, 0))
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


def is_incomplete(run: RunResult) -> bool:
    return bool(run.stopped_reason) and not run.solved


def best_run(runs: list[RunResult]) -> RunResult:
    """Solved beats completed-unsolved beats incomplete; then fewer attempts, less time."""
    return min(
        runs,
        key=lambda r: (
            not r.solved,
            is_incomplete(r),
            r.attempts_used,
            r.total_wall_seconds if r.total_wall_seconds is not None and math.isfinite(r.total_wall_seconds) else math.inf,
            r.run_id,
        ),
    )


def tokens_and_cost(runs: list[RunResult]) -> tuple[str, str]:
    records = [rec for r in runs for rec in (*r.attempts, *r.agent_errors)]
    tokens = [
        (a.input_tokens or 0) + (a.output_tokens or 0)
        for a in records
        if a.input_tokens is not None or a.output_tokens is not None
    ]
    costs = [a.cost_usd for a in records if a.cost_usd is not None and math.isfinite(a.cost_usd)]
    return (f"{sum(tokens):,}" if tokens else "-", f"${fmt_fixed(sum(costs), 2)}" if costs else "-")


def _format_cell(runs: list[RunResult]) -> str:
    complete = [r for r in runs if not is_incomplete(r)]
    if not complete:
        b = best_run(runs)
        return f"incomplete ({b.stopped_reason})"
    n = len(complete)
    k = sum(1 for r in complete if r.solved)
    b = best_run(complete)
    if n == 1:
        if b.solved:
            return f"✓ {b.attempts_used} att, {fmt_duration(b.total_wall_seconds)}"
        return f"✗ {b.attempts_used} att"
    if k == n:
        return f"✓ {k}/{n} ({b.attempts_used} att, {fmt_duration(b.total_wall_seconds)})"
    if k == 0:
        return f"✗ 0/{n} ({b.attempts_used} att)"
    return f"{k}/{n} ({fmt_pct(k / n)}, best {b.attempts_used} att, {fmt_duration(b.total_wall_seconds)})"


def tables(runs: list[RunResult]) -> tuple[Table, Table]:
    groups: dict[str, dict[str, list[RunResult]]] = defaultdict(lambda: defaultdict(list))
    for r in runs:
        groups[label(r)][r.task].append(r)
    task_names = sorted({r.task for r in runs})

    overall = []
    for name, by_task in groups.items():
        complete_by_task = [
            complete
            for task in task_names
            if task in by_task and (complete := [r for r in by_task[task] if not is_incomplete(r)])
        ]
        all_complete = [r for complete in complete_by_task for r in complete]
        all_solved = [r for r in all_complete if r.solved]
        task_rates = [sum(1 for r in complete if r.solved) / len(complete) for complete in complete_by_task]
        rate = statistics.mean(task_rates) if task_rates else -1.0
        tokens, cost = tokens_and_cost([r for rs in by_task.values() for r in rs])
        walls = [
            r.total_wall_seconds
            for r in all_complete
            if r.total_wall_seconds is not None and math.isfinite(r.total_wall_seconds)
        ]
        task_heldouts = [
            statistics.mean(ho)
            for complete in complete_by_task
            if (ho := [r.heldout_pass_rate for r in complete if r.heldout_pass_rate is not None and math.isfinite(r.heldout_pass_rate)])
        ]
        overall.append((rate, name, [
            name,
            f"{len(all_solved)} / {len(all_complete)}",
            fmt_pct(rate) if task_rates else "-",
            fmt_fixed(statistics.mean(r.attempts_used for r in all_solved), 1) if all_solved else "-",
            fmt_duration(statistics.median(walls)) if walls else "-",
            tokens,
            cost,
            fmt_pct(statistics.mean(task_heldouts)) if task_heldouts else "-",
        ]))
    overall.sort(key=lambda x: (-x[0], x[1]))

    matrix = []
    for name in sorted(groups):
        row = [name]
        for task in task_names:
            rs = groups[name].get(task)
            if not rs:
                row.append("-")
                continue
            row.append(_format_cell(rs))
        matrix.append(row)

    overall_table = (
        ["agent", "trials solved / complete", "pass rate", "mean attempts to solve", "median wall time", "tokens", "cost", "held-out pass rate"],
        [row for _, _, row in overall],
    )
    return overall_table, (["agent", *task_names], matrix)


TRIALS_HEADER = ["agent", "task", "trials", "pass@1 (95% CI)", "pass^k"]


def trials_table(runs: list[RunResult]) -> tuple[list[str], list[list[str]], int]:
    """Per (agent, task) multi-trial stats over complete trials. Returns (header, rows, k)."""
    groups: dict[tuple[str, str], list[RunResult]] = defaultdict(list)
    for r in runs:
        if not is_incomplete(r):
            groups[(label(r), r.task)].append(r)
    k = max((len(rs) for rs in groups.values()), default=0)
    rows = []
    for (name, task) in sorted(groups):
        rs = groups[(name, task)]
        n, c = len(rs), sum(1 for r in rs if r.solved)
        lo, hi = wilson_interval(c, n)  # n >= 1 here
        hat = pass_hat_k(n, c, k)
        rows.append([
            name, task, str(n),
            f"{fmt_pct(pass_at_1(n, c))} [{fmt_pct(lo)}, {fmt_pct(hi)}]",
            "-" if hat is None else fmt_pct(hat),
        ])
    return TRIALS_HEADER, rows, k


def trials_note(k: int) -> str:
    return f"k = {k} (the most trials in any group); pass^k is the chance all k trials solve the task, '-' when a group has fewer than k trials. CI is the Wilson 95% interval."


def markdown_table(table: Table) -> str:
    header, rows = table
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join(lines)


def html_table(table: Table) -> str:
    header, rows = table
    head = "".join(f"<th>{html.escape(h)}</th>" for h in header)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def stale_runs_count(runs: list[RunResult]) -> int:
    current_hashes = {name: task_hash(task) for name, task in TASKS.items()}
    return sum(
        1
        for r in runs
        if not r.stopped_reason
        and r.attempts_used > 0
        and r.attempts
        and (not r.task_hash or current_hashes.get(r.task) != r.task_hash)
    )


def render_markdown(overall: Table, matrix: Table, stale_count: int = 0, trials: tuple[list[str], list[list[str]], int] | None = None) -> str:
    body = f"# Leaderboard\n\n## Overall\n\n{markdown_table(overall)}\n\n## Per task\n\n{markdown_table(matrix)}\n"
    if trials is not None and trials[1]:
        body += f"\n## Trials\n\n{markdown_table((trials[0], trials[1]))}\n\n_{trials_note(trials[2])}_\n"
    if stale_count > 0:
        body += f"\n_{stale_count} run(s) were graded under older or unknown task rules; run `robocoder regrade` to rescore them._\n"
    return body


def render_html(overall: Table, matrix: Table, trials: tuple[list[str], list[list[str]], int] | None = None) -> str:
    css = (
        "body{font-family:sans-serif;margin:2em auto;max-width:60em;padding:0 1em}"
        "table{border-collapse:collapse;margin-bottom:2em}"
        "th,td{border:1px solid #ccc;padding:.3em .7em;text-align:left}th{background:#f3f3f3}"
    )
    return (
        f"<!doctype html>\n<html><head><meta charset=\"utf-8\"><title>robocoder leaderboard</title>"
        f"<style>{css}</style></head><body>\n<h1>Leaderboard</h1>\n<h2>Overall</h2>\n{html_table(overall)}\n"
        f"<h2>Per task</h2>\n{html_table(matrix)}\n"
        + (f"<h2>Trials</h2>\n{html_table((trials[0], trials[1]))}\n<p>{html.escape(trials_note(trials[2]))}</p>\n" if trials and trials[1] else "")
        + "</body></html>\n"
    )


def generate(results_dir: Path, markdown_path: Path, html_path: Path) -> list[RunResult]:
    runs = load_results(results_dir)
    overall, matrix = tables(runs)
    trials = trials_table(runs)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text(render_markdown(overall, matrix, stale_count=stale_runs_count(runs), trials=trials))
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text(render_html(overall, matrix, trials))
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / INDEX_NAME).write_text(to_strict_json([asdict(r) for r in runs]))
    return runs
