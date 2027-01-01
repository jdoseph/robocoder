"""CustomTaskSpec: typed, validated, deterministic task spec for the playground (design: docs/design/playground.md, slice 2).

Untrusted input (e.g. LLM output) is only ever parsed through CustomTaskSpec.from_json; nothing here executes spec content.

Rigs: ``arm_reach`` (goal "reach") and ``block_push`` (goal "push"). arm_reach has no pushable object and cannot get one
without changing its task_hash/version, so push goals reuse the existing block_push rig. The success condition is a
closed AST of check terms (reached, within_limit, held_for, all, any), validated from JSON only and covered by the spec
hash. compile_task() builds a runnable TaskSpec in-process; the only files it writes are a temp dir (scene copy, README,
spec.json) so task_hash covers the spec. Custom tasks never enter robocoder.tasks.TASKS.

v2 (docs/TASKGEN.md section 3) adds rigs ``menagerie:<robot_id>``: 3-D points, props (``objects``), the goals in the
robot's manifest entry and the terms not_touched, above_height and upright. v1 specs keep their JSON and hashes.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import shutil
import tempfile
import threading
import time
import tomllib
import weakref
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

import mujoco
import numpy as np

from robocoder import menagerie_catalog as catalog
from robocoder.types import Sample, TaskSpec, Verdict

# rig -> goal family, subjects {name: (position obs key, velocity obs key)}, indices of the 3-D target forming the obs plane
RIGS: dict[str, dict[str, Any]] = {
    "arm_reach": {"goal": "reach", "subjects": {"ee": ("ee", "ee_vel")}, "plane": (0, 2)},
    "block_push": {
        "goal": "push",
        "subjects": {"block": ("block", "block_vel"), "pusher": ("pusher", "pusher_vel")},
        "plane": (0, 1),
    },
}
SUPPORTED_RIGS = tuple(RIGS)
TOLERANCE_RANGE = (0.01, 0.2)  # metres
TIME_LIMIT_RANGE = (1.0, 30.0)  # seconds
WORKSPACE_MARGIN = 0.02  # target must be this far inside the reachable annulus
PLANE_TOL = 1e-9  # the rigs are planar; the unused target axis must be 0
PUSH_TARGET_LIMIT = 0.3  # block_push reset samples goals within +-0.3 m (table is +-0.6 m)
GATE_SEEDS = (0, 1, 2, 3, 4)
SAFETY_TOML = Path(__file__).parent / "tasks" / "arm_reach" / "safety.toml"

TERM_OPS = ("reached", "within_limit", "held_for", "all", "any")
QUANTITIES = ("speed", "radius")
MAX_TERM_DEPTH = 4
MAX_TERM_NODES = 16
MAX_CHILDREN = 8
HELD_FOR_RANGE = (0.02, 10.0)  # seconds
AT_LIMIT = 2.0  # |coordinate| bound for explicit points, metres
LIMIT_MAX = 2.0
SUBJECT_NAMES = {"ee": "end effector", "block": "block", "pusher": "pusher"}

_KEYS = {"rig", "goal", "target", "tolerance", "time_limit"}
_OPTIONAL_KEYS = {"check", "randomize"}
_TERM_KEYS = {
    "reached": {"op", "subject", "at", "tol"},
    "within_limit": {"op", "subject", "quantity", "max"},
    "held_for": {"op", "term", "seconds"},
    "all": {"op", "terms"},
    "any": {"op", "terms"},
    # Menagerie rigs only:
    "not_touched": {"op", "subject", "other"},
    "above_height": {"op", "subject", "min_z"},
    "upright": {"op", "subject", "max_tilt_rad"},
}

# ---- v2: Menagerie rigs ----
MENAGERIE_PREFIX = "menagerie:"
MENAGERIE_TERM_OPS = (*TERM_OPS, "not_touched", "above_height", "upright")
MENAGERIE_TOLERANCE_RANGE = (0.01, 0.25)  # metres
TILT_RANGE = (0.05, 1.2)  # rad
MAX_OBJECTS = 4
OBJECT_SHAPES = {"box": 3, "sphere": 1, "cylinder": 2}  # shape -> MuJoCo half-sizes: [x, y, z], [r], [r, half height]
OBJECT_SIZE_RANGE = (0.005, 0.5)  # metres, per half-size
OBJECT_MASS_RANGE = (0.05, 5.0)  # kg
OBJECT_FRICTION_RANGE = (0.1, 1.5)
OBJECT_GOALS = ("push", "grasp_lift")  # goals about a movable object; the others are about the robot
START_TILT = (0.02, 0.05)  # rad, and START_SPEED in m/s: every episode starts a floating robot slightly off balance
START_SPEED = (0.05, 0.15)
START_JOINT_OFFSET = 0.05  # rad (or m), for robots with a fixed base
GATE_CPU_S = 10.0  # CPU seconds for all do-nothing rollouts of one Menagerie spec
_OBJECT_KEYS = {"name", "shape", "size", "pos", "mass", "friction", "movable"}
_OBJECT_NAME = re.compile(r"[a-z][a-z0-9_]{0,23}")


# Allowed [lo, hi] envelope per randomizable parameter (names and meaning: robocoder/randomize.py). Tighter than "anything
# positive" so a spec cannot request physics no reference could ever pass or that blows up the simulation.
RANDOMIZE_BOUNDS: dict[str, tuple[float, float]] = {
    "body_mass_scale": (0.5, 2.0),
    "geom_friction_scale": (0.5, 2.0),
    "joint_damping_scale": (0.5, 2.0),
    "actuator_gain_scale": (0.5, 2.0),
    "sensor_noise_q_std": (0.0, 0.01),
    "sensor_noise_qd_std": (0.0, 0.1),
    "latency_steps": (0, 2),
}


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


# ---- check terms (D6) -------------------------------------------------------------------------------------------
# A term is a plain dict with an "op". They are validated and normalised by _parse_term; nothing is ever eval'd.
#   reached      {op, subject, at: "target" | [a, b], tol}       |subject position - at| < tol (obs plane, metres)
#   within_limit {op, subject, quantity: speed|radius, max}      quantity <= max (m/s, or m from the plane origin)
#   held_for     {op, term, seconds}                             term true on every sample of the last `seconds`
#   all / any    {op, terms: [...]}                              conjunction / disjunction


#   Menagerie rigs only, where points are [x, y, z]:
#   not_touched  {op, subject, other: "floor" | object}          no contact between the two right now
#   above_height {op, subject, min_z}                            subject z >= min_z (metres)
#   upright      {op, subject, max_tilt_rad}                     angle between the subject's +z axis and up


@dataclass(frozen=True)
class _Menagerie:
    """What validation needs to know about a Menagerie rig: the manifest entry plus the spec's own objects."""

    robot: catalog.RobotEntry
    objects: tuple[dict[str, Any], ...] = ()
    has_target: bool = True

    @property
    def subjects(self) -> tuple[str, ...]:
        return (*self.robot.subjects, *(o["name"] for o in self.objects))

    @property
    def movable(self) -> tuple[str, ...]:
        return tuple(o["name"] for o in self.objects if o["movable"])

    @property
    def floor_z(self) -> float:
        return _floor_z(self.robot)

    def contact_pairs(self) -> list[tuple[str, str]]:
        """(subject, other) pairs that can touch. MuJoCo reports no contact between two fixed things."""
        fixed = {"floor", *(o["name"] for o in self.objects if not o["movable"])}
        return [(a, b) for a in self.subjects for b in ("floor", *(o["name"] for o in self.objects))
                if a != b and not (a in fixed and b in fixed)]

    def obs_keys(self) -> list[str]:
        return [*(f"{s}_{k}" for s in self.subjects for k in ("pos", "vel", "quat")),
                *(f"contact_{a}_{b}" for a, b in self.contact_pairs())]

    def point(self, raw: Any, path: str, on_floor: bool) -> list[float]:
        """A 3-D point in the robot's workspace; `on_floor` lets it go down to the floor (for objects)."""
        if not isinstance(raw, (list, tuple)) or len(raw) != 3:
            raise SpecError(f"{path} must be a list of 3 numbers [x, y, z]")
        p = [_num(c, f"{path}[{i}]") for i, c in enumerate(raw)]
        lo, hi = list(self.robot.workspace_box["min"]), self.robot.workspace_box["max"]
        if on_floor:
            lo[2] = min(lo[2], self.floor_z)
        if not all(a <= c <= b for a, c, b in zip(lo, p, hi)):
            raise SpecError(f"{path} {p} is outside the robot's workspace: min {lo}, max {list(hi)} m")
        return p


def _floor_z(robot: catalog.RobotEntry) -> float:
    return min(0.0, robot.workspace_box["min"][2])  # where menagerie_scene.write_scene puts the floor


def _menagerie_robot(rig: Any) -> catalog.RobotEntry | None:
    """The manifest entry of a ``menagerie:<robot_id>`` rig, None for a built-in rig."""
    if not isinstance(rig, str) or not rig.startswith(MENAGERIE_PREFIX):
        return None
    try:
        return catalog.get_robot(rig.removeprefix(MENAGERIE_PREFIX))
    except catalog.ManifestError as e:
        raise SpecError(f"rig: {e}") from None


def _in_range(v: Any, path: str, bounds: tuple[float, float], unit: str = "") -> float:
    f = _num(v, path)
    if not bounds[0] <= f <= bounds[1]:
        raise SpecError(f"{path} {f:g} out of range {list(bounds)}{unit and ' ' + unit}")
    return f


def _bottom(o: dict[str, Any]) -> float:
    return o["pos"][2] - o["size"][-1]  # the last half-size is the vertical one for every shape


def _parse_objects(raw: Any, robot: catalog.RobotEntry) -> tuple[dict[str, Any], ...]:
    if not isinstance(raw, (list, tuple)) or len(raw) > MAX_OBJECTS:
        raise SpecError(f"objects must be a list of at most {MAX_OBJECTS} objects")
    out: list[dict[str, Any]] = []
    taken = {"floor", "target", *robot.subjects}
    for i, o in enumerate(raw):
        path = f"objects[{i}]"
        if not isinstance(o, dict):
            raise SpecError(f"{path} must be a JSON object, got {type(o).__name__}")
        if unknown := sorted(set(o) - _OBJECT_KEYS):
            raise SpecError(f"{path}: unknown keys {unknown}")
        if missing := sorted(_OBJECT_KEYS - set(o)):
            raise SpecError(f"{path}: missing keys {missing}")
        name, shape, size = o["name"], o["shape"], o["size"]
        if not isinstance(name, str) or not _OBJECT_NAME.fullmatch(name) or name in taken:
            raise SpecError(f"{path}.name {name!r} must match {_OBJECT_NAME.pattern} and not repeat {sorted(taken)}")
        taken.add(name)
        if not isinstance(shape, str) or shape not in OBJECT_SHAPES:
            raise SpecError(f"{path}.shape must be one of {list(OBJECT_SHAPES)}, got {shape!r}")
        if not isinstance(size, (list, tuple)) or len(size) != OBJECT_SHAPES[shape]:
            raise SpecError(f"{path}.size of a {shape} must be a list of {OBJECT_SHAPES[shape]} half-sizes")
        if not isinstance(o["movable"], bool):
            raise SpecError(f"{path}.movable must be true or false")
        obj = {
            "name": name, "shape": shape,
            "size": [_in_range(v, f"{path}.size[{j}]", OBJECT_SIZE_RANGE, "m") for j, v in enumerate(size)],
            "pos": _Menagerie(robot).point(o["pos"], f"{path}.pos", on_floor=True),
            "mass": _in_range(o["mass"], f"{path}.mass", OBJECT_MASS_RANGE, "kg"),
            "friction": _in_range(o["friction"], f"{path}.friction", OBJECT_FRICTION_RANGE),
            "movable": o["movable"],
        }
        if _bottom(obj) < _floor_z(robot) - 1e-9:
            raise SpecError(f"{path}: {name} starts below the floor (z = {_floor_z(robot):g} m)")
        out.append(obj)
    keys = _Menagerie(robot, tuple(out)).obs_keys()
    if len(set(keys)) != len(keys):
        raise SpecError("objects: these names make observation keys ambiguous; use simpler names")
    return tuple(out)


def _parse_term(raw: Any, rig: str, path: str, depth: int, counter: list[int], m: _Menagerie | None = None) -> dict[str, Any]:
    if depth > MAX_TERM_DEPTH:
        raise SpecError(f"{path}: terms nested deeper than the depth limit {MAX_TERM_DEPTH}")
    counter[0] += 1
    if counter[0] > MAX_TERM_NODES:
        raise SpecError(f"check has too many terms (limit {MAX_TERM_NODES})")
    if not isinstance(raw, dict):
        raise SpecError(f"{path} must be a JSON object, got {type(raw).__name__}")
    op = raw.get("op")
    ops = MENAGERIE_TERM_OPS if m else TERM_OPS
    if not isinstance(op, str) or op not in ops:
        raise SpecError(f"{path}: unknown op {op!r}; allowed: {list(ops)}")
    allowed = _TERM_KEYS[op]
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise SpecError(f"{path}: unknown keys {unknown}")
    missing = sorted(allowed - set(raw))
    if missing:
        raise SpecError(f"{path}: missing keys {missing}")
    subjects = m.subjects if m else RIGS[rig]["subjects"]
    if "subject" in allowed:
        if not isinstance(raw["subject"], str) or raw["subject"] not in subjects:
            raise SpecError(f"{path}: subject must be one of {list(subjects)} for rig {rig}, got {raw['subject']!r}")
    if op == "reached":
        at = raw["at"]
        if m and at == "target" and not m.has_target:
            raise SpecError(f"{path}.at: this goal has no target; give a point [x, y, z]")
        if at == "target":
            pass
        elif m:
            at = m.point(at, f"{path}.at", on_floor=raw["subject"] not in m.robot.subjects)
        elif isinstance(at, list) and len(at) == 2:
            at = [_num(c, f"{path}.at[{i}]") for i, c in enumerate(at)]
            if any(abs(c) > AT_LIMIT for c in at):
                raise SpecError(f"{path}.at coordinates must be within +-{AT_LIMIT} m")
        else:
            raise SpecError(f'{path}.at must be "target" or a list of 2 numbers')
        tol = _num(raw["tol"], f"{path}.tol")
        lo, hi = MENAGERIE_TOLERANCE_RANGE if m else TOLERANCE_RANGE
        if not lo <= tol <= hi:
            raise SpecError(f"{path}.tol {tol} out of range {[lo, hi]} m")
        return {"op": op, "subject": raw["subject"], "at": at, "tol": tol}
    if op == "within_limit":
        if raw["quantity"] not in QUANTITIES:
            raise SpecError(f"{path}.quantity must be one of {list(QUANTITIES)}, got {raw['quantity']!r}")
        mx = _num(raw["max"], f"{path}.max")
        if not 0.0 < mx <= LIMIT_MAX:
            raise SpecError(f"{path}.max {mx} out of range (0, {LIMIT_MAX}]")
        return {"op": op, "subject": raw["subject"], "quantity": raw["quantity"], "max": mx}
    if op == "not_touched":
        others = ["floor", *(o["name"] for o in m.objects if o["name"] != raw["subject"])]
        if not isinstance(raw["other"], str) or raw["other"] not in others:
            raise SpecError(f"{path}.other must be one of {others}, got {raw['other']!r}")
        if (raw["subject"], raw["other"]) not in m.contact_pairs():
            raise SpecError(f"{path}: {raw['subject']} and {raw['other']} are both fixed and never touch")
        return {"op": op, "subject": raw["subject"], "other": raw["other"]}
    if op == "above_height":
        z = _num(raw["min_z"], f"{path}.min_z")
        top = m.robot.workspace_box["max"][2]
        if not m.floor_z < z <= top:
            raise SpecError(f"{path}.min_z {z:g} out of range ({m.floor_z:g}, {top:g}] m")
        return {"op": op, "subject": raw["subject"], "min_z": z}
    if op == "upright":
        return {"op": op, "subject": raw["subject"], "max_tilt_rad": _in_range(raw["max_tilt_rad"], f"{path}.max_tilt_rad", TILT_RANGE, "rad")}
    if op == "held_for":
        secs = _num(raw["seconds"], f"{path}.seconds")
        if not HELD_FOR_RANGE[0] <= secs <= HELD_FOR_RANGE[1]:
            raise SpecError(f"{path}.seconds {secs} out of range {list(HELD_FOR_RANGE)} s")
        return {"op": op, "term": _parse_term(raw["term"], rig, f"{path}.term", depth + 1, counter, m), "seconds": secs}
    terms = raw["terms"]
    if not isinstance(terms, list) or not 1 <= len(terms) <= MAX_CHILDREN:
        raise SpecError(f"{path}.terms must be a list of 1..{MAX_CHILDREN} terms")
    return {"op": op, "terms": [_parse_term(t, rig, f"{path}.terms[{i}]", depth + 1, counter, m) for i, t in enumerate(terms)]}


def _walk(term: dict[str, Any]):
    yield term
    if term["op"] == "held_for":
        yield from _walk(term["term"])
    elif term["op"] in ("all", "any"):
        for t in term["terms"]:
            yield from _walk(t)


def _primary_reached(term: dict[str, Any]) -> dict[str, Any]:
    return next(t for t in _walk(term) if t["op"] == "reached")


def default_check(rig: str, tolerance: float) -> dict[str, Any]:
    """The check a spec without an explicit "check" gets: the same success rule the rig's own task uses."""
    if rig == "arm_reach":
        from robocoder.tasks.arm_reach import task as T

        return {
            "op": "held_for",
            "seconds": T.HOLD_TIME,
            "term": {
                "op": "all",
                "terms": [
                    {"op": "reached", "subject": "ee", "at": "target", "tol": tolerance},
                    {"op": "within_limit", "subject": "ee", "quantity": "speed", "max": T.SPEED_TOL},
                ],
            },
        }
    return {"op": "reached", "subject": "block", "at": "target", "tol": tolerance}


def _menagerie_default_check(m: _Menagerie, goal: str, tolerance: float | None, time_limit: float) -> dict[str, Any]:
    def held(seconds: float, *terms: dict[str, Any]) -> dict[str, Any]:
        return {"op": "held_for", "seconds": min(seconds, time_limit / 2), "term": {"op": "all", "terms": list(terms)}}

    who = m.movable[0] if goal in OBJECT_GOALS else next(iter(m.robot.subjects))
    there = {"op": "reached", "subject": who, "at": "target", "tol": tolerance}
    slower = lambda v: {"op": "within_limit", "subject": who, "quantity": "speed", "max": v}  # noqa: E731
    upright = lambda a: {"op": "upright", "subject": who, "max_tilt_rad": a}  # noqa: E731
    if goal == "stand":
        height = {"op": "above_height", "subject": who, "min_z": 0.5 if m.robot.category == "humanoid" else 0.2}
        return held(3.0, height, upright(0.5))
    if goal == "hover":
        return held(2.0, there, slower(0.2), upright(0.35))
    if goal == "move_to":
        return held(0.5, there, upright(0.6))
    if goal == "grasp_lift":
        return held(0.5, there, {"op": "not_touched", "subject": who, "other": "floor"})
    return there if goal == "push" else held(0.5, there, slower(0.05))


def _stand_hold(check: dict[str, Any]) -> dict[str, Any] | None:
    """The first held_for that covers both above_height and upright."""
    return next((t for t in _walk(check) if t["op"] == "held_for"
                 and {"above_height", "upright"} <= {n["op"] for n in _walk(t)}), None)


def _parse_randomize(raw: Any) -> dict[str, Any]:
    """Validate a spec's ``randomize`` section: ``{"ranges": {param: [lo, hi]}}``. Same parameters and semantics as a
    built-in randomize.toml (held-out seeds only; unlisted parameters stay nominal). Returns the canonical form."""
    if not isinstance(raw, dict):
        raise SpecError(f"randomize must be an object, got {type(raw).__name__}")
    extra = sorted(set(raw) - {"ranges"})
    if extra:
        raise SpecError(f"randomize: unknown keys {extra}")
    ranges = raw.get("ranges")
    if not isinstance(ranges, dict) or not ranges:
        raise SpecError("randomize.ranges must be a non-empty object of parameter -> [lo, hi]")
    out: dict[str, list[float]] = {}
    for key in sorted(ranges):
        if key not in RANDOMIZE_BOUNDS:
            raise SpecError(f"randomize.ranges: unknown parameter {key!r}; known: {sorted(RANDOMIZE_BOUNDS)}")
        pair = ranges[key]
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise SpecError(f"randomize.ranges.{key} must be two numbers [lo, hi]")
        lo, hi = _num(pair[0], f"randomize.ranges.{key}[0]"), _num(pair[1], f"randomize.ranges.{key}[1]")
        if lo > hi:
            raise SpecError(f"randomize.ranges.{key} has lo > hi")
        bmin, bmax = RANDOMIZE_BOUNDS[key]
        if not (bmin <= lo and hi <= bmax):
            raise SpecError(f"randomize.ranges.{key} {[lo, hi]} out of the allowed range {[bmin, bmax]}")
        if key == "latency_steps":
            if lo != int(lo) or hi != int(hi):
                raise SpecError("randomize.ranges.latency_steps must be whole control steps")
            lo, hi = int(lo), int(hi)
        if key != "latency_steps" and (round(lo, 6) != lo or round(hi, 6) != hi):
            raise SpecError(f"randomize.ranges.{key}: bounds may have at most 6 decimal places (the sampler rounds draws to 6)")
        if lo == hi == (0 if key == "latency_steps" else 1.0 if key.endswith("_scale") else 0.0):
            continue  # an explicit nominal entry equals an omitted one: keep the canonical form (and hash) unique
        out[key] = [lo, hi]
    if not out:
        raise SpecError("randomize.ranges are all nominal; give at least one parameter a non-trivial range")
    if all(lo == hi == (0 if k == "latency_steps" else 1.0 if k.endswith("_scale") else 0.0) for k, (lo, hi) in out.items()):
        raise SpecError("randomize.ranges are all nominal; give at least one parameter a non-trivial range")
    return {"ranges": out}


def _validate_held_for(check: dict[str, Any], tl: float) -> None:
    for t in (t for t in _walk(check) if t["op"] == "held_for"):
        if t["seconds"] > tl:
            raise SpecError(f"check holds for {t['seconds']:g} s, longer than time_limit {tl:g} s")
        if any(n["op"] == "held_for" for n in _walk(t["term"])):
            raise SpecError("check: held_for cannot contain another held_for")


@dataclass(frozen=True)
class CustomTaskSpec:
    target: tuple[float, float, float] | None  # None (with tolerance None) only for the Menagerie goal "stand"
    tolerance: float | None
    time_limit: float
    rig: str = "arm_reach"
    goal: str = "reach"
    check: Any = field(default=None)  # check-term dict; None means the rig default (always normalised to a dict)
    randomize: Any = field(default=None)  # held-out domain randomization ({"ranges": ...}); None = nominal physics
    objects: Any = field(default=())  # Menagerie rigs: up to MAX_OBJECTS props, as validated dicts

    def __post_init__(self) -> None:
        if (robot := _menagerie_robot(self.rig)) is not None:
            self._init_menagerie(robot)
            return
        if self.objects:
            raise SpecError(f"objects need a {MENAGERIE_PREFIX}<robot> rig, not {self.rig!r}")
        if self.rig not in RIGS:
            raise SpecError(f"unsupported rig {self.rig!r}; supported: {list(SUPPORTED_RIGS)}")
        if self.goal != RIGS[self.rig]["goal"]:
            raise SpecError(f"unsupported goal {self.goal!r} for rig {self.rig!r}; supported: [{RIGS[self.rig]['goal']!r}]")
        if not isinstance(self.target, (tuple, list)) or len(self.target) != 3:
            raise SpecError("target must be a list of 3 numbers [x, y, z]")
        t = tuple(_num(c, f"target[{i}]") for i, c in enumerate(self.target))
        tol = _num(self.tolerance, "tolerance")
        tl = _num(self.time_limit, "time_limit")
        if not TOLERANCE_RANGE[0] <= tol <= TOLERANCE_RANGE[1]:
            raise SpecError(f"tolerance {tol} out of range {list(TOLERANCE_RANGE)} m")
        if not TIME_LIMIT_RANGE[0] <= tl <= TIME_LIMIT_RANGE[1]:
            raise SpecError(f"time_limit {tl} out of range {list(TIME_LIMIT_RANGE)} s")
        if self.rig == "arm_reach":
            if abs(t[1]) <= PLANE_TOL:
                t = (t[0], 0.0, t[2])  # snap in-tolerance y so equivalent specs hash identically
            if abs(t[1]) > PLANE_TOL:
                raise SpecError(f"target y must be 0 (arm_reach moves in the x-z plane), got {t[1]}")
            self._check_arm_target(t)
        else:
            if abs(t[2]) <= PLANE_TOL:
                t = (t[0], t[1], 0.0)
            if abs(t[2]) > PLANE_TOL:
                raise SpecError(f"target z must be 0 (block_push goals lie on the table), got {t[2]}")
            if abs(t[0]) > PUSH_TARGET_LIMIT or abs(t[1]) > PUSH_TARGET_LIMIT:
                raise SpecError(f"push target ({t[0]:g}, {t[1]:g}) must have |x| and |y| <= {PUSH_TARGET_LIMIT} m")
        object.__setattr__(self, "target", t)
        object.__setattr__(self, "tolerance", tol)
        object.__setattr__(self, "time_limit", tl)
        raw = self.check if self.check is not None else default_check(self.rig, tol)
        check = _parse_term(raw, self.rig, "check", 1, [0])
        _validate_held_for(check, tl)
        if not any(n["op"] == "reached" for n in _walk(check)):
            raise SpecError("check must contain at least one reached term (a goal needs a target to reach)")
        object.__setattr__(self, "check", check)
        if self.randomize is not None:
            object.__setattr__(self, "randomize", _parse_randomize(self.randomize))

    def _init_menagerie(self, robot: catalog.RobotEntry) -> None:
        if self.goal not in robot.allowed_goals:
            raise SpecError(f"unsupported goal {self.goal!r} for rig {self.rig!r}; supported: {list(robot.allowed_goals)}")
        tl = _in_range(self.time_limit, "time_limit", TIME_LIMIT_RANGE, "s")
        m = _Menagerie(robot, _parse_objects(self.objects, robot), has_target=self.goal != "stand")
        target, tol = self.target, self.tolerance
        if m.has_target:
            target = tuple(m.point(target, "target", on_floor=self.goal in OBJECT_GOALS))
            tol = _in_range(tol, "tolerance", MENAGERIE_TOLERANCE_RANGE, "m")
        elif target is not None or tol is not None:
            raise SpecError("goal 'stand' takes no target or tolerance")
        about = m.movable if self.goal in OBJECT_GOALS else tuple(robot.subjects)
        if not about:
            raise SpecError(f"goal {self.goal!r} needs a movable object in objects")
        raw = self.check if self.check is not None else _menagerie_default_check(m, self.goal, tol, tl)
        check = _parse_term(raw, self.rig, "check", 1, [0], m)
        _validate_held_for(check, tl)
        if self.goal == "stand":
            if _stand_hold(check) is None:
                raise SpecError("goal 'stand' needs a held_for term covering both above_height and upright")
        elif not any(t["op"] == "reached" and t["subject"] in about for t in _walk(check)):
            raise SpecError(f"goal {self.goal!r} needs a reached term for one of {list(about)}")
        for name, value in (("target", target), ("tolerance", tol), ("time_limit", tl), ("objects", m.objects), ("check", check)):
            object.__setattr__(self, name, value)
        if self.randomize is not None:
            object.__setattr__(self, "randomize", _parse_randomize(self.randomize))

    @staticmethod
    def _check_arm_target(t: tuple[float, float, float]) -> None:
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
        except (ValueError, TypeError, RecursionError) as e:  # e.g. >4300-digit ints, absurd nesting
            if isinstance(e, SpecError):
                raise
            raise SpecError(f"invalid JSON: {e}") from None
        if not isinstance(d, dict):
            raise SpecError("spec must be a JSON object")
        v2 = _menagerie_robot(d.get("rig")) is not None
        unknown = sorted(set(d) - _KEYS - _OPTIONAL_KEYS - ({"objects"} if v2 else set()))
        if unknown:
            raise SpecError(f"unknown keys: {unknown}")
        aimless = v2 and d.get("goal") == "stand"
        missing = sorted(_KEYS - set(d) - ({"target", "tolerance"} if aimless else set()))
        if missing:
            raise SpecError(f"missing keys: {missing}")
        for k in ("rig", "goal"):
            if not isinstance(d[k], str):
                raise SpecError(f"{k} must be a string, got {type(d[k]).__name__}")
        if not (aimless and "target" not in d) and (not isinstance(d["target"], list) or len(d["target"]) != 3):
            raise SpecError("target must be a list of 3 numbers [x, y, z]")
        return CustomTaskSpec(
            target=tuple(d["target"]) if "target" in d else None,
            tolerance=d.get("tolerance"),
            time_limit=d["time_limit"],
            rig=d["rig"],
            goal=d["goal"],
            check=d.get("check", None) if "check" in d else None,
            randomize=_parse_randomize(d["randomize"]) if "randomize" in d else None,
            objects=d.get("objects", ()),
        )

    def to_dict(self) -> dict[str, Any]:
        d = self._base_dict()
        if self.randomize is not None:  # absent when unset, so specs without it keep their original hash
            d["randomize"] = copy.deepcopy(self.randomize)
        if self.objects:
            d["objects"] = copy.deepcopy(list(self.objects))
        if self.target is None:  # goal "stand"
            del d["target"], d["tolerance"]
        return d

    def _base_dict(self) -> dict[str, Any]:
        return {
            "rig": self.rig,
            "goal": self.goal,
            "target": list(self.target or ()),
            "tolerance": self.tolerance,
            "time_limit": self.time_limit,
            "check": copy.deepcopy(self.check),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), allow_nan=False)


def spec_hash(spec: CustomTaskSpec) -> str:
    """sha256 of the canonical JSON (sorted keys, no whitespace, floats normalised, check terms included)."""
    return hashlib.sha256(spec.to_json().encode()).hexdigest()


# ---- English ----------------------------------------------------------------------------------------------------
def _fmt(v: float) -> str:
    """Plain decimal (never scientific notation), trailing zeros trimmed, no '-0'."""
    out = f"{v:.9f}".rstrip("0").rstrip(".")
    return "0" if out in ("", "-0") else out


def _plane_target(spec: CustomTaskSpec) -> tuple[float, ...]:
    if spec.rig not in RIGS:
        return spec.target
    i, j = RIGS[spec.rig]["plane"]
    return spec.target[i], spec.target[j]


def _who(spec: CustomTaskSpec, subject: str) -> str:
    if any(o["name"] == subject for o in spec.objects):
        return subject
    return SUBJECT_NAMES.get(subject, subject.replace("_", " "))


def _clause(term: dict[str, Any], spec: CustomTaskSpec) -> str:
    op = term["op"]
    if op == "reached":
        at = _plane_target(spec) if term["at"] == "target" else term["at"]
        return f"the {_who(spec, term['subject'])} is within {_fmt(term['tol'])} m of the point ({', '.join(map(_fmt, at))}) m"
    if op == "not_touched":
        return f"the {_who(spec, term['subject'])} is not touching the {_who(spec, term['other'])}"
    if op == "above_height":
        return f"the {_who(spec, term['subject'])}'s height is at least {_fmt(term['min_z'])} m"
    if op == "upright":
        return f"the {_who(spec, term['subject'])} is tilted at most {_fmt(term['max_tilt_rad'])} rad from upright"
    if op == "within_limit":
        who = _who(spec, term["subject"])
        if term["quantity"] == "speed":
            return f"the {who}'s speed is at most {_fmt(term['max'])} m/s"
        return f"the {who} stays within {_fmt(term['max'])} m of the origin"
    if op == "held_for":
        return f"{_clause(term['term'], spec)}, held continuously for {_fmt(term['seconds'])} s"
    kind = "all of" if op == "all" else "any of"
    return f"{kind} ({'; '.join(_clause(t, spec) for t in term['terms'])})"


def render_english(spec: CustomTaskSpec) -> str:
    """One-paragraph description generated from the compiled spec (the terms), never from the original prompt."""
    limit = _fmt(spec.time_limit)
    unit = "second" if limit == "1" else "seconds"
    if (robot := _menagerie_robot(spec.rig)) is not None:
        scene = "; ".join(f"a {'movable' if o['movable'] else 'fixed'} {o['shape']} {o['name']} at "
                          f"({', '.join(map(_fmt, o['pos']))}) m" for o in spec.objects)
        return (f"{robot.display_name}{f' with {scene}' if scene else ''}. "
                f"Within {limit} {unit}, make this true: {_clause(spec.check, spec)}.")
    x, y, z = (_fmt(c) for c in spec.target)
    if spec.check == default_check(spec.rig, spec.tolerance):
        if spec.rig == "arm_reach":
            from robocoder.tasks.arm_reach import task as T

            return (
                f"Move the 2-link arm's end effector to within {_fmt(spec.tolerance)} m of the point ({x}, {y}, {z}) m "
                f"and hold it there, moving slower than {_fmt(T.SPEED_TOL)} m/s for {_fmt(T.HOLD_TIME)} s, "
                f"all within {limit} {unit}."
            )
        return f"Push the block to within {_fmt(spec.tolerance)} m of the point ({x}, {y}) m on the table, within {limit} {unit}."
    return f"Within {limit} {unit}, make this true: {_clause(spec.check, spec)}."


# ---- evaluation + compile ---------------------------------------------------------------------------------------
def _obs_vec(sample: Sample, key: str) -> np.ndarray:
    return np.asarray(sample.obs[key], dtype=float)


def _eval(term: dict[str, Any], hist: Sequence[Sample], i: int, spec: CustomTaskSpec) -> bool:
    """Truth of `term` at sample i of hist."""
    op = term["op"]
    if spec.rig not in RIGS and "subject" in term:
        return _menagerie_leaf(term, hist[i].obs, spec)
    if op == "reached":
        pos_key = RIGS[spec.rig]["subjects"][term["subject"]][0]
        at = np.array(_plane_target(spec) if term["at"] == "target" else term["at"])
        return float(np.linalg.norm(_obs_vec(hist[i], pos_key) - at)) < term["tol"]
    if op == "within_limit":
        pos_key, vel_key = RIGS[spec.rig]["subjects"][term["subject"]]
        v = float(np.linalg.norm(_obs_vec(hist[i], vel_key if term["quantity"] == "speed" else pos_key)))
        return v <= term["max"]
    if op == "held_for":
        t_now = hist[i].t
        j = i
        while j >= 0 and _eval(term["term"], hist, j, spec):
            if t_now - hist[j].t >= term["seconds"] - 1e-9:
                return True
            j -= 1
        return False
    results = (_eval(t, hist, i, spec) for t in term["terms"])
    return all(results) if op == "all" else any(results)


def _tilt(quat: Sequence[float]) -> float:
    """Angle between the body's +z axis and world up."""
    _, x, y, _ = quat
    return math.acos(max(-1.0, min(1.0, 1.0 - 2.0 * (x * x + y * y))))


def _menagerie_leaf(term: dict[str, Any], obs: Any, spec: CustomTaskSpec) -> bool:
    op, who = term["op"], term["subject"]
    if op == "not_touched":
        return not obs[f"contact_{who}_{term['other']}"]
    if op == "upright":
        return _tilt(obs[f"{who}_quat"]) <= term["max_tilt_rad"]
    if op == "above_height":
        return obs[f"{who}_pos"][2] >= term["min_z"]
    if op == "reached":
        return math.dist(obs[f"{who}_pos"], spec.target if term["at"] == "target" else term["at"]) < term["tol"]
    return math.hypot(*obs[f"{who}_{'vel' if term['quantity'] == 'speed' else 'pos'}"]) <= term["max"]


def _primary_distance(spec: CustomTaskSpec, sample: Sample) -> float:
    term = _primary_reached(spec.check)
    pos_key = RIGS[spec.rig]["subjects"][term["subject"]][0]
    at = np.array(_plane_target(spec) if term["at"] == "target" else term["at"])
    return float(np.linalg.norm(_obs_vec(sample, pos_key) - at))


def _rig_sections(rig: str) -> dict[str, str]:
    """The rig's own README split into {lower-case first heading word: body}; the facts a custom brief reuses."""
    text = (Path(__file__).parent / "tasks" / rig / "README.md").read_text(encoding="utf-8")
    sections: dict[str, str] = {}
    key = None
    for line in text.splitlines():
        if line.startswith("## "):
            key = line[3:].split()[0].lower()
            sections[key] = ""
            sections[key + "_heading"] = line[3:].strip()  # the rig's own full heading, e.g. "Observation (`obs` dict)"
        elif key is not None:
            sections[key] += line + "\n"
    return {k: v.strip() for k, v in sections.items()}


def _safety_section(rig: str) -> list[str]:
    """Lines describing the rig's enforced safety.toml envelope (empty when the rig has none); read from the file."""
    path = Path(__file__).parent / "tasks" / rig / "safety.toml"
    if not path.is_file():
        return []
    import tomllib

    cfg = tomllib.loads(path.read_text(encoding="utf-8"))
    g = lambda v: _fmt(v)  # noqa: E731
    out = ["## Safety envelope",
           "A safety envelope is enforced on every episode in addition to the success condition. A trip ends the episode "
           "immediately as a failure with a `safety_*` reason, even if the goal is not yet due; clamps below only alter the command."]
    if "torque_max" in cfg:
        out.append(f"- Torque clamp: each command is clamped to [-{g(cfg['torque_max'])}, {g(cfg['torque_max'])}] N·m.")
    if "max_action_delta" in cfg:
        out.append(f"- Slew clamp: a command may change by at most {g(cfg['max_action_delta'])} N·m per control step per joint (larger jumps are clamped).")
    if "consecutive_clamp_trip" in cfg:
        out.append(f"- Sustained clamping: {cfg['consecutive_clamp_trip']} consecutive clamped steps trip `safety_sustained_clamp`.")
    if "qd_max" in cfg:
        out.append(f"- Joint speed limit: measured joint speed above {g(cfg['qd_max'])} rad/s trips `safety_vel_limit`.")
    if "ee_box_min" in cfg:
        lo, hi = cfg["ee_box_min"], cfg["ee_box_max"]
        out.append(
            f"- Workspace box for the end effector (world x, y, z): x in [{g(lo[0])}, {g(hi[0])}], y in [{g(lo[1])}, {g(hi[1])}], "
            f"z in [{g(lo[2])}, {g(hi[2])}] m; leaving it trips `safety_workspace`."
        )
    if "table_z" in cfg:
        out.append(f"- Floor: the end effector below z = {g(cfg['table_z'])} m trips `safety_floor`.")
    if "watchdog_s" in cfg:
        out.append(f"- Watchdog: the controller must answer within {g(cfg['watchdog_s'])} s, else `safety_watchdog`.")
    out.append("")
    return out


_RIG_BLURB = {
    "arm_reach": "a planar 2-link arm in a vertical plane (x right, z up), gravity on",
    "block_push": "a round pusher and a sliding square block on a flat table seen from above (x right, y up)",
}


def _success_bullets(term: dict[str, Any], spec: CustomTaskSpec) -> list[str]:
    if term["op"] in ("all", "any"):
        lead = "all of these hold at the same time:" if term["op"] == "all" else "at least one of these holds:"
        return [lead] + [f"- {_clause(t, spec)}" for t in term["terms"]]
    return [f"- {_clause(term, spec)}"]


def render_brief(spec: CustomTaskSpec, name: str, h: str) -> str:
    """Agent brief (TASK.md) for a compiled custom task: same sections as the built-in task READMEs.

    Pure function of (spec, rig README): same spec -> same bytes, because the README is covered by task_hash. Observation
    and physics facts are the rig's own; the start, success and episode-length text is generated from the spec.
    """
    base = _rig_module(spec.rig)
    rig = _rig_sections(spec.rig)
    hz = base.TASK.control_hz
    dim = base.TASK.action_dim
    steps = round(spec.time_limit * hz)
    pa, pb = _plane_target(spec)
    obs_axes = "[x, z]" if spec.rig == "arm_reach" else "[x, y]"
    tkey = "target" if spec.rig == "arm_reach" else "goal"
    safety = _safety_section(spec.rig)
    lines = [
        f"# {name}",
        "",
        render_english(spec),
        "",
        f"This is a custom task on the `{spec.rig}` rig: {_RIG_BLURB[spec.rig]}. The goal described above is fixed by the "
        "task spec and is the same on every seed.",
        "",
        f"## {rig['observation_heading']}",
        rig["observation"],
        "",
        *(["`block_yaw` and `block_yaw_rate` are scalars (single floats, not lists); every other key is a list of floats.", ""]
          if spec.rig == "block_push" else []),
        f"For this task `{tkey}` is always {obs_axes} = ({_fmt(pa)}, {_fmt(pb)}) m.",
        "",
        "## Action",
        f"A list of {dim} floats: {rig['action']}",
        "",
        "## Physics",
        rig["physics"],
        "",
        "## Timing",
        f"The controller is called at {hz} Hz (one control step every {_fmt(1.0 / hz)} s). An episode lasts at most "
        f"{_fmt(spec.time_limit)} s ({steps} control steps).",
        "",
        "## Start",
        _start_text(spec),
        *(["", "The final held-out seeds also vary the physics (masses, friction, damping, actuator strength, sensor noise "
           "and/or action delay) by a modest amount, so a controller that only works on the nominal model can fail them. "
           "Prefer feedback over open-loop timing."] if spec.randomize is not None else []),
        "",
        "## Success",
        f"The episode passes at the first moment the condition below is true, if that is before t = {_fmt(spec.time_limit)} s; "
        + ("otherwise it fails: with reason `timeout` if time simply runs out, or earlier with a `safety_*` reason if the "
           "safety envelope below trips (a controller that does nothing or flails can end this way)"
           if safety else "otherwise it fails with reason `timeout`")
        + ". Positions are in the same frame as the observation keys.",
        "",
        *_success_bullets(spec.check, spec),
        "",
        *safety,
        f"Spec hash: {h}",
        "",
    ]
    return "\n".join(lines)


def _start_text(spec: CustomTaskSpec) -> str:
    x, y, z = (_fmt(c) for c in spec.target)
    if spec.rig == "arm_reach":
        return (
            "Random initial joint angles near the pose (0, 0.8 rad), at rest: shoulder within ±0.3 rad of 0, elbow between "
            f"0.5 and 1.1 rad. The target is not random: it is fixed at ({x}, {z}) m (x, z) from the shoulder on every seed. "
            "Only the start pose changes between seeds."
        )
    from robocoder.tasks.block_push import task as bp

    return (
        "The block starts at a random position inside a 0.6 m square around the origin (at least "
        f"{_fmt(bp.MIN_START_TO_GOAL)} m from the goal) with a random yaw within ±0.5 rad. The pusher starts within 0.4 m "
        f"of the origin on each axis and at least 0.15 m from the block. The goal is not random: it is fixed at ({x}, {y}) m "
        "on every seed. Only the start positions change between seeds."
    )


def _rig_module(rig: str) -> Any:
    if rig == "arm_reach":
        from robocoder.tasks.arm_reach import task as base
    else:
        from robocoder.tasks.block_push import task as base
    return base


def _randomize_toml(spec: CustomTaskSpec, base_dir: Path) -> str:
    """randomize.toml for a spec: its ranges (unlisted parameters nominal) + the rig's sensor-noise observation keys."""
    noise = tomllib.loads((base_dir / "randomize.toml").read_text(encoding="utf-8")).get("noise", {})
    return _ranges_toml(spec, noise.get("q_keys", ()), noise.get("qd_keys", ()))


def _ranges_toml(spec: CustomTaskSpec, q_keys: Sequence[str], qd_keys: Sequence[str]) -> str:
    nominal = {k: [1.0, 1.0] if k.endswith("_scale") else [0, 0] if k == "latency_steps" else [0.0, 0.0] for k in RANDOMIZE_BOUNDS}
    ranges = {**nominal, **spec.randomize["ranges"]}
    lines = ["enabled = true", "", "[ranges]"] + [f"{k} = {json.dumps(ranges[k])}" for k in RANDOMIZE_BOUNDS]
    lines += ["", "[noise]", f"q_keys = {json.dumps(list(q_keys))}", f"qd_keys = {json.dumps(list(qd_keys))}"]
    return "\n".join(lines) + "\n"


# ---- Menagerie rigs: scene, brief and runnable task ----
def _ctrl_ranges(robot: catalog.RobotEntry) -> list[tuple[float, float]]:
    span = robot.actuators["ctrl_range"]
    return [tuple(map(float, r)) for r in (span if isinstance(span[0], tuple) else [span] * robot.actuators["count"])]


def _menagerie_safety(robot: catalog.RobotEntry, model: Any) -> dict[str, Any]:
    """safety.toml keys: the manifest defaults, joint-target bounds for position robots, and a floor and workspace box
    for the arm. Only a fixed-base chain of hinges has the forward kinematics those last two need."""
    out = {k: list(v) if isinstance(v, tuple) else v for k, v in robot.safety_defaults.items()}
    if robot.actuators["type"] == "position":
        out["q_min"], out["q_max"] = (list(v) for v in zip(*_ctrl_ranges(robot)))
    if robot.category == "arm":
        box, margin = robot.workspace_box, 0.1
        out["fk_sites"] = [s["name"] for s in robot.subjects.values() if s["kind"] == "site"]
        out["fk_joints"] = [model.joint(j).name for j in model.actuator_trnid[:, 0]]
        out["ee_box_min"] = [v - margin for v in box["min"]]
        out["ee_box_max"] = [v + margin for v in box["max"]]
        out["table_z"] = _floor_z(robot)
    return out


def _toml(values: dict[str, Any]) -> str:
    return "".join(f"{k} = {json.dumps(v)}\n" for k, v in values.items())


class _MenagerieRuntime:
    """reset / observe / apply for one compiled Menagerie spec. Ids are looked up once; every load of the scene has the same."""

    def __init__(self, spec: CustomTaskSpec, robot: catalog.RobotEntry, model: Any) -> None:
        self.spec, self.robot, self.m = spec, robot, _Menagerie(robot, spec.objects)
        self.lo, self.hi = (np.array(v) for v in zip(*_ctrl_ranges(robot)))
        if model.nu != len(self.lo):
            raise SpecError(f"{robot.robot_id}: the model has {model.nu} actuators, the manifest says {len(self.lo)}")
        names = {o["name"]: ("body", f"prop_{o['name']}") for o in spec.objects}
        names |= {k: (s["kind"], s["name"]) for k, s in robot.subjects.items()}
        self.where: dict[str, tuple[str, int]] = {}
        geoms: dict[str, set[int]] = {"floor": {model.geom("floor").id}}
        root = int(model.jnt_bodyid[0])
        self.floating = model.jnt_type[0] == mujoco.mjtJoint.mjJNT_FREE and not model.body(root).name.startswith("prop_")
        for subject, (kind, name) in names.items():
            try:
                i = getattr(model, kind)(name).id
            except KeyError:
                raise SpecError(f"{robot.robot_id}: the model has no {kind} named {name!r}") from None
            self.where[subject] = (kind, i)
            body = int(model.site_bodyid[i]) if kind == "site" else i
            geoms[subject] = {g for g in range(model.ngeom) if self._belongs(model, int(model.geom_bodyid[g]), body, root)}
        self.pairs = [(f"contact_{a}_{b}", geoms[a], geoms[b]) for a, b in self.m.contact_pairs()]
        self.has_q = robot.category != "drone"  # thrusters have no joint position
        # Robot joints come first in qpos (its <include> is first), so a fixed-base robot's joints precede the props'.
        self.joints = [] if self.floating else [
            j for j in range(model.njnt) if not model.body(model.jnt_bodyid[j]).name.startswith("prop_")]
        self.key = model.key(robot.keyframe).id if robot.keyframe else None

    def _belongs(self, model: Any, geom_body: int, body: int, root: int) -> bool:
        """A subject touches with its body and everything it carries (a gripper with its jaw), except that a floating
        robot's own base is only the parts rigidly attached to it, not its legs."""
        if self.floating and body == root:
            return int(model.body_weldid[geom_body]) == int(model.body_weldid[body])
        while geom_body > body:  # parents have smaller ids
            geom_body = int(model.body_parentid[geom_body])
        return geom_body == body

    def reset(self, model: Any, data: Any, rng: np.random.Generator) -> None:
        if self.key is None:
            mujoco.mj_resetData(model, data)
        else:
            mujoco.mj_resetDataKeyframe(model, data, self.key)
        if self.floating:  # lean and drift in a random direction, so that holding still tips a legged robot over
            way, half = rng.uniform(-math.pi, math.pi), rng.uniform(*START_TILT) / 2
            lean = np.array([math.cos(half), -math.sin(half) * math.sin(way), math.sin(half) * math.cos(way), 0.0])
            start = data.qpos[3:7].copy()
            mujoco.mju_mulQuat(data.qpos[3:7], lean, start)
            data.qvel[:2] = rng.uniform(*START_SPEED) * np.array([math.cos(way), math.sin(way)])
        for j in self.joints:
            a = int(model.jnt_qposadr[j])
            data.qpos[a] += rng.uniform(-START_JOINT_OFFSET, START_JOINT_OFFSET)
            if model.jnt_limited[j]:
                data.qpos[a] = np.clip(data.qpos[a], *model.jnt_range[j])
        if self.spec.target is not None:
            data.mocap_pos[0] = self.spec.target
        # The command until the controller's first action, and what "doing nothing" means: motors off, servos holding.
        if self.robot.actuators["type"] == "motor":
            data.ctrl[:] = 0.0
        elif self.key is None:
            mujoco.mj_forward(model, data)
            data.ctrl[:] = np.clip(data.actuator_length, self.lo, self.hi)

    def observe(self, model: Any, data: Any) -> dict[str, Any]:
        obs: dict[str, Any] = {}
        if self.has_q:
            obs["q"], obs["qd"] = data.actuator_length.tolist(), data.actuator_velocity.tolist()
        vel = np.zeros(6)
        for name, (kind, i) in self.where.items():
            if kind == "site":
                pos, quat, obj = data.site_xpos[i], np.zeros(4), mujoco.mjtObj.mjOBJ_SITE
                mujoco.mju_mat2Quat(quat, data.site_xmat[i])
            else:
                pos, quat, obj = data.xpos[i], data.xquat[i], mujoco.mjtObj.mjOBJ_XBODY
            mujoco.mj_objectVelocity(model, data, obj, i, vel, 0)
            obs[f"{name}_pos"], obs[f"{name}_quat"], obs[f"{name}_vel"] = pos.tolist(), quat.tolist(), vel[3:].tolist()
            if self.floating and name in self.robot.subjects:
                mujoco.mj_objectVelocity(model, data, obj, i, vel, 1)
                obs[f"{name}_angvel"] = vel[:3].tolist()
        touching = [set(pair) for pair in data.contact.geom.tolist()]
        for key, a, b in self.pairs:
            obs[key] = any(t & a and t & b for t in touching)
        if self.spec.target is not None:
            obs["target"] = list(self.spec.target)
        return obs

    def apply(self, model: Any, data: Any, action: np.ndarray) -> None:
        data.ctrl[:] = np.clip(action, self.lo, self.hi)


def _menagerie_brief(spec: CustomTaskSpec, robot: catalog.RobotEntry, model: Any, safety: dict[str, Any], name: str, h: str) -> str:
    """TASK.md for a Menagerie task: a pure function of the spec, the manifest and the pinned model."""
    m = _Menagerie(robot, spec.objects)
    n, hz = robot.actuators["count"], robot.control_hz
    position = robot.actuators["type"] == "position"
    vec = lambda v: "(" + ", ".join(map(_fmt, v)) + ")"  # noqa: E731
    floating = "base" in robot.subjects
    lines = [
        f"# {name}", "", render_english(spec), "",
        f"This is a custom task with the {robot.display_name} ({robot.category}) from MuJoCo Menagerie. It is unverified: no "
        "reference controller has shown that it can be solved.",
        f"Robot model: {robot.attribution}, {robot.license} ({robot.license_url}).", "",
        "## Observation (`obs` dict)",
        "World frame, metres, z up. Quaternions are [w, x, y, z].", "",
    ]
    if position or robot.category != "drone":
        lines.append(f"- `q`, `qd`: {n} values each, position and velocity of what each actuator drives, in action order (rad, rad/s)")
    for s in m.subjects:
        lines.append(f"- `{s}_pos`, `{s}_vel` (m/s), `{s}_quat`: {'the object ' + s if s not in robot.subjects else 'the robot: ' + _who(spec, s)}")
    if floating:
        lines += [f"- `{s}_angvel`: angular velocity in the body's own frame, rad/s" for s in robot.subjects]
    lines += [f"- `contact_{a}_{b}`: true while {a} touches {b}" for a, b in m.contact_pairs()]
    if spec.target is not None:
        lines.append(f"- `target`: always {vec(spec.target)}")
    lines += [
        "", "## Action",
        f"A list of {n} floats, one per actuator: {'joint position targets in rad' if position else 'motor commands (N for thrusters, N·m for joints)'}. "
        "Values outside an actuator's range are clipped.", "",
        *(f"{i}. `{model.actuator(i).name}`: {_fmt(lo)} to {_fmt(hi)}" for i, (lo, hi) in enumerate(_ctrl_ranges(robot))),
    ]
    if spec.objects:
        lines += ["", "## Objects", "Sizes are half-sizes in metres (box x, y, z; sphere radius; cylinder radius, half height)."]
        lines += [f"- `{o['name']}`: {'movable' if o['movable'] else 'fixed'} {o['shape']}, size {vec(o['size'])}, starts at "
                  f"{vec(o['pos'])}, {_fmt(o['mass'])} kg, friction {_fmt(o['friction'])}" for o in spec.objects]
    start = (f"at rest pose `{robot.keyframe}`, leaning {_fmt(START_TILT[0])} to {_fmt(START_TILT[1])} rad and drifting "
             f"{_fmt(START_SPEED[0])} to {_fmt(START_SPEED[1])} m/s in a random direction") if floating else (
        f"with every joint within {_fmt(START_JOINT_OFFSET)} rad of the model's zero pose")
    lines += [
        "", "## Physics", f"MuJoCo, gravity on, {_fmt(model.opt.timestep)} s time step, floor at z = {_fmt(m.floor_z)} m.",
        "", "## Timing",
        f"The controller is called at {hz} Hz. An episode lasts at most {_fmt(spec.time_limit)} s ({round(spec.time_limit * hz)} control steps).",
        "", "## Start", f"The robot starts {start}. Only this changes between seeds.",
        *(["", "The final held-out seeds also vary the physics (masses, friction, damping, actuator strength, sensor noise and/or "
           "action delay) by a modest amount. Prefer feedback over open-loop timing."] if spec.randomize is not None else []),
        "", "## Success",
        f"The episode passes at the first moment the condition below is true, if that is before t = {_fmt(spec.time_limit)} s. "
        "Otherwise it fails with reason `timeout`, or earlier with a `safety_*` reason.", "",
        *_success_bullets(spec.check, spec),
        "", "## Safety envelope",
        "Enforced on every step. A trip ends the episode as a failure; a clamp only changes the command.",
        *(f"- `{k}` = {json.dumps(v)}" for k, v in safety.items()),
        "", f"Spec hash: {h}", "",
    ]
    return "\n".join(lines)


def _best_hold(term: dict[str, Any], history: Sequence[Sample], spec: CustomTaskSpec) -> float:
    """Longest time, in seconds, that `term` stayed true."""
    best, since = 0.0, None
    for i, s in enumerate(history):
        if not _eval(term, history, i, spec):
            since = None
            continue
        since = s.t if since is None else since
        best = max(best, s.t - since)
    return best


def _menagerie_task(spec: CustomTaskSpec, robot: catalog.RobotEntry, h: str, name: str) -> TaskSpec:
    from robocoder.menagerie import MenagerieError, MenagerieStore
    from robocoder.menagerie_scene import write_scene

    # path(), never ensure(): the web API compiles specs sent by a browser, and that must not start a download.
    tree = MenagerieStore().path(robot.robot_id)
    if tree is None:
        raise SpecError(f"Menagerie robot {robot.robot_id} is not downloaded ({robot.download_bytes / 1e6:.1f} MB); "
                        "`robocoder spec check SPEC.json` on a file with this rig downloads it")
    d = Path(tempfile.mkdtemp(prefix=f"robocoder_{name}_"))
    try:
        try:
            xml = write_scene(d, robot, tree, spec.target, spec.objects)
            model = mujoco.MjModel.from_xml_path(str(xml))
        except (MenagerieError, ValueError) as e:
            raise SpecError(f"{robot.robot_id}: the scene does not load: {e}".replace(str(d), "")) from None
        rt = _MenagerieRuntime(spec, robot, model)
        safety = _menagerie_safety(robot, model)
        (d / "safety.toml").write_text(_toml(safety), encoding="utf-8")
        if spec.randomize is not None:
            q_keys = [*(["q"] if rt.has_q else []), *(f"{s}_pos" for s in rt.m.subjects)]
            qd_keys = [*(["qd"] if rt.has_q else []), *(f"{s}_vel" for s in rt.m.subjects)]
            (d / "randomize.toml").write_text(_ranges_toml(spec, q_keys, qd_keys), encoding="utf-8")
        (d / "spec.json").write_text(spec.to_json(), encoding="utf-8")
        (d / "README.md").write_text(_menagerie_brief(spec, robot, model, safety, name, h), encoding="utf-8")
        (d / "reference_controller.py").write_text(
            'raise RuntimeError("generated Menagerie tasks have no reference controller")\n', encoding="utf-8")
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise

    hz = robot.control_hz
    deadline = round(spec.time_limit * hz) / hz
    hold = _stand_hold(spec.check) if spec.goal == "stand" else None
    about = rt.m.movable if spec.goal in OBJECT_GOALS else tuple(robot.subjects)
    goal = None if hold else next(t for t in _walk(spec.check) if t["op"] == "reached" and t["subject"] in about)
    base = next(iter(robot.subjects))

    def distance(s: Sample) -> float:
        return math.dist(s.obs[f"{goal['subject']}_pos"], spec.target if goal["at"] == "target" else goal["at"])

    def check(history: Sequence[Sample]) -> Verdict:
        last = history[-1]
        if hold:
            metrics = {"final_height": last.obs[f"{base}_pos"][2], "final_tilt": _tilt(last.obs[f"{base}_quat"])}
        else:
            metrics = {"final_distance": distance(last), "min_distance": min(map(distance, history))}
        if _eval(spec.check, history, len(history) - 1, spec):
            return Verdict("passed", None, f"check satisfied at t={last.t:.2f} s", {**metrics, "time_to_success": last.t})
        if last.t < deadline - 1e-9:
            return Verdict("running", None, "", metrics)
        if hold:
            metrics["best_hold_s"] = _best_hold(hold["term"], history, spec)
            how = f"held for {metrics['best_hold_s']:.2f} s at best, final height {metrics['final_height']:.3f} m"
        else:
            how = f"closest approach {metrics['min_distance']:.3f} m, final distance {metrics['final_distance']:.3f} m"
        return Verdict("failed", "timeout", f"goal not met by t={last.t:.2f} s; {how}. Goal: {render_english(spec)}", metrics)

    def progress(history: Sequence[Sample]) -> float:
        if not history:
            return 0.0
        if hold:
            return min(0.99, _best_hold(hold["term"], history, spec) / hold["seconds"])
        d0, df, tol = distance(history[0]), distance(history[-1]), goal["tol"]
        return 0.9 if df <= tol else float(np.clip(0.9 * (d0 - df) / max(d0 - tol, tol), 0.0, 0.9))

    return TaskSpec(
        name=name, difficulty="custom", goal=render_english(spec), xml_path=xml, readme_path=d / "README.md",
        reference_path=d / "reference_controller.py", control_hz=hz, time_limit=spec.time_limit, action_dim=len(rt.lo),
        action_range=(float(rt.lo.min()), float(rt.hi.max())), reset=rt.reset, observe=rt.observe, apply=rt.apply,
        check=check, progress=progress, version=int(h[:12], 16),
    )


def _write_task_dir(spec: CustomTaskSpec, h: str, name: str) -> tuple[Path, Path, Path]:
    """Temp dir with the rig's scene (+ safety.toml), the spec JSON and a README, so task_hash covers the spec."""
    base_dir = Path(__file__).parent / "tasks" / spec.rig
    d = Path(tempfile.mkdtemp(prefix=f"robocoder_{name}_"))
    shutil.copy(base_dir / "scene.xml", d / "scene.xml")
    if (base_dir / "safety.toml").is_file():
        shutil.copy(base_dir / "safety.toml", d / "safety.toml")
    shutil.copy(base_dir / "reference_controller.py", d / "reference_controller.py")
    if spec.randomize is not None:
        (d / "randomize.toml").write_text(_randomize_toml(spec, base_dir), encoding="utf-8")
    (d / "spec.json").write_text(spec.to_json(), encoding="utf-8")
    (d / "README.md").write_text(render_brief(spec, name, h), encoding="utf-8")
    return d / "scene.xml", d / "README.md", d / "reference_controller.py"


COMPILED_CACHE_MAX = 64  # LRU bound on compiled custom tasks held in memory
_COMPILED: "OrderedDict[str, TaskSpec]" = OrderedDict()
_COMPILED_LOCK = threading.RLock()


def compile_task(spec: CustomTaskSpec) -> TaskSpec:
    """Build a runnable TaskSpec from a validated spec. Same interface as robocoder/tasks/*/task.py TASK.

    Name is custom_<hash12>, version is int(hash[:12], 16) (an int, as RunResult requires; task_hash covers the full spec).
    The result is cached per hash and is NOT registered in robocoder.tasks.TASKS. Run validate_gate() first.
    """
    h = spec_hash(spec)
    with _COMPILED_LOCK:
        cached = _COMPILED.get(h)
        if cached is not None:
            _COMPILED.move_to_end(h)
            return cached
    name = f"custom_{h[:12]}"
    if (robot := _menagerie_robot(spec.rig)) is not None:
        return _keep_compiled(h, _menagerie_task(spec, robot, h, name))
    base = _rig_module(spec.rig)
    xml, readme, ref = _write_task_dir(spec, h, name)
    hz = base.TASK.control_hz
    deadline = round(spec.time_limit * hz) / hz  # last sample the runner will produce (episode.py rounds the same way)
    target = np.array(spec.target)
    tol = _primary_reached(spec.check)["tol"]

    def reset(model: Any, data: Any, rng: np.random.Generator) -> None:
        if spec.rig == "arm_reach":
            base.reset(model, data, rng)
        else:  # mirror block_push.reset but with the spec's goal; the block must start clear of it
            mujoco.mj_resetData(model, data)
            while True:
                block = rng.uniform(-0.3, 0.3, size=2)
                if np.linalg.norm(target[:2] - block) > base.MIN_START_TO_GOAL:
                    break
            while True:
                pusher = rng.uniform(-0.4, 0.4, size=2)
                if np.linalg.norm(pusher - block) > 0.15:
                    break
            data.qpos[0:2] = pusher
            data.qpos[2:4] = block
            data.qpos[4] = rng.uniform(-0.5, 0.5)
        data.mocap_pos[0] = target

    def check(history: Sequence[Sample]) -> Verdict:
        last = history[-1]
        metrics = {
            "final_distance": _primary_distance(spec, last),
            "min_distance": min(_primary_distance(spec, s) for s in history),
        }
        if _eval(spec.check, history, len(history) - 1, spec):
            metrics["time_to_success"] = last.t
            return Verdict("passed", None, f"check satisfied at t={last.t:.2f} s", metrics)
        if last.t >= deadline - 1e-9:
            msg = f"goal not met by t={last.t:.2f} s; closest approach {metrics['min_distance']:.3f} m, final distance {metrics['final_distance']:.3f} m. Goal: {render_english(spec)}"
            return Verdict("failed", "timeout", msg, metrics)
        return Verdict("running", None, "", metrics)

    def progress(history: Sequence[Sample]) -> float:
        if not history:
            return 0.0
        d0, df = _primary_distance(spec, history[0]), _primary_distance(spec, history[-1])
        if df <= tol:
            return 0.9
        return float(np.clip(0.9 * (d0 - df) / max(d0 - tol, tol), 0.0, 0.9))

    task = TaskSpec(
        name=name,
        difficulty="custom",
        goal=render_english(spec),
        xml_path=xml,
        readme_path=readme,
        reference_path=ref,
        control_hz=hz,
        time_limit=spec.time_limit,
        action_dim=base.TASK.action_dim,
        action_range=base.TASK.action_range,
        reset=reset,
        observe=base.observe,
        apply=base.apply,
        check=check,
        progress=progress,
        version=int(h[:12], 16),  # integer (RunResult.task_version must be an int): the first 48 bits of the spec hash
    )
    return _keep_compiled(h, task)


def _keep_compiled(h: str, task: TaskSpec) -> TaskSpec:
    # The temp dir lives exactly as long as this TaskSpec object: it is removed when the last reference goes away
    # (cache eviction alone never deletes files an in-flight run may still read) or at interpreter exit.
    weakref.finalize(task, shutil.rmtree, task.xml_path.parent, ignore_errors=True)
    with _COMPILED_LOCK:
        winner = _COMPILED.get(h)
        if winner is not None:  # another thread compiled the same spec meanwhile; keep one entry
            _COMPILED.move_to_end(h)
            return winner
        _COMPILED[h] = task
        while len(_COMPILED) > max(1, COMPILED_CACHE_MAX):
            _COMPILED.popitem(last=False)
    return task


# ---- zero-action gate -------------------------------------------------------------------------------------------
def zero_action_first_pass(spec: CustomTaskSpec, seed: int) -> int | None:
    """Run the compiled task's real scene/reset/check with an all-zero action; the first step at which the goal is
    met (0 means already satisfied at reset), or None if never within the step budget (same budget as episode.py)."""
    task = compile_task(spec)
    if spec.rig not in RIGS:
        from robocoder.backend import MujocoBackend

        return _do_nothing_first_pass(task, MujocoBackend(task), seed, None, math.inf)
    model = mujoco.MjModel.from_xml_path(str(task.xml_path))
    data = mujoco.MjData(model)
    task.reset(model, data, np.random.default_rng(seed))
    mujoco.mj_forward(model, data)
    substeps = max(1, round(1.0 / (task.control_hz * model.opt.timestep)))
    history: list[Sample] = []
    for k in range(round(task.time_limit * task.control_hz) + 1):
        history.append(Sample(k / task.control_hz, task.observe(model, data)))
        verdict = task.check(history)
        if verdict.status == "passed":
            return k
        if verdict.status == "failed":
            return None
        data.ctrl[:] = 0.0
        for _ in range(substeps):
            mujoco.mj_step(model, data)
    return None


def zero_action_satisfies(spec: CustomTaskSpec, seed: int) -> bool:
    return zero_action_first_pass(spec, seed) is not None


def _reject_trivial(k: int | None, seed: int) -> None:
    if k == 0:
        raise SpecError(f"trivially satisfied: the goal already holds at reset (seed {seed}), no action needed")
    if k is not None:
        raise SpecError(f"trivially satisfied: a zero-action controller meets the goal at step {k} (seed {seed})")


_BLOWN_UP = (mujoco.mjtWarning.mjWARN_BADQPOS, mujoco.mjtWarning.mjWARN_BADQVEL, mujoco.mjtWarning.mjWARN_BADQACC)


def _do_nothing_first_pass(task: TaskSpec, backend: Any, seed: int, params: Any, stop_cpu: float) -> int | None:
    """zero_action_first_pass for Menagerie tasks: the reset command is held through task.apply (servos hold their pose,
    motors stay off), and a simulation that blows up is refused. `params`: randomized physics, None for nominal."""
    model, data = backend.model, backend.data
    backend.randomize(params)
    backend.reset(seed)
    neutral = data.ctrl.copy()
    history: list[Sample] = []
    for k in range(round(task.time_limit * task.control_hz) + 1):
        # MuJoCo resets a diverged simulation by itself, so look at its warnings as well as at the state.
        if any(data.warning[w].number for w in _BLOWN_UP) or not (np.isfinite(data.qpos).all() and np.isfinite(data.qvel).all()):
            raise SpecError(f"unstable scene: the simulation diverges by step {k} with a do-nothing controller (seed {seed})")
        if time.thread_time() > stop_cpu:
            raise SpecError(f"too slow to check: the do-nothing rollouts need more than {GATE_CPU_S:g} s of CPU; "
                            "use a shorter time_limit or fewer objects")
        history.append(Sample(k / task.control_hz, task.observe(model, data)))
        verdict = task.check(history)
        if verdict.status != "running":
            return k if verdict.status == "passed" else None
        backend.apply(neutral)
        backend.step()
    return None


def _check_no_overlap(spec: CustomTaskSpec, backend: Any) -> None:
    """Objects must start clear of the robot and of each other (just touching is fine). Expects a fresh reset."""
    model, data = backend.model, backend.data
    solid = [g for g in range(model.ngeom) if (model.geom_contype[g] or model.geom_conaffinity[g])
             and model.geom_type[g] != mujoco.mjtGeom.mjGEOM_PLANE]
    for o in spec.objects:
        mine = model.body(f"prop_{o['name']}").geomadr[0]
        for g in solid:
            if g != mine and mujoco.mj_geomDistance(model, data, mine, g, 0.01, None) < -1e-4:
                other = model.body(model.geom_bodyid[g]).name.removeprefix("prop_")
                raise SpecError(f"object {o['name']} overlaps {other} at the start; move it")


_GATE_OK: set[str] = set()  # Menagerie specs that passed: registry entries are re-gated on every load


def _menagerie_gate(spec: CustomTaskSpec) -> None:
    """Do-nothing must fail, without instability, on every gate seed and also under the spec's randomized physics.
    There is no reference controller, so nothing here shows that the task can be solved."""
    from robocoder.backend import MujocoBackend
    from robocoder.randomize import load_config, sample_params

    key = spec_hash(spec)
    task = compile_task(spec)
    if key in _GATE_OK:
        return
    stop = time.thread_time() + GATE_CPU_S
    backend = MujocoBackend(task)
    config = load_config(task)
    for randomized in (False, True) if config else (False,):
        for seed in GATE_SEEDS:
            if not randomized:
                backend.reset(seed)
                _check_no_overlap(spec, backend)
            params = sample_params(task, seed, "", config) if randomized else None
            _reject_trivial(_do_nothing_first_pass(task, backend, seed, params, stop), seed)
    _GATE_OK.add(key)


def validate_gate(spec: CustomTaskSpec) -> None:
    """Reject specs a do-nothing controller would pass (checked over GATE_SEEDS). Raises SpecError."""
    if spec.rig not in RIGS:
        _menagerie_gate(spec)
        return
    for seed in GATE_SEEDS:
        _reject_trivial(zero_action_first_pass(spec, seed), seed)
    if spec.randomize is not None:
        _check_randomization_passable(spec)


_RAND_OK: set[str] = set()


def _check_randomization_passable(spec: CustomTaskSpec) -> None:
    """The requested physics must not break the rig's own reference: every gate seed the reference passes on nominal
    physics must also pass under the spec's randomization (held-out salt ""). Seeds the reference fails nominally
    (a goal it cannot meet) are ignored, so only the randomize ranges can cause a rejection."""
    from robocoder.episode import evaluate

    key = spec_hash(spec)
    if key in _RAND_OK:  # registry entries are re-gated on every load: do not rerun 10 episodes per load
        return
    task = compile_task(spec)
    with tempfile.TemporaryDirectory(prefix="robocoder_gate_") as tmp:
        out = Path(tmp)
        nominal = evaluate(task, task.reference_path, GATE_SEEDS, out / "nominal", render=False)
        rand = evaluate(task, task.reference_path, GATE_SEEDS, out / "rand", render=False, rand_salt="")
    bad = [a.seed for a, b in zip(nominal.seeds, rand.seeds) if a.passed and not b.passed]
    if bad:
        raise SpecError(f"randomize.ranges: the rig's reference controller fails seed(s) {bad} under these ranges "
                        "(it passes them on nominal physics); narrow latency_steps/actuator_gain_scale/etc.")
    _RAND_OK.add(key)
