"""Pick the moments of an episode worth a feedback frame: first contact, contact lost (drop), first actuator
limit hit, and the failure itself (fall or other). Pure functions over history and commands; bounded output."""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

MAX_EVENTS = 4  # events that get their own frame; the rest of the 6-frame sheet is filled with evenly spaced frames
SAT_TOL = 1e-9
FALL_WORDS = ("fell", "fall", "tip", "body_contact", "height", "tilt")


def _contact_active(obs: Mapping[str, Any]) -> bool:
    """True when any observation whose name contains 'contact' is non-zero (scalar or short vector)."""
    for key, val in obs.items():
        if "contact" not in key:
            continue
        try:
            vals = [float(x) for x in (val if hasattr(val, "__iter__") else [val])]
        except (TypeError, ValueError):
            continue
        if any(math.isfinite(v) and v != 0.0 for v in vals):
            return True
    return False


def detect_events(
    history: Sequence[Any],
    commands: Sequence[Sequence[float]],
    action_range: tuple[float, float],
    failure_reason: str | None,
    failed: bool,
) -> list[dict[str, Any]]:
    """Events sorted by step, at most MAX_EVENTS, each {kind, step, t, detail}. history index == simulation step."""
    if not history:
        return []
    found: list[dict[str, Any]] = []

    def add(kind: str, step: int, detail: str) -> None:
        found.append({"kind": kind, "step": step, "t": round(float(history[step].t), 4), "detail": detail})

    active = [_contact_active(s.obs) for s in history]
    first = next((i for i in range(len(active)) if active[i] and (i == 0 or not active[i - 1])), None)
    if first is not None:
        add("first_contact", first, "a contact signal became non-zero")
        lost = next((i for i in range(first + 1, len(active)) if not active[i]), None)
        if lost is not None:
            add("contact_lost", lost, "contact signal returned to zero (drop or release)")
    lo, hi = action_range
    for i, cmd in enumerate(commands):
        if any(math.isfinite(float(v)) and (float(v) >= hi - SAT_TOL or float(v) <= lo + SAT_TOL) for v in cmd):
            add("first_limit", min(i, len(history) - 1), f"command first at the {lo:g}..{hi:g} action limit")
            break
    if failed and failure_reason not in ("anti_cheat", "cancelled"):
        reason = failure_reason or "failed"
        kind = "fall" if any(w in reason for w in FALL_WORDS) else "failure"
        add(kind, len(history) - 1, reason)
    # the failure always survives truncation; the other events keep chronological priority
    found.sort(key=lambda e: e["step"])
    if len(found) > MAX_EVENTS:
        keep = found[-1:] if found[-1]["kind"] in ("fall", "failure") else []
        found = found[: MAX_EVENTS - len(keep)] + keep
    return found


def events_markdown(events: Sequence[Mapping[str, Any]] | None) -> list[str]:
    if not events:
        return []
    return ["Events: " + "; ".join(f"{e['kind']} at step {e['step']} (t={e['t']:.2f} s)" for e in events) + "."]
