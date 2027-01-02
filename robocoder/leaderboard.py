"""Leaderboard aggregation and rendering.

Metric definitions (shared with web/app.js):
- Agent label: ``agent`` when ``model`` is empty, None, or ``"default"``;
  otherwise ``"{agent} ({model})"``.
- Complete trials per (agent, task): runs that are not incomplete (incomplete
  runs have ``stopped_reason`` set and ``solved`` False, e.g. ``agent_limit`` or
  ``agent_error``). Incomplete runs are excluded from solve-rate, attempt, wall,
  held-out, and partial-credit denominators; a task with only incomplete runs is
  excluded from the task denominator and shown as ``⚠ incomplete: <label>``
  in the per-task matrix. ``incomplete`` and ``agent errors`` columns count incomplete runs
  and total AgentErrorRecords of all runs for the agent.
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
- Cost / solve: spend is every attempt record AND agent-error record of ALL runs of
  the agent (complete, incomplete, solved or not): failed work costs money. Successes
  are the solved complete trials (the numerator of ``trials solved``). The cell is
  total spend USD / successes, 2 decimals half-up (after snapping to 6 decimals, as
  for percentages) with ``$``, but only when there is at least one record and every
  record has a finite non-negative ``cost_usd`` (negative or non-finite values count as
  unknown; so do totals >= 1e15 USD or token totals beyond 2**53-1); otherwise ``"unknown"`` (a partial total is never
  shown). With fully known cost and zero successes it is ``"no solves"``.
- Tokens / solve: total ``input_tokens + output_tokens`` (a missing side counts 0) /
  successes, rounded half-up to an integer with thousands separators. A record is
  known when ``input_tokens`` or ``output_tokens`` is present and every present count
  is finite and non-negative; if any record is unknown, or there are none, ``"unknown"``; zero successes with known tokens is
  ``"no solves"``.
- Held-out pass rate: per-task mean of finite ``heldout_pass_rate`` over
  complete trials, averaged equally across tasks with at least one finite
  ``heldout_pass_rate`` (whole percentage, half-up), or ``"-"``.
- Partial credit (secondary, never used for ranking): for each task with at
  least one complete trial that has a finite ``score``, the arithmetic mean of
  ``score`` over those scored complete trials; averaged equally across those
  tasks, formatted as a whole percentage half-up (via ``fmt_pct``, same
  6-decimal snap as pass rate), or ``"-"`` when no complete trial is scored.
- Leak flags (last column): ``flagged / audited`` over every run of the agent whose ``leak_audit`` is
  present (runs predating T6 are not audited; ``-`` when none are). A flagged run means the agent
  log or workdir read or mentioned a reference controller, task source, held-out seed or salt file.
  A leak-flagged run is excluded from the ranking table (it is never ranking-eligible, whatever its provenance) and is
  listed with a leak-flagged count in the exclusion note; the unfiltered tables still show it so the flag stays visible.
- Per-task matrix cell: ``"-"`` if no runs; ``"⚠ incomplete: usage limit"`` (agent_limit) or ``"⚠ incomplete: agent crash"`` (agent_error)
  if only incomplete runs; for 1 complete trial, ``"✓ <att> att, <dur>"`` or
  ``"✗ <att> att"``; for ``n >= 2`` complete trials with ``k`` solved,
  ``"✓ k/n (<att> att, <dur>)"`` when ``k == n``, ``"✗ 0/n (<att> att)"`` when
  ``k == 0``, or ``"k/n (<pct>%, best <att> att, <dur>)"`` when ``0 < k < n``.
- Trials table (per ``(agent label, task)`` group of complete trials): ``trials`` = n;
  ``pass@1 (95% CI)`` = ``"<c/n pct> [<lo>, <hi>]"`` with the Wilson 95% interval
  (``robocoder.stats``); ``pass^k`` = ``C(c,k)/C(n,k)`` as a whole percentage, where ``k`` is the
  largest n of any group on the board, or ``"-"`` when the group has fewer than ``k`` trials.
  Rows sort by ascending label then task. Groups with only incomplete runs are omitted.
- Ordering: overall rows by descending mean, over every task on the board, of
  solved / max(complete trials, MIN_TRIALS), so missing trials count as not solved
  (agents with no complete trials last), then headline pass rate, then ascending
  agent label; per-task matrix rows by
  ascending agent label and columns by ascending task name.
"""

from __future__ import annotations

import csv
import html
import io
import json
import math
import os
import re
import statistics
import warnings
from collections import Counter, defaultdict
from dataclasses import asdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Mapping, Sequence

from robocoder.episode import MAX_UNSOLVED_SCORE
from robocoder.integrity import verify_runs, MIN_TRIALS, Condition, banner_text, conditions, is_publishable, row_mode
from robocoder.stats import mean_ci, pass_at_1, pass_hat_k, wilson_interval
from robocoder.submissions import (
    MAX_RESULT_BYTES,
    RESULT_FILENAME,
    STATUS_REJECTED,
    SubmissionVerdict,
    _find_private_metadata,
    _find_symlinks,
    _reject_json_constant,
    can_rank,
    discover_submissions,
    load_verdicts_index,
    validate_submission_name,
)
from robocoder.customtasks import find_task, is_custom_name, registry_for_results
from robocoder.tasks import TASKS
from robocoder.taskversion import task_hash
from robocoder.types import RunResult, to_strict_json

INDEX_NAME = "index.json"
GATE_NAME = "gate.json"  # audit status recorded by `robocoder leaderboard`; the web banner reads it
CSV_NAME = "runs.csv"
KNOWN_ISSUES_NAME = "known_issues.md"
LEDGER_HEADER = [
    "run_id",
    "agent",
    "model",
    "task",
    "task_version",
    "salted_seed_id",
    "passed",
    "score",
    "tokens",
    "cost_usd",
    "harness_sha",
    "verify_status",
    "leak_flag",
]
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
    seen: set[str] = set()
    for p in sorted(results_dir.glob("*.json")):
        if p.name in (INDEX_NAME, GATE_NAME):
            continue
        try:
            run = RunResult.from_json(p.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError) as exc:
            warnings.warn(f"skipping invalid result file {p}: {exc}", stacklevel=2)
            continue
        if run.run_id and run.run_id in seen:  # same run_id twice is one trial, not two (first file wins)
            warnings.warn(f"ignoring duplicate run_id {run.run_id!r} in {p}", stacklevel=2)
            continue
        seen.add(run.run_id)
        runs.append(run)
    return sorted(runs, key=lambda r: (r.started_at, r.run_id))


def _agent_label(agent: str, model: str | None) -> str:
    return agent if not model or model == "default" else f"{agent} ({model})"


def label(run: RunResult) -> str:
    return _agent_label(run.agent, run.model)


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
    cost_total = _seq_sum(costs)
    cost_ok = bool(costs) and math.isfinite(cost_total) and abs(cost_total) < _MAX_USD
    return (f"{_seq_sum(tokens):,}" if tokens else "-", f"${fmt_fixed(cost_total, 2)}" if cost_ok else "-")


def _snap_half_up(value: float, places: int) -> str:
    # Same snap-to-6-decimals rule as fmt_pct, so web/app.js (toFixed(6)) agrees on ties.
    return f"{Decimal(f'{value + 0.0:.6f}').quantize(Decimal(10) ** -places, rounding=ROUND_HALF_UP):.{places}f}"


def _seq_sum(xs) -> float:
    """Left-to-right naive sum, like JS reduce (3.12+ sum() compensates floats, which would differ)."""
    total = 0
    for x in xs:
        total += x
    return total


_MAX_USD = 1e15  # sums at or above this (or non-finite) are shown as unknown
_MAX_SAFE_INT = 2**53 - 1  # JS Number.MAX_SAFE_INTEGER


def _valid(x: float | None) -> bool:
    return x is not None and math.isfinite(x) and x >= 0


def per_solve(runs: list[RunResult], successes: int) -> tuple[str, str]:
    """(cost / solve, tokens / solve) cells; see the module docstring. ``runs`` in input order."""
    records = [rec for r in runs for rec in (*r.attempts, *r.agent_errors)]
    cost_known = bool(records) and all(_valid(a.cost_usd) for a in records)
    tok_known = bool(records) and all(
        (a.input_tokens is not None or a.output_tokens is not None)
        and (a.input_tokens is None or _valid(a.input_tokens))
        and (a.output_tokens is None or _valid(a.output_tokens))
        for a in records
    )
    cost_total = _seq_sum(a.cost_usd for a in records) if cost_known else 0
    if cost_known and not (math.isfinite(cost_total) and cost_total < _MAX_USD):
        cost_known = False
    tok_total = _seq_sum((a.input_tokens or 0) + (a.output_tokens or 0) for a in records) if tok_known else 0
    if tok_known and not (math.isfinite(tok_total) and tok_total <= _MAX_SAFE_INT):
        tok_known = False
    if cost_known and successes:
        cost = f"${_snap_half_up(cost_total / successes, 2)}"
    else:
        cost = "no solves" if cost_known else "unknown"
    if tok_known and successes:
        if float(tok_total).is_integer():
            q, rem = divmod(int(tok_total), successes)  # exact, mirrors BigInt in web/app.js
        else:
            q = math.floor(tok_total / successes)
            rem = math.fmod(tok_total, successes)
        tokens = f"{q + (1 if rem * 2 >= successes else 0):,}"
    else:
        tokens = "no solves" if tok_known else "unknown"
    return cost, tokens


def leak_cell(runs: list[RunResult]) -> str:
    """``flagged / audited`` runs (every run of the agent, complete or not); ``-`` when no run was leak-audited."""
    audited = [r for r in runs if r.leak_audit is not None]
    if not audited:
        return "-"
    return f"{sum(1 for r in audited if r.leak_audit.get('status') == 'flagged')} / {len(audited)}"


INCOMPLETE_NOTE = (
    "Incomplete runs (agent crash or usage limit) are excluded from pass rate; "
    "they are not controller failures. Tokens and cost include them."
)
ORDER_NOTE = (
    "Agents are ordered by pass rate with at least 5 trials expected on every task: "
    "trials that are missing (incomplete or never run) count as not solved in the order, not in the pass rate shown."
)
RANKING_RULE = (
    "Rank order: solved / jobs. Every agent has at least 5 jobs on each task that one of our agents has an eligible trial on; "
    "trials that are missing (not run, incomplete or excluded) count as not solved."
)
_REASON_LABELS = {"agent_limit": "usage limit", "agent_error": "agent crash"}


def _format_cell(runs: list[RunResult]) -> str:
    complete = [r for r in runs if not is_incomplete(r)]
    if not complete:
        b = best_run(runs)
        return f"⚠ incomplete: {_REASON_LABELS.get(b.stopped_reason, b.stopped_reason)}"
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
        agent_runs = [r for r in runs if label(r) == name]  # input order, same as web/app.js
        tokens, cost = tokens_and_cost(agent_runs)
        cost_per, tokens_per = per_solve(agent_runs, len(all_solved))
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
        task_scores = [
            statistics.mean(sc)
            for complete in complete_by_task
            if (sc := [r.score for r in complete if r.score is not None and math.isfinite(r.score)])
        ]
        order = _seq_sum(sum(1 for r in c if r.solved) / max(len(c), MIN_TRIALS) for c in complete_by_task) / len(task_names) if task_rates else -1.0
        overall.append((-round(order, 9), -rate, name, [
            name,
            f"{len(all_solved)} / {len(all_complete)}",
            str(sum(1 for r in agent_runs if is_incomplete(r))),
            str(sum(len(r.agent_errors) for r in agent_runs)),
            fmt_pct(rate) if task_rates else "-",
            fmt_fixed(statistics.mean(r.attempts_used for r in all_solved), 1) if all_solved else "-",
            fmt_duration(statistics.median(walls)) if walls else "-",
            tokens,
            cost,
            cost_per,
            tokens_per,
            fmt_pct(statistics.mean(task_heldouts)) if task_heldouts else "-",
            fmt_pct(statistics.mean(task_scores)) if task_scores else "-",
            leak_cell(agent_runs),
        ]))
    overall.sort(key=lambda x: x[:3])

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
        ["agent", "trials solved / complete", "incomplete", "agent errors", "pass rate", "mean attempts to solve", "median wall time", "tokens", "cost", "cost / solve", "tokens / solve", "held-out pass rate", "partial credit", "leak flags"],
        [row for *_, row in overall],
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


RANKING_HEADER = ["rank", "agent", "tasks", "min trials / task", "completed / jobs", "solved / jobs (rank order)", "pass rate of completed (95% CI)", "mean score (95% CI)", "status"]


MAX_LABEL_CHARS = 200  # cap on submitter-controlled agent/model/task/run_id strings that may reach the ranking


def _scores_match(a: float | None, b: float | None) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    if type(a) not in (int, float) or type(b) not in (int, float):
        return False
    return math.isfinite(float(a)) and math.isfinite(float(b)) and math.isclose(float(a), float(b), abs_tol=1e-9)


def _verdict_ranking_fields_valid(verdict: SubmissionVerdict) -> bool:
    """Validate that a rankable verdict carries complete, consistent fields for leaderboard pooling."""
    # Submitter-controlled strings: isprintable() also refuses newlines, control/bidi characters and lone surrogates.
    for text in (verdict.run_id, verdict.agent, verdict.task):
        if not isinstance(text, str) or not text.strip() or not text.isprintable() or len(text) > MAX_LABEL_CHARS:
            return False
    if verdict.model is not None and (not isinstance(verdict.model, str) or not verdict.model.isprintable() or len(verdict.model) > MAX_LABEL_CHARS):
        return False
    if type(verdict.solved) is not bool:
        return False
    if verdict.score is not None:
        if type(verdict.score) not in (int, float) or not math.isfinite(float(verdict.score)):
            return False
        sc = float(verdict.score)
        if not (0.0 <= sc <= 1.0):
            return False
        if verdict.solved and not math.isclose(sc, 1.0, abs_tol=1e-6):
            return False
        if not verdict.solved and sc > MAX_UNSOLVED_SCORE + 1e-9:
            return False
    return True


def _verdict_matches_run(run: RunResult, verdict: SubmissionVerdict) -> bool:
    """True iff ``run`` agrees with ``verdict`` on every identity and outcome field."""
    if run.run_id != verdict.run_id or run.agent != verdict.agent or run.task != verdict.task:
        return False
    if (run.model or "default") != (verdict.model or "default"):
        return False
    if type(run.solved) is not bool or run.solved is not verdict.solved:
        return False
    if not _scores_match(run.score, verdict.score):
        return False
    if run.heldout_mode != verdict.heldout_mode:
        return False
    if run.task_version is None or run.task_version != verdict.task_version:
        return False
    return bool(run.task_hash) and run.task_hash == verdict.task_hash


SUBMITTED_PREFIX = "submitted: "  # nobody checked these names; an unmarked row holds only runs from our own results dir


def _agent_key(agent: str, model: str | None) -> tuple[str, str]:
    """Grouping key matching ``label``: an empty model and ``"default"`` are the same agent."""
    return agent, "" if not model or model == "default" else model


def _rankable_verdicts(verdicts: Sequence[SubmissionVerdict]) -> list[SubmissionVerdict]:
    """Verdicts that may be ranked: VERIFIED + ranking_eligible, one per submission name and one per run_id.

    ``run_id`` is chosen by the submitter, so a rejected or unverified verdict never affects another submission. Verified
    verdicts sharing a run_id count once when they agree (a copied bundle) and not at all when they disagree.
    """
    names = Counter(v.submission for v in verdicts)
    by_rid: dict[str | None, list[SubmissionVerdict]] = defaultdict(list)
    for v in verdicts:
        if names[v.submission] == 1 and can_rank(v) and _verdict_ranking_fields_valid(v):
            by_rid[v.run_id].append(v)
    return [vs[0] for vs in by_rid.values() if len({(_agent_key(v.agent or "", v.model), v.task, v.solved, v.score) for v in vs}) == 1]


def _load_submission_bundle_run(sub_dir: Path, verdict: SubmissionVerdict) -> RunResult | None:
    """Load and cross-check ``submissions/<name>/result.json`` against ``verdict`` and its hash chain."""
    name = sub_dir.name
    if validate_submission_name(name) is not None or sub_dir.is_symlink() or not sub_dir.is_dir():
        return None
    try:
        if _find_symlinks(sub_dir) or _find_private_metadata(sub_dir):
            return None
        result_path = sub_dir / RESULT_FILENAME
        if result_path.is_symlink() or not result_path.is_file():
            return None
        if result_path.stat().st_size > MAX_RESULT_BYTES:
            return None
        raw_text = result_path.read_text(encoding="utf-8")
        json.loads(raw_text, parse_constant=_reject_json_constant)
        run = RunResult.from_json(raw_text)
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError, RecursionError):
        return None
    if run.regrades or is_incomplete(run):
        return None
    if not is_publishable(run, sub_dir):
        return None
    if not _verdict_matches_run(run, verdict):
        return None
    return run


def load_submission_verdicts(verdicts_path: Path | None) -> list[SubmissionVerdict]:
    """Load verdicts from ``verdicts/index.json`` (or ``<dir>/index.json``); fail closed with a warning if corrupt."""
    if verdicts_path is None:
        return []
    p = Path(verdicts_path)
    if p.is_symlink():
        warnings.warn(f"ignoring symlinked verdicts path {p}", stacklevel=2)
        return []
    idx = p / INDEX_NAME if p.is_dir() else p
    if not idx.exists() and not idx.is_symlink():
        return []
    try:
        return load_verdicts_index(idx)
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        warnings.warn(f"ignoring invalid verdicts index {idx}: {exc}", stacklevel=2)
        return []


def resolve_submission_verdicts(
    submissions_dir: Path | None = None,
    verdicts_path: Path | None = None,
) -> tuple[list[SubmissionVerdict], int, int]:
    """Resolve verified outside submission verdicts for ranking.

    Returns ``(rankable_verdicts, submissions_rejected, submissions_unverified)``, counting each submission name once.
    Never reads any pre-committed ``submissions/<name>/verdict.json``. When ``submissions_dir`` is provided,
    every ``VERIFIED`` + ``ranking_eligible`` verdict is also cross-checked against its on-disk bundle and hash chain.
    """
    raw_verdicts = load_submission_verdicts(verdicts_path)
    bundles = {d.name: d for d in discover_submissions(submissions_dir)} if submissions_dir is not None else None
    names = Counter(v.submission for v in raw_verdicts)
    checked: list[SubmissionVerdict] = []
    rejected = 0
    unverified = len(bundles.keys() - names.keys()) if bundles else 0
    for name, v in {v.submission: v for v in raw_verdicts}.items():
        if names[name] > 1:
            warnings.warn(f"ignoring submission {name!r}: conflicting duplicate verdicts in index", stacklevel=2)
            rejected += 1
        elif v.status == STATUS_REJECTED:
            rejected += 1
        elif not can_rank(v) or not _verdict_ranking_fields_valid(v):
            unverified += 1
        elif bundles is not None and name not in bundles:
            warnings.warn(f"ignoring submission verdict {name!r}: bundle not found under {submissions_dir}", stacklevel=2)
            unverified += 1
        elif bundles is not None and _load_submission_bundle_run(bundles[name], v) is None:
            warnings.warn(f"ignoring submission {name!r}: bundle tampered or disagrees with verdict", stacklevel=2)
            rejected += 1
        else:
            checked.append(v)

    rankable = _rankable_verdicts(checked)
    kept = {v.run_id for v in rankable}
    for v in checked:
        if v.run_id not in kept:
            warnings.warn(f"ignoring submission {v.submission!r}: another verified submission has the same run_id but a different outcome", stacklevel=2)
            unverified += 1
    return rankable, rejected, unverified


def _md_label(text: str) -> str:
    """Escape a label for a Markdown table cell with HTML entities (backslash escapes can be undone by the text itself)."""
    return re.sub(r"[|\[\]`\\]", lambda m: f"&#{ord(m.group())};", html.escape(text, quote=False))


def ranking_table(
    runs: list[RunResult],
    verdicts: Sequence[SubmissionVerdict] | None = None,
) -> tuple[list[str], list[list[str]]]:
    """Ranking over ranking-eligible runs and verified, ranking-eligible outside submissions only.

    Outside submissions get their own rows, labelled ``submitted: <name>``, and never count toward a row of our own runs.
    Public-dev, legacy, leak-flagged, rejected, and unverified/non-ranking-eligible submission rows are excluded.
    Pass rate = pooled solved / complete trials per agent, Wilson 95% CI. Mean score = mean over scored trials with the
    normal-approximation CI of robocoder.stats.mean_ci. Sorted by solved / jobs, then mean score, then label. Jobs: for
    each task, the agent's trials but at least MIN_TRIALS, over its own tasks and every task one of our own agents has an
    eligible trial on. So missing trials count as not solved, a job finished by a rerun counts once, and an outside
    submission on a new task changes nobody else's jobs. An agent with
    fewer than MIN_TRIALS trials on any task is labelled preview."""
    by_agent: dict[tuple[str, str, str], dict[str, list[tuple[bool, float | None]]]] = defaultdict(lambda: defaultdict(list))  # (prefix, agent, model)
    for r in runs:
        if not is_incomplete(r) and is_publishable(r):
            by_agent[("", *_agent_key(r.agent, r.model))][r.task].append((r.solved, r.score))
    board_tasks = {t for by_task in by_agent.values() for t in by_task}
    local_rids = {r.run_id for r in runs}  # our own row (ranked or not) always wins over a submission reusing its run_id
    for v in _rankable_verdicts(verdicts or []):
        if v.run_id not in local_rids:
            by_agent[(SUBMITTED_PREFIX, *_agent_key(v.agent or "", v.model))][v.task or ""].append((v.solved is True, v.score))

    entries = []
    for (prefix, *key), by_task in by_agent.items():
        name = _md_label(prefix + _agent_label(*key))
        rs = [r for t in by_task.values() for r in t]
        n, c = len(rs), sum(1 for solved, _ in rs if solved)
        jobs = sum(max(len(by_task.get(t, ())), MIN_TRIALS) for t in board_tasks | by_task.keys())
        lo, hi = wilson_interval(c, n)
        scores = [sc for _, sc in rs if sc is not None and math.isfinite(sc)]
        sci = mean_ci(scores)
        mn = min(len(t) for t in by_task.values())
        score_txt = "-" if not scores else (f"{fmt_pct(sci[0])} [{fmt_pct(sci[1])}, {fmt_pct(sci[2])}]" if sci else f"{fmt_pct(scores[0])} (n=1)")
        entries.append((-c / jobs, -(sum(scores) / len(scores) if scores else -1), name, [
            name, str(len(by_task)), str(mn), f"{n} / {jobs}", f"{c} / {jobs} ({fmt_pct(c / jobs)})", f"{fmt_pct(c / n)} [{fmt_pct(lo)}, {fmt_pct(hi)}]", score_txt,
            "ranked" if mn >= MIN_TRIALS else f"preview: insufficient trials (<{MIN_TRIALS})"]))
    entries.sort(key=lambda e: e[:3])
    return RANKING_HEADER, [[str(i + 1), *e[3]] for i, e in enumerate(entries)]


def excluded_note(
    runs: list[RunResult],
    chain_failed: int = 0,
    *,
    submissions_rejected: int = 0,
    submissions_unverified: int = 0,
) -> str:
    pd = sum(1 for r in runs if row_mode(r) == "public-dev")
    legacy = sum(1 for r in runs if row_mode(r) == "legacy")
    leaked = sum(1 for r in runs if row_mode(r) == "leak-flagged")
    leak_part = f" {leaked} leak-flagged result(s) (the agent read or mentioned answer files) are excluded from the ranking too." if leaked else ""
    web = sum(1 for r in runs if row_mode(r) == "web-flagged")
    leak_part += f" {web} web-flagged result(s) (the agent used a web tool in a round without web) are excluded from the ranking too." if web else ""
    extra = f" {chain_failed} result(s) failed chain verification (tampered or missing replay files) and are excluded too." if chain_failed else ""
    sub_rej = f" {submissions_rejected} rejected outside submission(s) are excluded from the ranking." if submissions_rejected else ""
    sub_unv = f" {submissions_unverified} unverified or non-ranking-eligible outside submission(s) are excluded from the ranking." if submissions_unverified else ""
    return f"{pd} public-dev and {legacy} legacy (salted, no provenance or chain) results are listed in the tables below but excluded from the ranking.{leak_part}{extra}{sub_rej}{sub_unv}"


def markdown_table(table: Table) -> str:
    header, rows = table
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join(lines)


def html_table(table: Table, name: str) -> str:
    """The table in its own scroll box, so a wide one never widens the page; focusable so the keyboard can scroll it."""
    header, rows = table
    head = "".join(f"<th>{html.escape(h)}</th>" for h in header)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in row) + "</tr>" for row in rows)
    return (
        f'<div class="scroll" role="region" aria-label="{html.escape(name, quote=True)} table" tabindex="0">'
        f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"
    )


def stale_runs_count(runs: list[RunResult], registry_dir: Path | None = None) -> int:
    current_hashes = {name: task_hash(task) for name, task in TASKS.items()}
    for name in {r.task for r in runs if is_custom_name(r.task) and r.task not in current_hashes}:
        custom = find_task(name, registry_dir)  # a registered, hash-verified custom task counts as known
        if custom is not None:
            current_hashes[name] = task_hash(custom)
    return sum(
        1
        for r in runs
        if not r.stopped_reason
        and r.attempts_used > 0
        and r.attempts
        and (not r.task_hash or current_hashes.get(r.task) != r.task_hash)
    )


def _resolved_model(run: RunResult) -> str:
    p = run.provenance
    if p is not None and p.model and p.model_source != "unresolved":
        return p.model
    return run.reported_model or run.model


def _salted_seed_id(run: RunResult) -> str:
    if run.heldout_mode == "salted":
        return f"{run.heldout_round or 'default'}:{run.heldout_salt_fingerprint or 'unknown'}"
    return run.heldout_mode or "public-dev"


def _trial_tokens_and_cost(run: RunResult) -> tuple[str, str]:
    records = (*run.attempts, *run.agent_errors)
    tokens = [
        (a.input_tokens or 0) + (a.output_tokens or 0)
        for a in records
        if a.input_tokens is not None or a.output_tokens is not None
    ]
    costs = [a.cost_usd for a in records if a.cost_usd is not None and math.isfinite(a.cost_usd)]
    tok_total = _seq_sum(tokens)
    tok_ok = bool(tokens) and math.isfinite(tok_total) and 0 <= tok_total <= _MAX_SAFE_INT
    cost_total = _seq_sum(costs)
    cost_ok = bool(costs) and math.isfinite(cost_total) and 0 <= cost_total < _MAX_USD
    return (str(int(tok_total)) if tok_ok else "", fmt_fixed(cost_total, 4) if cost_ok else "")


def _leak_flag(run: RunResult) -> str:
    if run.leak_audit is None:
        return "not_audited"
    return "flagged" if run.leak_audit.get("status") == "flagged" else "clean"


def ledger_rows(runs: Sequence[RunResult], verify_statuses: Mapping[str, str] | None = None) -> list[list[str]]:
    """One CSV ledger row per trial (RunResult), in input order."""
    statuses = verify_statuses or {}
    rows: list[list[str]] = []
    for r in runs:
        passed = "incomplete" if is_incomplete(r) else ("true" if r.solved else "false")
        score = fmt_fixed(r.score, 4) if r.score is not None and math.isfinite(r.score) else ""
        tokens, cost_usd = _trial_tokens_and_cost(r)
        harness_sha = (r.provenance.harness_git_sha if r.provenance and r.provenance.harness_git_sha else r.git_commit) or ""
        rows.append([
            r.run_id,
            r.agent,
            _resolved_model(r),
            r.task,
            "" if r.task_version is None else str(r.task_version),
            _salted_seed_id(r),
            passed,
            score,
            tokens,
            cost_usd,
            harness_sha,
            statuses.get(r.run_id, "unverified"),
            _leak_flag(r),
        ])
    return rows


def render_csv(rows: Sequence[Sequence[str]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(LEDGER_HEADER)
    writer.writerows(rows)
    return buf.getvalue()


def board_scope_note(checked: Sequence[RunResult], verdicts: Sequence[SubmissionVerdict] = ()) -> str:
    """Say so when the ranking covers a single agent; counts the same runs and outside submissions as ``ranking_table``."""
    local_rids = {r.run_id for r in checked}
    ranked = {r.agent for r in checked if not is_incomplete(r) and is_publishable(r)}
    ranked |= {SUBMITTED_PREFIX + (v.agent or "") for v in _rankable_verdicts(verdicts) if v.run_id not in local_rids}
    if len(ranked) == 1:
        a = ranked.pop()
        return f"Board scope: {a} only (only {a} has ranking-eligible trials; see Known issues)."
    return ""


def load_known_issues(results_dir: Path) -> list[str]:
    path = results_dir / KNOWN_ISSUES_NAME
    if not path.is_file():
        return []
    items: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("- ", "* ")):
            line = line[2:].strip()
        if line:
            items.append(line)
    return items


def known_issues_list(
    runs: Sequence[RunResult],
    checked: Sequence[RunResult],
    chain_failed: int = 0,
    extra: Sequence[str] | None = None,
) -> list[str]:
    items: list[str] = []
    for text in extra or ():
        s = text.strip()
        if s and s not in items:
            items.append(s)
    pd = sum(1 for r in checked if row_mode(r) == "public-dev")
    legacy = sum(1 for r in checked if row_mode(r) == "legacy")
    eligible = sum(1 for r in checked if row_mode(r) == "eligible")
    if pd or legacy:
        items.append(
            f"{pd + legacy} of {len(checked)} row(s) in results/ are public-dev or legacy (no valid provenance or chain): "
            "they are excluded from the Ranking table and keep the preview label on."
        )
    incomp = sum(1 for r in runs if is_incomplete(r))
    if incomp:
        items.append(
            f"{incomp} incomplete trial(s) (agent crash or usage limit) are excluded from pass rates, but a job that was never completed counts as not solved in the rank order; "
            "tokens and cost still include them."
        )
    leaked = sum(1 for r in checked if row_mode(r) == "leak-flagged")
    if leaked:
        items.append(f"{leaked} run(s) triggered the leak audit and are excluded from ranking.")
    web = sum(1 for r in checked if row_mode(r) == "web-flagged")
    if web:
        items.append(f"{web} run(s) used a web tool in a round without web and are excluded from ranking.")
    if chain_failed:
        items.append(f"{chain_failed} row(s) failed hash-chain verification and are excluded from ranking.")
    if eligible:
        items.append(
            "Held-out seeds stay private: running `robocoder verify` on a clean checkout without the round salt "
            "replays visible seeds bit-exactly and checks held-out digests only."
        )
    return items


def render_markdown(overall: Table, matrix: Table, stale_count: int = 0, trials: tuple[list[str], list[list[str]], int] | None = None,
                    gate: list[Condition] | None = None, ranking: Table | None = None, note: str = "",
                    scope_note: str = "", known_issues: Sequence[str] | None = None, csv_rel: str = "") -> str:
    head = ""
    if gate is not None:
        banner = banner_text(gate)
        if banner:
            head += f"> **{banner}**\n\n"
            head += "\n".join(f"- {'met' if c.met else 'UNMET'}: {c.label} ({c.detail})" for c in gate) + "\n\n"
    if scope_note:
        head += f"> **{_md_label(scope_note)}**\n\n"
    if ranking is not None:
        head += "## Ranking (eligible results only)\n\n"
        head += markdown_table(ranking) + "\n" if ranking[1] else "_No ranking-eligible results yet (needs salted held-out seeds, provenance and a hash chain)._\n"
        head += f"\n_{RANKING_RULE}_\n\n_{note} Pass rate: pooled solved / complete trials with the Wilson 95% interval; mean score: normal-approximation 95% interval._\n\n"
    if csv_rel:
        head += f"Per-trial ledger: [{csv_rel}]({csv_rel}).\n\n"
    body = f"# Leaderboard\n\n{head}## Overall\n\n{markdown_table(overall)}\n\n_{INCOMPLETE_NOTE} {ORDER_NOTE}_\n\n## Per task\n\n{markdown_table(matrix)}\n"
    if trials is not None and trials[1]:
        body += f"\n## Trials\n\n{markdown_table((trials[0], trials[1]))}\n\n_{trials_note(trials[2])}_\n"
    if stale_count > 0:
        body += f"\n_{stale_count} run(s) were graded under older or unknown task rules; run `robocoder regrade` to rescore them._\n"
    if known_issues is not None:
        body += "\n## Known issues\n\n"
        if known_issues:
            body += "\n".join(f"- {item}" for item in known_issues) + "\n"
        else:
            body += "_No known issues recorded._\n"
    return body


def hero_html(web_rel: str) -> str:
    """Docs hero: a PNG foreman that web/foreman3d.js upgrades to the 3D one (docs/MASCOT.md)."""
    esc = html.escape(web_rel, quote=True)
    # file:// pages cannot load modules, so do not try: the failed import would only log an error.
    return (
        '<header class="hero">\n'
        f'<div id="hero-foreman"><img src="{esc}/mascot/pose-three-quarter.png" alt="foreman, the robocoder robot" width="260" height="260"></div>\n'
        "<div><h1>Leaderboard</h1>\n<p>Which agents can write controllers that work, including on seeds they never saw.</p></div>\n"
        f'<script>if (location.protocol !== "file:") import("{esc}/foreman3d.js").then((m) => m.mount(document.getElementById("hero-foreman"))).catch(() => {{}});</script>\n'
        "</header>\n"
    )


def render_html(overall: Table, matrix: Table, trials: tuple[list[str], list[list[str]], int] | None = None, gate_text: str = "",
                ranking: Table | None = None, note: str = "", scope_note: str = "",
                known_issues: Sequence[str] | None = None, csv_rel: str = "", web_rel: str = "") -> str:
    css = (
        "body{font-family:sans-serif;margin:2em auto;max-width:72em;padding:0 1em}"
        ".scroll{overflow-x:auto;margin-bottom:2em}table{border-collapse:collapse}"
        "th,td{border:1px solid #ccc;padding:.3em .7em;text-align:left}th{background:#f3f3f3}"
    )
    if web_rel:
        css += (
            ".hero{display:flex;align-items:center;gap:1.5em;margin:1em 0 2em}.hero h1{margin:0 0 .3em}"
            "#hero-foreman{width:260px;aspect-ratio:1;min-height:0;flex:none}"
            "#hero-foreman img{display:block;width:100%;height:100%}"
            "@media (max-width:700px){.hero{flex-direction:column;text-align:center}#hero-foreman{width:min(100%,200px)}}"
        )
    icons = '<link rel="icon" href="data:,">'
    if web_rel:
        mascot = html.escape(web_rel, quote=True) + "/mascot"
        icons = (
            f'<link rel="icon" type="image/png" sizes="32x32" href="{mascot}/favicon-32.png">'
            f'<link rel="apple-touch-icon" href="{mascot}/favicon-180.png">'
        )
    parts = [
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>robocoder leaderboard</title>{icons}"
        f"<style>{css}</style></head><body>\n"
    ]
    if gate_text:
        parts.append(f"<p><strong>{html.escape(gate_text)}</strong></p>\n")
    parts.append(hero_html(web_rel) if web_rel else "<h1>Leaderboard</h1>\n")
    if scope_note:
        parts.append(f"<p><strong>{html.escape(scope_note)}</strong></p>\n")
    if ranking is not None:
        parts.append("<h2>Ranking (eligible results only)</h2>\n")
        if ranking[1]:
            parts.append(f"{html_table(ranking, 'Ranking')}\n")
        else:
            parts.append("<p><em>No ranking-eligible results yet (needs salted held-out seeds, provenance and a hash chain).</em></p>\n")
        parts.append(f"<p>{html.escape(RANKING_RULE)}</p>\n")
        if note:
            parts.append(f"<p>{html.escape(note)}</p>\n")
    if csv_rel:
        esc = html.escape(csv_rel, quote=True)
        parts.append(f"<p>Per-trial ledger: <a href=\"{esc}\">{html.escape(Path(csv_rel).name)}</a></p>\n")
    parts.append(f"<h2>Overall</h2>\n{html_table(overall, 'Overall')}\n<p>{html.escape(INCOMPLETE_NOTE)} {html.escape(ORDER_NOTE)}</p>\n")
    parts.append(f"<h2>Per task</h2>\n{html_table(matrix, 'Per task')}\n")
    if trials and trials[1]:
        parts.append(f"<h2>Trials</h2>\n{html_table((trials[0], trials[1]), 'Trials')}\n<p>{html.escape(trials_note(trials[2]))}</p>\n")
    if known_issues is not None:
        parts.append("<h2>Known issues</h2>\n")
        if known_issues:
            items = "".join(f"<li>{html.escape(item)}</li>" for item in known_issues)
            parts.append(f"<ul>{items}</ul>\n")
        else:
            parts.append("<p><em>No known issues recorded.</em></p>\n")
    parts.append("</body></html>\n")
    return "".join(parts)


README_START, README_END = "<!-- gate:start (generated by `robocoder leaderboard`; do not edit) -->", "<!-- gate:end -->"


def readme_block(gate: list[Condition]) -> str:
    banner = banner_text(gate)
    lines = [README_START, ""]
    if banner:
        lines += [f"> **{banner}**", ""] + [f"- {'met' if c.met else 'UNMET'}: {c.label} ({c.detail})" for c in gate]
    else:
        lines += ["> Every scoring-integrity condition holds: the leaderboard is no longer labelled preview."]
    return "\n".join(lines + ["", README_END])


def update_readme(readme: Path, gate: list[Condition]) -> bool:
    """Rewrite the generated gate block between the markers; False when the README has no markers."""
    text = readme.read_text(encoding="utf-8")
    a, b = text.find(README_START), text.find(README_END)
    if a < 0 or b < a:
        return False
    readme.write_text(text[:a] + readme_block(gate) + text[b + len(README_END):], encoding="utf-8")
    return True


def _verify_rows(
    runs: Sequence[RunResult],
    checked: Sequence[RunResult],
    results_dir: Path,
    verify: bool,
) -> tuple[bool | None, str, dict[str, str]]:
    """Compute per-row verify status for runs.csv and, when verify=True, the gate's (verify_ok, verify_detail)."""
    statuses: dict[str, str] = {}
    verify_ok: bool | None = None
    verify_detail = ""
    if verify:
        from robocoder.verify import verify_result
    pub_ids: list[str] = []
    for orig, chk in zip(runs, checked):
        if is_publishable(orig):
            pub_ids.append(orig.run_id)
        if orig.chain is not None and chk.chain is None:
            statuses[orig.run_id] = "MISMATCH"
        elif not is_publishable(chk):
            statuses[orig.run_id] = "unverified"
        elif verify:
            rep = verify_result(orig, results_dir)
            statuses[orig.run_id] = rep.status
        else:
            statuses[orig.run_id] = "not_run"
    if verify:
        if not pub_ids:
            verify_ok, verify_detail = False, "no published (ranking-eligible) rows to verify"
        else:
            bad = [rid for rid in pub_ids if statuses.get(rid) != "VERIFIED"]
            if bad:
                verify_ok = False
                verify_detail = f"{len(bad)} of {len(pub_ids)} published rows fail verify ({', '.join(bad[:3])}{'...' if len(bad) > 3 else ''})"
            else:
                verify_ok, verify_detail = True, f"all {len(pub_ids)} published rows verified"
    return verify_ok, verify_detail, statuses


def generate(
    results_dir: Path,
    markdown_path: Path,
    html_path: Path,
    audit_ok: bool | None = None,
    audit_detail: str = "",
    readme_path: Path | None = None,
    verify: bool = False,
    csv_path: Path | None = None,
    known_issues: Sequence[str] | None = None,
    *,
    submissions_dir: Path | None = None,
    verdicts_path: Path | None = None,
) -> list[RunResult]:
    runs = load_results(results_dir)
    checked, chain_failed = verify_runs(runs, results_dir)  # tampered or missing replays drop out of the gate and ranking
    sub_verdicts, sub_rejected, sub_unverified = resolve_submission_verdicts(submissions_dir, verdicts_path)
    verify_ok, verify_detail, verify_statuses = _verify_rows(runs, checked, results_dir, verify)
    gate = conditions(checked, audit_ok, audit_detail, verify_ok, verify_detail)
    overall, matrix = tables(runs)
    trials = trials_table(runs)
    ranking = ranking_table(checked, verdicts=sub_verdicts)
    excl_note = excluded_note(checked, chain_failed, submissions_rejected=sub_rejected, submissions_unverified=sub_unverified)
    scope = board_scope_note(checked, sub_verdicts)
    extra_issues = list(known_issues) if known_issues is not None else load_known_issues(results_dir)
    issues = known_issues_list(runs, checked, chain_failed, extra_issues)
    target_csv = csv_path if csv_path is not None else markdown_path.parent / CSV_NAME
    md_csv_rel = Path(os.path.relpath(target_csv, markdown_path.parent)).as_posix()
    html_csv_rel = Path(os.path.relpath(target_csv, html_path.parent)).as_posix()
    web_dir = markdown_path.parent / "web"
    if readme_path is not None and readme_path.is_file():
        update_readme(readme_path, gate)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text(
        render_markdown(
            overall,
            matrix,
            stale_count=stale_runs_count(runs, registry_for_results(results_dir)),
            trials=trials,
            gate=gate,
            ranking=ranking,
            note=excl_note,
            scope_note=scope,
            known_issues=issues,
            csv_rel=md_csv_rel,
        ),
        encoding="utf-8",
    )
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text(
        render_html(
            overall,
            matrix,
            trials,
            banner_text(gate),
            ranking=(ranking[0], [[html.unescape(c) for c in row] for row in ranking[1]]),  # undo _md_label: html_table escapes
            note=excl_note,
            scope_note=scope,
            known_issues=issues,
            csv_rel=html_csv_rel,
            web_rel=Path(os.path.relpath(web_dir, html_path.parent)).as_posix() if (web_dir / "foreman3d.js").is_file() else "",
        ),
        encoding="utf-8",
    )
    target_csv.parent.mkdir(parents=True, exist_ok=True)
    target_csv.write_text(render_csv(ledger_rows(runs, verify_statuses)), encoding="utf-8")
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / GATE_NAME).write_text(to_strict_json({"audit_ok": audit_ok, "audit_detail": audit_detail, "verify_ok": verify_ok, "verify_detail": verify_detail}))
    (results_dir / INDEX_NAME).write_text(to_strict_json([asdict(r) for r in runs]))
    return runs
