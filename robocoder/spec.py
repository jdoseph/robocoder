"""CustomTaskSpec: typed, validated, deterministic task spec for the playground (design: docs/design/playground.md, slice 2).

Untrusted input (e.g. LLM output) is only ever parsed through CustomTaskSpec.from_json; nothing here executes spec content.

Rigs: ``arm_reach`` (goal "reach") and ``block_push`` (goal "push"). arm_reach has no pushable object and cannot get one
without changing its task_hash/version, so push goals reuse the existing block_push rig. The success condition is a
closed AST of check terms (reached, within_limit, held_for, all, any), validated from JSON only and covered by the spec
hash. compile_task() builds a runnable TaskSpec in-process; the only files it writes are a temp dir (scene copy, README,
spec.json) so task_hash covers the spec. Custom tasks never enter robocoder.tasks.TASKS.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import shutil
import tempfile
import threading
import tomllib
import weakref
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence

import mujoco
import numpy as np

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
SUPPORTED_GOALS = ("reach", "push")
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
}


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


def _parse_term(raw: Any, rig: str, path: str, depth: int, counter: list[int]) -> dict[str, Any]:
    if depth > MAX_TERM_DEPTH:
        raise SpecError(f"{path}: terms nested deeper than the depth limit {MAX_TERM_DEPTH}")
    counter[0] += 1
    if counter[0] > MAX_TERM_NODES:
        raise SpecError(f"check has too many terms (limit {MAX_TERM_NODES})")
    if not isinstance(raw, dict):
        raise SpecError(f"{path} must be a JSON object, got {type(raw).__name__}")
    op = raw.get("op")
    if not isinstance(op, str) or op not in TERM_OPS:
        raise SpecError(f"{path}: unknown op {op!r}; allowed: {list(TERM_OPS)}")
    allowed = _TERM_KEYS[op]
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise SpecError(f"{path}: unknown keys {unknown}")
    missing = sorted(allowed - set(raw))
    if missing:
        raise SpecError(f"{path}: missing keys {missing}")
    subjects = RIGS[rig]["subjects"]
    if op in ("reached", "within_limit"):
        if not isinstance(raw["subject"], str) or raw["subject"] not in subjects:
            raise SpecError(f"{path}: subject must be one of {list(subjects)} for rig {rig}, got {raw['subject']!r}")
    if op == "reached":
        at = raw["at"]
        if at == "target":
            pass
        elif isinstance(at, list) and len(at) == 2:
            at = [_num(c, f"{path}.at[{i}]") for i, c in enumerate(at)]
            if any(abs(c) > AT_LIMIT for c in at):
                raise SpecError(f"{path}.at coordinates must be within +-{AT_LIMIT} m")
        else:
            raise SpecError(f'{path}.at must be "target" or a list of 2 numbers')
        tol = _num(raw["tol"], f"{path}.tol")
        if not TOLERANCE_RANGE[0] <= tol <= TOLERANCE_RANGE[1]:
            raise SpecError(f"{path}.tol {tol} out of range {list(TOLERANCE_RANGE)} m")
        return {"op": op, "subject": raw["subject"], "at": at, "tol": tol}
    if op == "within_limit":
        if raw["quantity"] not in QUANTITIES:
            raise SpecError(f"{path}.quantity must be one of {list(QUANTITIES)}, got {raw['quantity']!r}")
        mx = _num(raw["max"], f"{path}.max")
        if not 0.0 < mx <= LIMIT_MAX:
            raise SpecError(f"{path}.max {mx} out of range (0, {LIMIT_MAX}]")
        return {"op": op, "subject": raw["subject"], "quantity": raw["quantity"], "max": mx}
    if op == "held_for":
        secs = _num(raw["seconds"], f"{path}.seconds")
        if not HELD_FOR_RANGE[0] <= secs <= HELD_FOR_RANGE[1]:
            raise SpecError(f"{path}.seconds {secs} out of range {list(HELD_FOR_RANGE)} s")
        return {"op": op, "term": _parse_term(raw["term"], rig, f"{path}.term", depth + 1, counter), "seconds": secs}
    terms = raw["terms"]
    if not isinstance(terms, list) or not 1 <= len(terms) <= MAX_CHILDREN:
        raise SpecError(f"{path}.terms must be a list of 1..{MAX_CHILDREN} terms")
    return {"op": op, "terms": [_parse_term(t, rig, f"{path}.terms[{i}]", depth + 1, counter) for i, t in enumerate(terms)]}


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


@dataclass(frozen=True)
class CustomTaskSpec:
    target: tuple[float, float, float]
    tolerance: float
    time_limit: float
    rig: str = "arm_reach"
    goal: str = "reach"
    check: Any = field(default=None)  # check-term dict; None means the rig default (always normalised to a dict)
    randomize: Any = field(default=None)  # held-out domain randomization ({"ranges": ...}); None = nominal physics

    def __post_init__(self) -> None:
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
        if not any(n["op"] == "reached" for n in _walk(check)):
            raise SpecError("check must contain at least one reached term (a goal needs a target to reach)")
        object.__setattr__(self, "check", check)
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
        unknown = sorted(set(d) - _KEYS - _OPTIONAL_KEYS)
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
            target=tuple(d["target"]),
            tolerance=d["tolerance"],
            time_limit=d["time_limit"],
            rig=d["rig"],
            goal=d["goal"],
            check=d.get("check", None) if "check" in d else None,
            randomize=_parse_randomize(d["randomize"]) if "randomize" in d else None,
        )

    def to_dict(self) -> dict[str, Any]:
        d = self._base_dict()
        if self.randomize is not None:  # absent when unset, so specs without it keep their original hash
            d["randomize"] = copy.deepcopy(self.randomize)
        return d

    def _base_dict(self) -> dict[str, Any]:
        return {
            "rig": self.rig,
            "goal": self.goal,
            "target": list(self.target),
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


def _plane_target(spec: CustomTaskSpec) -> tuple[float, float]:
    i, j = RIGS[spec.rig]["plane"]
    return spec.target[i], spec.target[j]


def _clause(term: dict[str, Any], spec: CustomTaskSpec) -> str:
    op = term["op"]
    if op == "reached":
        a, b = _plane_target(spec) if term["at"] == "target" else term["at"]
        return f"the {SUBJECT_NAMES[term['subject']]} is within {_fmt(term['tol'])} m of the point ({_fmt(a)}, {_fmt(b)}) m"
    if op == "within_limit":
        who = SUBJECT_NAMES[term["subject"]]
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
    rig = tomllib.loads((base_dir / "randomize.toml").read_text(encoding="utf-8"))
    nominal = {k: [1.0, 1.0] if k.endswith("_scale") else [0, 0] if k == "latency_steps" else [0.0, 0.0] for k in RANDOMIZE_BOUNDS}
    ranges = {**nominal, **spec.randomize["ranges"]}
    lines = ["enabled = true", "", "[ranges]"] + [f"{k} = {json.dumps(ranges[k])}" for k in RANDOMIZE_BOUNDS]
    noise = rig.get("noise", {})
    lines += ["", "[noise]", f"q_keys = {json.dumps(list(noise.get('q_keys', ())))}", f"qd_keys = {json.dumps(list(noise.get('qd_keys', ())))}"]
    return "\n".join(lines) + "\n"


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
    # The temp dir lives exactly as long as this TaskSpec object: it is removed when the last reference goes away
    # (cache eviction alone never deletes files an in-flight run may still read) or at interpreter exit.
    weakref.finalize(task, shutil.rmtree, xml.parent, ignore_errors=True)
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


def validate_gate(spec: CustomTaskSpec) -> None:
    """Reject specs a do-nothing controller would pass (checked over GATE_SEEDS). Raises SpecError."""
    for seed in GATE_SEEDS:
        k = zero_action_first_pass(spec, seed)
        if k == 0:
            raise SpecError(f"trivially satisfied: the goal already holds at reset (seed {seed}), no action needed")
        if k is not None:
            raise SpecError(f"trivially satisfied: a zero-action controller meets the goal at step {k} (seed {seed})")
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
