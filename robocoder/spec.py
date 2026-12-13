"""CustomTaskSpec: typed, validated, deterministic task spec for the playground (design: docs/design/playground.md, slice 2).

Untrusted input (e.g. LLM output) is only ever parsed through CustomTaskSpec.from_json; nothing here executes spec content.
First cut: one rig (arm_reach), one goal family ("reach"). No files are written.
"""

from __future__ import annotations

import hashlib
import json
import math
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import mujoco
import numpy as np

SUPPORTED_RIGS = ("arm_reach",)
SUPPORTED_GOALS = ("reach",)
TOLERANCE_RANGE = (0.01, 0.2)  # metres
TIME_LIMIT_RANGE = (1.0, 30.0)  # seconds
WORKSPACE_MARGIN = 0.02  # target must be this far inside the reachable annulus
PLANE_TOL = 1e-9  # arm_reach is planar (x-z); target y must be 0
GATE_SEEDS = (0, 1, 2, 3, 4)
SAFETY_TOML = Path(__file__).parent / "tasks" / "arm_reach" / "safety.toml"

_KEYS = {"rig", "goal", "target", "tolerance", "time_limit"}


class SpecError(ValueError):
    """The spec is malformed, out of bounds, or trivially satisfied."""


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _num(v: Any, name: str) -> float:
    if not _is_number(v):
        raise SpecError(f"{name} must be a number, got {type(v).__name__}")
    try:
        f = float(v)
    except OverflowError:
        raise SpecError(f"{name} must be finite, got an out-of-range number") from None
    if not math.isfinite(f):
        raise SpecError(f"{name} must be finite, got {v!r}")
    return f + 0.0  # -0.0 + 0.0 == 0.0: canonical zero


@lru_cache(maxsize=1)
def arm_workspace() -> tuple[float, float]:
    """(r_min, r_max): reachable radius of the end effector from the shoulder, derived from the arm_reach scene.

    r_max = l1 + l2; r_min comes from the elbow joint limit (law of cosines). The shoulder is unlimited, so the
    reachable set is the full annulus in the x-z plane.
    """
    from robocoder.tasks.arm_reach.task import TASK

    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    l1 = float(np.linalg.norm(model.body("link2").pos))
    l2 = float(np.linalg.norm(model.site("ee").pos))
    elbow_max = float(np.max(np.abs(model.joint("elbow").range)))
    r_max = l1 + l2
    r_min = math.sqrt(max(l1 * l1 + l2 * l2 + 2 * l1 * l2 * math.cos(elbow_max), 0.0)) if elbow_max < math.pi else abs(l1 - l2)
    return r_min, r_max


@lru_cache(maxsize=1)
def safety_ee_bounds() -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """(lo, hi) corners of the end-effector region the safety envelope allows: ee_box clipped above table_z."""
    data = tomllib.loads(SAFETY_TOML.read_text(encoding="utf-8"))
    lo = [float(v) for v in data["ee_box_min"]]
    hi = [float(v) for v in data["ee_box_max"]]
    lo[2] = max(lo[2], float(data["table_z"]))
    return (lo[0], lo[1], lo[2]), (hi[0], hi[1], hi[2])


@dataclass(frozen=True)
class CustomTaskSpec:
    target: tuple[float, float, float]
    tolerance: float
    time_limit: float
    rig: str = "arm_reach"
    goal: str = "reach"

    def __post_init__(self) -> None:
        if self.rig not in SUPPORTED_RIGS:
            raise SpecError(f"unsupported rig {self.rig!r}; supported: {list(SUPPORTED_RIGS)}")
        if self.goal not in SUPPORTED_GOALS:
            raise SpecError(f"unsupported goal {self.goal!r}; supported: {list(SUPPORTED_GOALS)}")
        if not isinstance(self.target, (tuple, list)) or len(self.target) != 3:
            raise SpecError("target must be a list of 3 numbers [x, y, z]")
        t = tuple(_num(c, f"target[{i}]") for i, c in enumerate(self.target))
        if abs(t[1]) <= PLANE_TOL:
            t = (t[0], 0.0, t[2])  # snap in-tolerance y so equivalent specs hash identically
        tol = _num(self.tolerance, "tolerance")
        tl = _num(self.time_limit, "time_limit")
        object.__setattr__(self, "target", t)
        object.__setattr__(self, "tolerance", tol)
        object.__setattr__(self, "time_limit", tl)
        if not TOLERANCE_RANGE[0] <= tol <= TOLERANCE_RANGE[1]:
            raise SpecError(f"tolerance {tol} out of range {list(TOLERANCE_RANGE)} m")
        if not TIME_LIMIT_RANGE[0] <= tl <= TIME_LIMIT_RANGE[1]:
            raise SpecError(f"time_limit {tl} out of range {list(TIME_LIMIT_RANGE)} s")
        if abs(t[1]) > PLANE_TOL:
            raise SpecError(f"target y must be 0 (arm_reach moves in the x-z plane), got {t[1]}")
        r_min, r_max = arm_workspace()
        r = math.hypot(t[0], t[2])
        lo, hi = r_min + WORKSPACE_MARGIN, r_max - WORKSPACE_MARGIN
        if not lo <= r <= hi:
            raise SpecError(f"target is {r:.3f} m from the shoulder; reachable band is [{lo:.3f}, {hi:.3f}] m")
        box_lo, box_hi = safety_ee_bounds()
        for i, axis in enumerate("xyz"):
            if i == 1:
                continue  # y is pinned to 0 by the plane check
            if not box_lo[i] + WORKSPACE_MARGIN <= t[i] <= box_hi[i] - WORKSPACE_MARGIN:
                raise SpecError(
                    f"target {axis}={t[i]:g} is outside the safety envelope's end-effector region "
                    f"[{box_lo[i] + WORKSPACE_MARGIN:.3f}, {box_hi[i] - WORKSPACE_MARGIN:.3f}] m"
                )

    @staticmethod
    def from_json(text: str) -> CustomTaskSpec:
        if not isinstance(text, str):
            raise SpecError(f"spec must be a JSON string, got {type(text).__name__}")

        def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            keys = [k for k, _ in pairs]
            dups = sorted({k for k in keys if keys.count(k) > 1})
            if dups:
                raise SpecError(f"duplicate keys: {dups}")
            return dict(pairs)

        def _bad_constant(c: str) -> Any:
            raise SpecError(f"non-finite number {c} not allowed")

        try:
            d = json.loads(text, parse_constant=_bad_constant, object_pairs_hook=_pairs)
        except json.JSONDecodeError as e:
            raise SpecError(f"invalid JSON: {e}") from None
        except (ValueError, TypeError, RecursionError) as e:  # e.g. >4300-digit ints
            if isinstance(e, SpecError):
                raise
            raise SpecError(f"invalid JSON: {e}") from None
        if not isinstance(d, dict):
            raise SpecError("spec must be a JSON object")
        unknown = sorted(set(d) - _KEYS)
        if unknown:
            raise SpecError(f"unknown keys: {unknown}")
        missing = sorted(_KEYS - set(d))
        if missing:
            raise SpecError(f"missing keys: {missing}")
        for k in ("rig", "goal"):
            if not isinstance(d[k], str):
                raise SpecError(f"{k} must be a string, got {type(d[k]).__name__}")
        if not isinstance(d["target"], list) or len(d["target"]) != 3:
            raise SpecError("target must be a list of 3 numbers [x, y, z]")
        return CustomTaskSpec(
            target=tuple(d["target"]), tolerance=d["tolerance"], time_limit=d["time_limit"], rig=d["rig"], goal=d["goal"]
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "rig": self.rig,
            "goal": self.goal,
            "target": list(self.target),
            "tolerance": self.tolerance,
            "time_limit": self.time_limit,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), allow_nan=False)


def spec_hash(spec: CustomTaskSpec) -> str:
    """sha256 of the canonical JSON (sorted keys, no whitespace, floats normalised)."""
    return hashlib.sha256(spec.to_json().encode()).hexdigest()


def _fmt(v: float) -> str:
    """Plain decimal (never scientific notation), trailing zeros trimmed, no '-0'."""
    out = f"{v:.9f}".rstrip("0").rstrip(".")
    return "0" if out in ("", "-0") else out


def render_english(spec: CustomTaskSpec) -> str:
    from robocoder.tasks.arm_reach import task as T

    x, y, z = (_fmt(c) for c in spec.target)
    limit = _fmt(spec.time_limit)
    unit = "second" if limit == "1" else "seconds"
    return (
        f"Move the 2-link arm's end effector to within {_fmt(spec.tolerance)} m of the point ({x}, {y}, {z}) m "
        f"and hold it there, moving slower than {_fmt(T.SPEED_TOL)} m/s for {_fmt(T.HOLD_TIME)} s, "
        f"all within {limit} {unit}."
    )


def zero_action_satisfies(spec: CustomTaskSpec, seed: int) -> bool:
    """Simulate the real arm_reach scene/reset with the spec's target and an all-zero action; True if the goal is met.

    Goal met = end effector within spec.tolerance of the target and slower than the task's SPEED_TOL, continuously for
    the task's HOLD_TIME, at any point before spec.time_limit (the same settle rule arm_reach.check uses).
    """
    from robocoder.tasks.arm_reach import task as T

    model = mujoco.MjModel.from_xml_path(str(T.TASK.xml_path))
    data = mujoco.MjData(model)
    T.reset(model, data, np.random.default_rng(seed))
    data.mocap_pos[0] = spec.target
    mujoco.mj_forward(model, data)
    substeps = max(1, round(1.0 / (T.TASK.control_hz * model.opt.timestep)))
    target = np.array(spec.target)
    jacp = np.zeros((3, model.nv))
    streak_start = None
    max_steps = round(spec.time_limit * T.TASK.control_hz)  # same step budget as episode.py
    for k in range(max_steps + 1):
        t = k / T.TASK.control_hz
        mujoco.mj_jacSite(model, data, jacp, None, model.site("ee").id)
        dist = float(np.linalg.norm(data.site("ee").xpos - target))
        speed = float(np.linalg.norm(jacp @ data.qvel))
        if dist < spec.tolerance and speed < T.SPEED_TOL:
            streak_start = t if streak_start is None else streak_start
            if t - streak_start >= T.HOLD_TIME - 1e-9:
                return True
        else:
            streak_start = None
        data.ctrl[:] = 0.0
        for _ in range(substeps):
            mujoco.mj_step(model, data)
    return False


def validate_gate(spec: CustomTaskSpec) -> None:
    """Reject specs a do-nothing controller would pass (checked over GATE_SEEDS). Raises SpecError."""
    for seed in GATE_SEEDS:
        if zero_action_satisfies(spec, seed):
            raise SpecError(f"trivially satisfied: a zero-action controller meets the goal at reset seed {seed}")
