"""Plain-English explanation of one attempt: why it failed and what changed since the previous attempt.

Deterministic templates over typed failure codes, seed results and diagnostics (no LLM). Pure functions,
bounded output (at most two sentences, plus one for held-out), so it is safe to store in results/index.json
and to put at the top of FEEDBACK.md. Never includes controller stderr or free-form messages (those can
carry secrets); only codes, counts and numbers.
"""

from __future__ import annotations

import math
import re
from typing import Any, Mapping, Sequence

REASON_LABELS: dict[str, str] = {
    "timeout": "ran out of time before reaching the goal",
    "pole_fell": "the pole fell over",
    "not_upright": "did not get upright",
    "cart_out_of_range": "the cart left the track",
    "body_contact": "the body hit the ground or an obstacle",
    "torso_pitch": "the torso tilted too far",
    "torso_pitch_rate": "the torso tipped too fast",
    "torso_too_low": "the torso dropped too low",
    "controller_exception": "the controller crashed with an error",
    "step_timeout": "the controller took too long to answer a step",
    "wall_timeout": "the whole episode took too long in real time",
    "memory_limit": "the controller used too much memory",
    "bad_action": "the controller returned an invalid action (wrong length or not numbers)",
    "aborted": "the controller process stopped unexpectedly",
    "cancelled": "the run was stopped",
    "anti_cheat": "the anti-cheat check flagged the controller",
    "heldout_failed": "it passed the visible seeds but failed on hidden seeds",
    "agent_failed": "the coding agent's call failed",
    "agent_error": "the coding agent kept erroring",
    "agent_limit": "the coding agent hit a usage or rate limit",
    "controller_unreadable": "controller.py could not be read",
    "safety_nonfinite": "the controller sent NaN or infinite commands",
    "safety_joint_limit": "a joint went past its limit",
    "safety_vel_limit": "a joint moved faster than allowed",
    "safety_watchdog": "the controller stopped sending commands in time",
    "safety_estop": "an emergency stop was triggered",
    "safety_sustained_clamp": "commands were clamped by the safety filter for too long",
    "safety_workspace": "the end effector left the allowed workspace",
    "safety_floor": "the end effector hit the floor",
}


def reason_label(code: str | None) -> str:
    """Plain-English label for a failure code; unknown codes fall back to the code with spaces."""
    if not code:
        return "no failure"
    if code in REASON_LABELS:
        return REASON_LABELS[code]
    return re.sub(r"[^a-z0-9 ]", "", str(code).lower().replace("_", " "))[:40] or "an unknown problem"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _seed_codes(seeds: Sequence[Any]) -> dict[str, int]:
    out: dict[str, int] = {}
    for s in seeds:
        if not s.passed:
            code = s.failure_reason or "failed"
            out[code] = out.get(code, 0) + 1
    return out


def attempt_summary(seeds: Sequence[Any], score: float | None = None) -> dict[str, Any]:
    """Compact comparable summary of one evaluation (what the next attempt is compared against)."""
    steps = []
    for s in seeds:
        ff = (s.diagnostics or {}).get("first_failure") if not s.passed else None
        t = ff.get("t") if isinstance(ff, dict) else None
        if isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t):
            steps.append(t)
    return {
        "passed": sum(1 for s in seeds if s.passed), "total": len(seeds),
        "codes": _seed_codes(seeds), "score": score,
        "mean_fail_t": round(sum(steps) / len(steps), 2) if steps else None,
    }


def _worst_clipping(seeds: Sequence[Any]) -> float:
    worst = 0.0
    for s in seeds:
        clip = (s.diagnostics or {}).get("clipping")
        for c in (clip.values() if isinstance(clip, dict) else ()):
            f = c.get("fraction") if isinstance(c, dict) else None
            if isinstance(f, (int, float)) and math.isfinite(f):
                worst = max(worst, float(f))
    return worst


def _top(codes: Mapping[str, int]) -> str:
    return sorted(codes.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


def _delta(cur: Mapping[str, Any], prev: Mapping[str, Any] | None, changed_lines: int | None) -> str:
    if prev is None:
        return ""
    prev = {"passed": 0, "total": 0, "codes": {}, **prev}
    cp, pp, n = cur["passed"], prev["passed"], cur["total"]
    if changed_lines == 0:
        return "The controller was unchanged from the previous attempt."
    if cp > pp:
        out = f"Progress: {cp}/{n} seeds pass now, up from {pp}/{prev['total']}."
    elif cp < pp:
        out = f"Regression: {cp}/{n} seeds pass now, down from {pp}/{prev['total']}."
    else:
        out = f"Still {cp}/{n} seeds passing, same as before."
        ps, cs = prev.get("score"), cur.get("score")
        if isinstance(ps, (int, float)) and isinstance(cs, (int, float)) and abs(cs - ps) >= 0.02:
            out += f" Partial credit {'rose' if cs > ps else 'fell'} from {ps:.2f} to {cs:.2f}."
        elif cur["codes"] and prev["codes"] and _top(cur["codes"]) != _top(prev["codes"]):
            out += f" The main failure changed from \"{_top(prev['codes'])}\" to \"{_top(cur['codes'])}\"."
        else:
            ft, pt = cur.get("mean_fail_t"), prev.get("mean_fail_t")
            if ft is not None and pt is not None and abs(ft - pt) >= 0.05:
                out += f" Failures now happen {'later' if ft > pt else 'earlier'} (t={ft:.2f} s vs {pt:.2f} s)."
    return out


def explain_attempt(
    seeds: Sequence[Any],
    previous: Mapping[str, Any] | None = None,
    *,
    score: float | None = None,
    heldout_failed: int | None = None,
    heldout_total: int | None = None,
    changed_lines: int | None = None,
) -> str:
    """One or two sentences (three with a held-out failure): why it failed, and what changed vs `previous`."""
    cur = attempt_summary(seeds, score)
    n, cp = cur["total"], cur["passed"]
    if n == 0:
        return "No seeds were evaluated for this attempt."
    if cp == n and not heldout_failed:
        why = f"All {n} seeds passed" + (" and the hidden seeds passed too." if heldout_total else ".")
    elif cp == n:
        why = (f"All {n} visible seeds passed, but {heldout_failed} of {heldout_total} hidden seeds failed, "
               "so the controller does not generalise yet.")
    else:
        codes = cur["codes"]
        top = _top(codes)
        why = f"{cp} of {n} seeds passed; {_plural(n - cp, 'seed')} failed because {reason_label(top)}"
        if codes[top] < n - cp:
            others = [c for c in sorted(codes) if c != top]
            why += f" (also: {', '.join(reason_label(c) for c in others[:2])})"
        why += "."
        if top == "timeout" and _worst_clipping(seeds) >= 0.5:
            why += " The actuators sat at their limit for most steps, so the controller may be saturating."
        elif cur["mean_fail_t"] is not None and top not in ("timeout", "cancelled"):
            why += f" Failures began around t={cur['mean_fail_t']:.2f} s."
    return " ".join(x for x in (why, _delta(cur, previous, changed_lines)) if x)


def explain_agent_error(reason: str, consecutive: int | None = None) -> str:
    """Explanation for an attempt that never reached evaluation."""
    out = f"No evaluation this attempt: {reason_label(reason)}."
    if reason == "agent_limit":
        out += " The run stopped; try again after the limit resets."
    elif consecutive:
        out += f" That is {_plural(consecutive, 'failed call')} in a row."
    return out


def count_changed_lines(diff: str) -> int:
    """Added/removed lines in a unified diff (skips the ---/+++ file headers only, not content like `--x`)."""
    n, in_hunk = 0, False
    for ln in diff.splitlines():
        if ln.startswith("@@"):
            in_hunk = True
        elif in_hunk and ln[:1] in ("+", "-"):
            n += 1
    return n
