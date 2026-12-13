"""Leaderboard aggregation and rendering.

Metric definitions (shared with web/app.js):
- Agent label: ``agent`` when ``model`` is empty, None, or ``"default"``;
  otherwise ``"{agent} ({model})"``.
- Best run per (agent, task): solved beats completed-unsolved beats incomplete
  (``stopped_reason`` set and not solved); ties break by fewer ``attempts_used``,
  shorter ``total_wall_seconds``, then smaller ``run_id``.
- Tasks solved / attempted: solved best runs over completed best runs (incomplete
  runs stopped by ``agent_limit`` or ``agent_error`` are excluded from the
  denominator and shown as ``incomplete (<stopped_reason>)`` in the per-task
  matrix).
- Pass rate: ``solved / completed``, rounded half-up to a whole percentage, or
  ``"-"`` when no task completed.
- Mean attempts to solve: arithmetic mean of ``attempts_used`` over solved best
  runs (1 decimal place, half-up), or ``"-"`` if no task was solved.
- Median wall time: median of finite ``total_wall_seconds`` over completed best
  runs (rounded half-up to whole seconds, formatted as ``XmYYs`` or ``Xs``), or
  ``"-"``.
- Tokens: sum of ``(input_tokens or 0) + (output_tokens or 0)`` across all
  attempts and agent errors of all runs for the agent where either count is
  present, or ``"-"``.
- Cost: sum of finite ``cost_usd`` across all attempts and agent errors of all
  runs for the agent (2 decimal places, half-up), or ``"-"``.
- Held-out pass rate: arithmetic mean of finite ``heldout_pass_rate`` over
  completed best runs (whole percentage, half-up), or ``"-"``.
- Ordering: overall rows by descending pass rate (agents with no completed tasks
  last) then ascending agent label; per-task matrix rows by ascending agent label
  and columns by ascending task name.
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

from robocoder.types import RunResult, to_strict_json

INDEX_NAME = "index.json"
Table = tuple[list[str], list[list[str]]]


def _round_half_up(value: float, places: int = 0) -> Decimal:
    return Decimal(value).quantize(Decimal(10) ** -places, rounding=ROUND_HALF_UP)


def fmt_fixed(value: float, places: int) -> str:
    return f"{_round_half_up(value, places):.{places}f}"


def fmt_pct(ratio: float) -> str:
    return f"{int(_round_half_up(ratio * 100, 0))}%"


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


def tables(runs: list[RunResult]) -> tuple[Table, Table]:
    groups: dict[str, dict[str, list[RunResult]]] = defaultdict(lambda: defaultdict(list))
    for r in runs:
        groups[label(r)][r.task].append(r)
    task_names = sorted({r.task for r in runs})

    overall = []
    for name, by_task in groups.items():
        best = [best_run(rs) for rs in by_task.values()]
        completed = [b for b in best if not is_incomplete(b)]
        solved = [b for b in completed if b.solved]
        rate = len(solved) / len(completed) if completed else -1.0
        tokens, cost = tokens_and_cost([r for rs in by_task.values() for r in rs])
        walls = [b.total_wall_seconds for b in completed if b.total_wall_seconds is not None and math.isfinite(b.total_wall_seconds)]
        rates = [b.heldout_pass_rate for b in completed if b.heldout_pass_rate is not None and math.isfinite(b.heldout_pass_rate)]
        overall.append((rate, name, [
            name,
            f"{len(solved)} / {len(completed)}",
            fmt_pct(rate) if completed else "-",
            fmt_fixed(statistics.mean(b.attempts_used for b in solved), 1) if solved else "-",
            fmt_duration(statistics.median(walls)) if walls else "-",
            tokens,
            cost,
            fmt_pct(statistics.mean(rates)) if rates else "-",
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
            b = best_run(rs)
            if b.solved:
                cell = f"✓ {b.attempts_used} att, {fmt_duration(b.total_wall_seconds)}"
            elif is_incomplete(b):
                cell = f"incomplete ({b.stopped_reason})"
            else:
                cell = f"✗ {b.attempts_used} att"
            row.append(cell)
        matrix.append(row)

    overall_table = (
        ["agent", "tasks solved / attempted", "pass rate", "mean attempts to solve", "median wall time", "tokens", "cost", "held-out pass rate"],
        [row for _, _, row in overall],
    )
    return overall_table, (["agent", *task_names], matrix)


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


def render_markdown(overall: Table, matrix: Table) -> str:
    return f"# Leaderboard\n\n## Overall\n\n{markdown_table(overall)}\n\n## Per task\n\n{markdown_table(matrix)}\n"


def render_html(overall: Table, matrix: Table) -> str:
    css = (
        "body{font-family:sans-serif;margin:2em auto;max-width:60em;padding:0 1em}"
        "table{border-collapse:collapse;margin-bottom:2em}"
        "th,td{border:1px solid #ccc;padding:.3em .7em;text-align:left}th{background:#f3f3f3}"
    )
    return (
        f"<!doctype html>\n<html><head><meta charset=\"utf-8\"><title>robocoder leaderboard</title>"
        f"<style>{css}</style></head><body>\n<h1>Leaderboard</h1>\n<h2>Overall</h2>\n{html_table(overall)}\n"
        f"<h2>Per task</h2>\n{html_table(matrix)}\n</body></html>\n"
    )


def generate(results_dir: Path, markdown_path: Path, html_path: Path) -> list[RunResult]:
    runs = load_results(results_dir)
    overall, matrix = tables(runs)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text(render_markdown(overall, matrix))
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text(render_html(overall, matrix))
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / INDEX_NAME).write_text(to_strict_json([asdict(r) for r in runs]))
    return runs
