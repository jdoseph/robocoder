"""Harness-side attempt memory (roadmap A3/A4): pick the best attempt to fork from and write a deterministic lessons file.

Both are derived only from what the agent has already been shown (visible-seed reports, attempt messages); no held-out
seed, salt or trajectory reaches LESSONS.md. Held-out does influence which attempt is "best" (visible-passing attempts
rank by held-out pass rate) and the aggregate "failed X of N held-out" message is repeated per attempt; scores shown are
visible-only. No model is involved, so the same attempts always give the same text.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from robocoder.types import EpisodeReport

LESSONS_FILE = "LESSONS.md"
MAX_LESSON_ATTEMPTS = 12
CLIP_WARN_FRACTION = 0.5


@dataclass(frozen=True)
class AttemptMemo:
    """What the harness remembers about one evaluated attempt."""

    attempt: int
    passed: bool
    score: float | None
    rank: float
    reasons: tuple[str, ...]
    message: str
    code: str
    report: EpisodeReport
    eval_dir: object  # Path of the attempt's eval dir (feedback source)
    heldout_pass_rate: float | None = None
    lines_changed: int = 0
    notes: tuple[str, ...] = field(default_factory=tuple)


def rank_value(report: EpisodeReport, score: float | None, heldout_pass_rate: float | None) -> float:
    """Comparable quality of an attempt, from visible-seed data only (`score` is the visible-seed mean; the attempt score
    blends in held-out scores, so it is never passed here). Scored tasks rank by `score`, unscored ones by the fraction of
    visible seeds passed. Once every visible seed passes, 1 + the held-out pass rate (a number FEEDBACK.md already gives as
    "failed X of N") ranks above any visible failure."""
    if report.passed:
        return 1.0 + (heldout_pass_rate if heldout_pass_rate is not None else 0.0)
    if score is not None:
        return float(score)
    n = len(report.seeds) or 1
    return sum(1 for s in report.seeds if s.passed) / n


def best_memo(memos: list[AttemptMemo]) -> AttemptMemo | None:
    """Highest rank; a tie goes to the later attempt (its feedback is the freshest)."""
    best: AttemptMemo | None = None
    for m in memos:
        if best is None or m.rank >= best.rank:
            best = m
    return best


def _first_failing_diag(report: EpisodeReport) -> list[str]:
    failing = next((s for s in report.seeds if not s.passed and s.diagnostics), None)
    out: list[str] = []
    if failing is None:
        return out
    diag = failing.diagnostics or {}
    ff = diag.get("first_failure")
    if ff:
        out.append(f"first failure at step {ff.get('step')}, t={ff.get('t')} s ({ff.get('reason') or 'failed'})")
    for name, c in (diag.get("clipping") or {}).items():
        if isinstance(c, dict) and c.get("fraction", 0) >= CLIP_WARN_FRACTION:
            out.append(f"{name} was at the action limit {c['fraction'] * 100:.0f}% of steps (saturated)")
    return out


def attempt_notes(report: EpisodeReport) -> tuple[str, ...]:
    return tuple(_first_failing_diag(report))


def fork_note(best: AttemptMemo, latest: AttemptMemo) -> str:
    """Top of FEEDBACK.md: tell the agent which attempt controller.py and the feedback below come from."""
    sc = f" (score {best.score:.2f})" if best.score is not None else ""
    if best.attempt == latest.attempt:
        return f"Your latest attempt (attempt {best.attempt}) is also your best so far{sc}; controller.py is that attempt. See LESSONS.md for the history.\n\n"
    lsc = f", score {latest.score:.2f}" if latest.score is not None else ""
    return (f"controller.py was reset to your BEST attempt so far, attempt {best.attempt}{sc}, not your latest "
            f"(attempt {latest.attempt}{lsc}, which did not beat it). The feedback below is for attempt {best.attempt}. "
            f"Improve on it; do not patch attempt {latest.attempt}. See LESSONS.md for what was tried.\n\n")


def build_lessons(memos: list[AttemptMemo], best: AttemptMemo | None) -> str:
    """Deterministic lessons file for the next attempt."""
    lines = ["# Lessons so far (written by the harness, not by a model)", ""]
    if not memos:
        return "\n".join(lines + ["No attempts evaluated yet.", ""])
    shown = memos[-MAX_LESSON_ATTEMPTS:]
    if len(memos) > len(shown):
        lines += [f"(showing the last {len(shown)} of {len(memos)} attempts)", ""]
    if best is not None:
        sc = f", score {best.score:.2f}" if best.score is not None else ""
        lines += [f"Current best: attempt {best.attempt}{sc}. controller.py starts from it.", ""]
    lines += ["| attempt | result | score | failure | lines changed |", "|---|---|---|---|---|"]
    for m in shown:
        res = "PASSED" if m.passed else "failed"
        sc = "-" if m.score is None else f"{m.score:.2f}"
        why = ", ".join(m.reasons) or "-"
        mark = " (best)" if best is not None and m.attempt == best.attempt else ""
        lines.append(f"| {m.attempt}{mark} | {res} | {sc} | {why} | {m.lines_changed} |")
    lines += ["", "## What happened", ""]
    for m in shown:
        lines.append(f"- Attempt {m.attempt}: {m.message}")
        for note in m.notes:
            lines.append(f"  - {note}")
        if best is not None and m.attempt != best.attempt and m.rank < best.rank:
            lines.append(f"  - scored below attempt {best.attempt}; do not repeat this change.")
    lines.append("")
    return "\n".join(lines)
