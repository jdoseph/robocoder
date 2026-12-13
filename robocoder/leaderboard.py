from __future__ import annotations

import html
import json
import statistics
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

from robocoder.types import RunResult

INDEX_NAME = "index.json"
Table = tuple[list[str], list[list[str]]]


def load_results(results_dir: Path) -> list[RunResult]:
    runs = [RunResult.from_json(p.read_text()) for p in sorted(results_dir.glob("*.json")) if p.name != INDEX_NAME]
    return sorted(runs, key=lambda r: (r.started_at, r.run_id))


def label(run: RunResult) -> str:
    return run.agent if run.model == "default" else f"{run.agent} ({run.model})"


def fmt_duration(seconds: float) -> str:
    s = round(seconds)
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


def best_run(runs: list[RunResult]) -> RunResult:
    """Solved runs beat unsolved ones; among solved, fewer attempts, then less time."""
    return min(runs, key=lambda r: (not r.solved, r.attempts_used, r.total_wall_seconds, r.run_id))


def tokens_and_cost(runs: list[RunResult]) -> tuple[str, str]:
    attempts = [a for r in runs for a in r.attempts]
    tokens = [(a.input_tokens or 0) + (a.output_tokens or 0) for a in attempts if a.input_tokens is not None]
    costs = [a.cost_usd for a in attempts if a.cost_usd is not None]
    return (f"{sum(tokens):,}" if tokens else "-", f"${sum(costs):.2f}" if costs else "-")


def tables(runs: list[RunResult]) -> tuple[Table, Table]:
    groups: dict[str, dict[str, list[RunResult]]] = defaultdict(lambda: defaultdict(list))
    for r in runs:
        groups[label(r)][r.task].append(r)
    task_names = sorted({r.task for r in runs})

    overall = []
    for name, by_task in groups.items():
        best = [best_run(rs) for rs in by_task.values()]
        solved = [b for b in best if b.solved]
        rate = len(solved) / len(best)
        tokens, cost = tokens_and_cost([r for rs in by_task.values() for r in rs])
        rates = [b.heldout_pass_rate for b in best if b.heldout_pass_rate is not None]
        overall.append((rate, name, [
            name,
            f"{len(solved)} / {len(best)}",
            f"{rate:.0%}",
            f"{statistics.mean(b.attempts_used for b in solved):.1f}" if solved else "-",
            fmt_duration(statistics.median(b.total_wall_seconds for b in best)),
            tokens,
            cost,
            f"{statistics.mean(rates):.0%}" if rates else "-",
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
            row.append(f"✓ {b.attempts_used} att, {fmt_duration(b.total_wall_seconds)}" if b.solved else f"✗ {b.attempts_used} att")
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
    markdown_path.write_text(render_markdown(overall, matrix))
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text(render_html(overall, matrix))
    (results_dir / INDEX_NAME).write_text(json.dumps([asdict(r) for r in runs], indent=2))
    return runs
