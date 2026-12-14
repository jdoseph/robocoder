"""Failure diagnostics for the coding agent: first-failure event, signal summary, actuator clipping report.

Pure functions over the episode history and the controller's commands; no I/O. Everything is bounded
(MAX_SIGNALS signals, MAX_VECTOR components per observation key, MAX_ACTUATORS actuators) and deterministic
(sorted keys, fixed number formatting), so the feedback text has a fixed upper size.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

MAX_SIGNALS = 16
MAX_VECTOR = 4  # vector observations longer than this are summarised by their norm only
MAX_ACTUATORS = 8
SAT_TOL = 1e-9


def _num(v: float) -> float | None:
    v = float(v)
    return round(v, 4) if math.isfinite(v) else None


def _signals(obs: Mapping[str, Any]) -> dict[str, float | None]:
    """Flatten one observation to named scalars: scalars as is, short vectors per component, long vectors as `key_norm`."""
    out: dict[str, float | None] = {}
    for key in sorted(obs):
        val = obs[key]
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            out[key] = _num(val)
            continue
        try:
            vec = [float(x) for x in val]
        except (TypeError, ValueError):
            continue
        if len(vec) <= MAX_VECTOR:
            for i, x in enumerate(vec):
                out[f"{key}[{i}]"] = _num(x)
        else:
            out[f"{key}_norm"] = _num(math.sqrt(sum(x * x for x in vec)))
    return out


def build_diagnostics(
    history: Sequence[Any],
    commands: Sequence[Sequence[float]],
    action_range: tuple[float, float],
    failure_reason: str | None,
    failed: bool,
) -> dict[str, Any] | None:
    """history: Samples (t, obs); commands: the controller's raw command per applied step."""
    if not history:
        return None
    lo, hi = action_range
    per_step = [_signals(s.obs) for s in history]
    names = sorted({k for row in per_step for k in row})[:MAX_SIGNALS]
    stats: dict[str, dict[str, float | None]] = {}
    for name in names:
        vals = [row[name] for row in per_step if row.get(name) is not None]
        if vals:
            stats[name] = {"min": min(vals), "max": max(vals), "final": per_step[-1].get(name)}
    actions: dict[str, dict[str, float | None]] = {}
    clipping: dict[str, dict[str, float | int]] = {}
    if commands:
        dim = min(len(commands[0]), MAX_ACTUATORS)
        for j in range(dim):
            col = [float(c[j]) for c in commands if len(c) > j]
            fin = [v for v in col if math.isfinite(v)]
            if not fin:
                continue
            actions[f"u[{j}]"] = {"min": _num(min(fin)), "max": _num(max(fin)), "final": _num(col[-1])}
            at_lim = sum(1 for v in col if math.isfinite(v) and (v >= hi - SAT_TOL or v <= lo + SAT_TOL))
            clipping[f"u[{j}]"] = {"steps": len(col), "at_limit": at_lim, "fraction": round(at_lim / len(col), 4)}
    diag: dict[str, Any] = {"signals": stats, "actions": actions, "clipping": clipping, "action_range": [lo, hi]}
    if failed and failure_reason != "anti_cheat":
        last = history[-1]
        diag["first_failure"] = {
            "step": len(history) - 1,
            "t": round(float(last.t), 4),
            "reason": failure_reason,
            "state": dict(list(per_step[-1].items())[:MAX_SIGNALS]),
            "command": [_num(v) for v in commands[-1][:MAX_ACTUATORS]] if commands else None,
        }
    return diag


def _fmt(v: float | None) -> str:
    return "-" if v is None else f"{v:.4g}"


def diagnostics_markdown(diag: Mapping[str, Any] | None) -> list[str]:
    """Compact text block (list of lines) for FEEDBACK.md; empty when there is nothing to show."""
    if not diag:
        return []
    lines: list[str] = []
    ff = diag.get("first_failure")
    if ff:
        state = ", ".join(f"{k}={_fmt(v)}" for k, v in ff["state"].items())
        cmd = f"; last command [{', '.join(_fmt(v) for v in ff['command'])}]" if ff.get("command") else ""
        lines += [f"First failure: step {ff['step']}, t={ff['t']:.2f} s, {ff['reason'] or 'failed'}. State then: {state}{cmd}."]
    sig = diag.get("signals") or {}
    act = diag.get("actions") or {}
    if sig or act:
        lines += ["Signals (min / max / final):"]
        for name, s in {**sig, **act}.items():
            lines.append(f"- {name}: {_fmt(s['min'])} / {_fmt(s['max'])} / {_fmt(s['final'])}")
    clip = diag.get("clipping") or {}
    if clip:
        lo, hi = diag["action_range"]
        parts = ", ".join(f"{k} {c['fraction'] * 100:.1f}% ({c['at_limit']}/{c['steps']})" for k, c in clip.items())
        lines += [f"Actuator clipping (steps at the {lo:g}..{hi:g} limit): {parts}."]
    return lines
