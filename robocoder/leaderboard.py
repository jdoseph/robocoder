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
- Ordering: overall rows by descending headline pass rate (agents with no
  complete trials last) then ascending agent label; per-task matrix rows by
  ascending agent label and columns by ascending task name.
"""

from __future__ import annotations

import html
import json
import math
import statistics
import warnings
from collections import Counter, defaultdict
from dataclasses import asdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Sequence

from robocoder.episode import MAX_UNSOLVED_SCORE
from robocoder.integrity import verify_runs, MIN_TRIALS, Condition, banner_text, conditions, is_publishable, row_mode
from robocoder.stats import mean_ci, pass_at_1, pass_hat_k, wilson_interval
from robocoder.submissions import (
    MAX_RESULT_BYTES,
    RESULT_FILENAME,
    STATUS_REJECTED,
    RejectionReason,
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
        if p.name == INDEX_NAME:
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
        overall.append((rate, name, [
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
        ["agent", "trials solved / complete", "incomplete", "agent errors", "pass rate", "mean attempts to solve", "median wall time", "tokens", "cost", "cost / solve", "tokens / solve", "held-out pass rate", "partial credit", "leak flags"],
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


RANKING_HEADER = ["rank", "agent", "tasks", "min trials / task", "pass rate (95% CI)", "mean score (95% CI)", "status"]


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
    if not isinstance(verdict.run_id, str) or not verdict.run_id.strip():
        return False
    if not isinstance(verdict.agent, str) or not verdict.agent.strip():
        return False
    if verdict.model is not None and not isinstance(verdict.model, str):
        return False
    if not isinstance(verdict.task, str) or not verdict.task.strip():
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


def _verdict_matches_run(run: RunResult, verdict: SubmissionVerdict, *, require_task_identity: bool = False) -> bool:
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
    if require_task_identity:
        if run.task_version is None or run.task_version != verdict.task_version:
            return False
        if not run.task_hash or run.task_hash != verdict.task_hash:
            return False
    else:
        if run.task_version is not None and verdict.task_version is not None and run.task_version != verdict.task_version:
            return False
        if run.task_hash and verdict.task_hash and run.task_hash != verdict.task_hash:
            return False
    return True


def _partition_verdicts(
    verdicts: Sequence[SubmissionVerdict],
) -> tuple[set[str], set[str], dict[str, SubmissionVerdict]]:
    """Classify verdicts into (conflicted_submissions, blocked_run_ids, clean_verdict_by_run_id).

    Fail-closed: duplicate submission names or duplicate run_ids are disqualified, and any rejected
    or non-ranking-eligible verdict vetoes its run_id so it can never appear ranked.
    """
    valid_objs = [v for v in verdicts if isinstance(v, SubmissionVerdict)]
    sub_counts = Counter(v.submission for v in valid_objs)
    rid_counts = Counter(v.run_id for v in valid_objs if isinstance(v.run_id, str) and v.run_id.strip())
    conflicted_subs = {s for s, n in sub_counts.items() if n > 1}
    blocked_rids = {rid for rid, n in rid_counts.items() if n > 1}
    clean_by_rid: dict[str, SubmissionVerdict] = {}
    for v in valid_objs:
        rid = v.run_id if isinstance(v.run_id, str) and v.run_id.strip() else ""
        rankable = v.submission not in conflicted_subs and can_rank(v) and _verdict_ranking_fields_valid(v)
        if not rankable:
            if rid:
                blocked_rids.add(rid)
            continue
        if rid in blocked_rids:
            continue
        clean_by_rid[rid] = v
    return conflicted_subs, blocked_rids, clean_by_rid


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
    if not _verdict_matches_run(run, verdict, require_task_identity=True):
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

    Returns ``(effective_verdicts, submissions_rejected, submissions_unverified)``.
    Never reads any pre-committed ``submissions/<name>/verdict.json``. When ``submissions_dir`` is provided,
    every ``VERIFIED`` + ``ranking_eligible`` verdict is also cross-checked against its on-disk bundle and hash chain.
    """
    if submissions_dir is None and verdicts_path is None:
        return [], 0, 0
    raw_verdicts = load_submission_verdicts(verdicts_path)
    conflicted_subs, blocked_rids, _ = _partition_verdicts(raw_verdicts)

    if submissions_dir is None:
        rejected = 0
        unverified = 0
        for v in raw_verdicts:
            if v.submission in conflicted_subs or v.status == STATUS_REJECTED:
                rejected += 1
            elif not can_rank(v) or not _verdict_ranking_fields_valid(v) or (v.run_id and v.run_id in blocked_rids):
                unverified += 1
        return raw_verdicts, rejected, unverified

    by_sub = {v.submission: v for v in raw_verdicts if v.submission not in conflicted_subs}
    effective: list[SubmissionVerdict] = []
    rejected = 0
    unverified = 0
    seen_subs: set[str] = set()

    # Keep all conflicting/rejected/non-rankable verdicts so they continue to veto matching run_ids in results/.
    for v in raw_verdicts:
        if v.submission in conflicted_subs or not can_rank(v) or not _verdict_ranking_fields_valid(v) or (v.run_id and v.run_id in blocked_rids):
            effective.append(v)

    for sub_dir in discover_submissions(submissions_dir):
        name = sub_dir.name
        seen_subs.add(name)
        if name in conflicted_subs:
            warnings.warn(f"ignoring submission {name!r}: conflicting duplicate verdicts in index", stacklevel=2)
            rejected += 1
            continue
        v = by_sub.get(name)
        if v is None:
            unverified += 1
            continue
        if not can_rank(v):
            if v.status == STATUS_REJECTED:
                rejected += 1
            else:
                unverified += 1
            continue
        if not _verdict_ranking_fields_valid(v) or (v.run_id and v.run_id in blocked_rids):
            warnings.warn(f"ignoring submission {name!r}: verdict failed ranking validation or has duplicate run_id", stacklevel=2)
            rejected += 1
            continue
        if _load_submission_bundle_run(sub_dir, v) is None:
            warnings.warn(f"ignoring submission {name!r}: bundle missing, tampered, or disagrees with verdict", stacklevel=2)
            rejected += 1
            effective.append(
                SubmissionVerdict(
                    submission=name,
                    status=STATUS_REJECTED,
                    reasons=[RejectionReason("bad_hash_chain", "submission bundle failed leaderboard cross-check")],
                    run_id=v.run_id,
                )
            )
            continue
        effective.append(v)

    # Account for verdicts whose bundles are not present under submissions_dir.
    for v in raw_verdicts:
        if v.submission in seen_subs:
            continue
        if v.submission in conflicted_subs or v.status == STATUS_REJECTED:
            rejected += 1
        elif can_rank(v) and _verdict_ranking_fields_valid(v) and v.run_id not in blocked_rids:
            warnings.warn(f"ignoring submission verdict {v.submission!r}: bundle not found under {submissions_dir}", stacklevel=2)
            unverified += 1
        else:
            unverified += 1

    return effective, rejected, unverified


def ranking_table(
    runs: list[RunResult],
    verdicts: Sequence[SubmissionVerdict] | None = None,
) -> tuple[list[str], list[list[str]]]:
    """Ranking over ranking-eligible runs and verified, ranking-eligible outside submissions only.

    Public-dev, legacy, leak-flagged, rejected, and unverified/non-ranking-eligible submission rows are excluded.
    Pass rate = pooled solved / complete trials per agent, Wilson 95% CI. Mean score = mean over scored trials with the
    normal-approximation CI of robocoder.stats.mean_ci. Sorted by pass rate, then mean score, then label. An agent with
    fewer than MIN_TRIALS trials on any task is labelled preview."""
    verdict_list = list(verdicts) if verdicts is not None else []
    conflicted_subs, blocked_rids, clean_by_rid = _partition_verdicts(verdict_list)
    run_ids_in_runs = {r.run_id for r in runs if r.run_id}

    by_agent: dict[str, dict[str, list[tuple[bool, float | None]]]] = defaultdict(lambda: defaultdict(list))
    seen_rids: set[str] = set()
    for r in runs:
        if r.run_id and (r.run_id in blocked_rids or r.run_id in seen_rids):
            continue
        if r.run_id in clean_by_rid and not _verdict_matches_run(r, clean_by_rid[r.run_id]):
            continue
        if not is_incomplete(r) and is_publishable(r):
            by_agent[label(r)][r.task].append((bool(r.solved), r.score))
            if r.run_id:
                seen_rids.add(r.run_id)

    for v in verdict_list:
        if not isinstance(v, SubmissionVerdict):
            continue
        if v.submission in conflicted_subs or not can_rank(v) or not _verdict_ranking_fields_valid(v):
            continue
        assert v.run_id is not None and v.agent is not None and v.task is not None and v.solved is not None
        if v.run_id in blocked_rids or v.run_id in run_ids_in_runs or v.run_id in seen_rids:
            continue
        by_agent[_agent_label(v.agent, v.model)][v.task].append((v.solved, v.score))
        seen_rids.add(v.run_id)

    entries = []
    for name, by_task in by_agent.items():
        rs = [r for t in by_task.values() for r in t]
        n, c = len(rs), sum(1 for solved, _ in rs if solved)
        lo, hi = wilson_interval(c, n)
        scores = [sc for _, sc in rs if sc is not None and math.isfinite(sc)]
        sci = mean_ci(scores)
        mn = min(len(t) for t in by_task.values())
        score_txt = "-" if not scores else (f"{fmt_pct(sci[0])} [{fmt_pct(sci[1])}, {fmt_pct(sci[2])}]" if sci else f"{fmt_pct(scores[0])} (n=1)")
        entries.append((-c / n, -(sum(scores) / len(scores) if scores else -1), name, [
            name, str(len(by_task)), str(mn), f"{fmt_pct(c / n)} [{fmt_pct(lo)}, {fmt_pct(hi)}]", score_txt,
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
    extra = f" {chain_failed} result(s) failed chain verification (tampered or missing replay files) and are excluded too." if chain_failed else ""
    sub_rej = f" {submissions_rejected} rejected outside submission(s) are excluded from the ranking." if submissions_rejected else ""
    sub_unv = f" {submissions_unverified} unverified or non-ranking-eligible outside submission(s) are excluded from the ranking." if submissions_unverified else ""
    return f"{pd} public-dev and {legacy} legacy (salted, no provenance or chain) results are listed in the tables below but excluded from the ranking.{leak_part}{extra}{sub_rej}{sub_unv}"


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


def render_markdown(overall: Table, matrix: Table, stale_count: int = 0, trials: tuple[list[str], list[list[str]], int] | None = None,
                    gate: list[Condition] | None = None, ranking: Table | None = None, note: str = "") -> str:
    head = ""
    if gate is not None:
        banner = banner_text(gate)
        if banner:
            head += f"> **{banner}**\n\n"
            head += "\n".join(f"- {'met' if c.met else 'UNMET'}: {c.label}" for c in gate) + "\n\n"
    if ranking is not None:
        head += "## Ranking (eligible results only)\n\n"
        head += markdown_table(ranking) + "\n" if ranking[1] else "_No ranking-eligible results yet (needs salted held-out seeds, provenance and a hash chain)._\n"
        head += f"\n_{note} Pass rate: pooled solved / complete trials with the Wilson 95% interval; mean score: normal-approximation 95% interval._\n\n"
    body = f"# Leaderboard\n\n{head}## Overall\n\n{markdown_table(overall)}\n\n_{INCOMPLETE_NOTE}_\n\n## Per task\n\n{markdown_table(matrix)}\n"
    if trials is not None and trials[1]:
        body += f"\n## Trials\n\n{markdown_table((trials[0], trials[1]))}\n\n_{trials_note(trials[2])}_\n"
    if stale_count > 0:
        body += f"\n_{stale_count} run(s) were graded under older or unknown task rules; run `robocoder regrade` to rescore them._\n"
    return body


def render_html(overall: Table, matrix: Table, trials: tuple[list[str], list[list[str]], int] | None = None, gate_text: str = "") -> str:
    css = (
        "body{font-family:sans-serif;margin:2em auto;max-width:60em;padding:0 1em}"
        "table{border-collapse:collapse;margin-bottom:2em}"
        "th,td{border:1px solid #ccc;padding:.3em .7em;text-align:left}th{background:#f3f3f3}"
    )
    return (
        f"<!doctype html>\n<html><head><meta charset=\"utf-8\"><title>robocoder leaderboard</title>"
        f"<style>{css}</style></head><body>\n<h1>Leaderboard</h1>\n"
        + (f"<p><strong>{html.escape(gate_text)}</strong></p>\n" if gate_text else "")
        + f"<h2>Overall</h2>\n{html_table(overall)}\n<p>{html.escape(INCOMPLETE_NOTE)}</p>\n"
        f"<h2>Per task</h2>\n{html_table(matrix)}\n"
        + (f"<h2>Trials</h2>\n{html_table((trials[0], trials[1]))}\n<p>{html.escape(trials_note(trials[2]))}</p>\n" if trials and trials[1] else "")
        + "</body></html>\n"
    )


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


def generate(
    results_dir: Path,
    markdown_path: Path,
    html_path: Path,
    audit_ok: bool | None = None,
    audit_detail: str = "",
    readme_path: Path | None = None,
    verify: bool = False,
    *,
    submissions_dir: Path | None = None,
    verdicts_path: Path | None = None,
) -> list[RunResult]:
    runs = load_results(results_dir)
    checked, chain_failed = verify_runs(runs, results_dir)  # tampered or missing replays drop out of the gate and ranking
    sub_verdicts, sub_rejected, sub_unverified = resolve_submission_verdicts(submissions_dir, verdicts_path)
    verify_ok, verify_detail = None, ""
    if verify:  # re-run every published row (chain + replay); slow, so opt-in for library callers, default on in the CLI
        from robocoder.verify import verify_published

        verify_ok, verify_detail = verify_published(runs, results_dir)
    gate = conditions(checked, audit_ok, audit_detail, verify_ok, verify_detail)
    overall, matrix = tables(runs)
    trials = trials_table(runs)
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
            ranking=ranking_table(checked, verdicts=sub_verdicts if sub_verdicts else None),
            note=excluded_note(
                checked,
                chain_failed,
                submissions_rejected=sub_rejected,
                submissions_unverified=sub_unverified,
            ),
        )
    )
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text(render_html(overall, matrix, trials, banner_text(gate)))
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / GATE_NAME).write_text(to_strict_json({"audit_ok": audit_ok, "audit_detail": audit_detail, "verify_ok": verify_ok, "verify_detail": verify_detail}))
    (results_dir / INDEX_NAME).write_text(to_strict_json([asdict(r) for r in runs]))
    return runs
