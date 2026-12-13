"""Safety envelope: sits between a controller's raw action and the robot (sim today, hardware later).

Runs in the harness process, never in the jailed controller host. Pure Python: no MuJoCo, so the same code can wrap
a real-robot backend. Stages, in order: estop, sanitize, bounds, relative target (vs MEASURED q), slew, velocity
limit. A hard trip latches; afterwards filter() only returns a safe hold action.
"""

from __future__ import annotations

import math
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

NONFINITE, JOINT_LIMIT, VEL_LIMIT = "safety_nonfinite", "safety_joint_limit", "safety_vel_limit"
WATCHDOG, ESTOP, SUSTAINED = "safety_watchdog", "safety_estop", "safety_sustained_clamp"
WORKSPACE, FLOOR = "safety_workspace", "safety_floor"
TRIP_CODES = (NONFINITE, JOINT_LIMIT, VEL_LIMIT, WATCHDOG, ESTOP, SUSTAINED, WORKSPACE, FLOOR)

_EFFORT_ONLY = ("torque_max", "max_action_delta")
_POSITION_ONLY = ("q_min", "q_max", "max_relative_target")
_POSITIVE = ("torque_max", "max_relative_target", "max_action_delta", "qd_max", "watchdog_s")
_SCALAR = ("qd_max", "watchdog_s")


def _numbers(name: str, value: Any, positive: bool) -> tuple[float, ...]:
    items = value if isinstance(value, (list, tuple)) else [value]
    if not items or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in items):
        raise ValueError(f"safety: {name} must be a finite number or a list of finite numbers, got {value!r}")
    if positive and any(x <= 0 for x in items):
        raise ValueError(f"safety: {name} must be > 0, got {value!r}")
    return tuple(float(x) for x in items)


@dataclass(frozen=True)
class SafetyConfig:
    control: str = "effort"  # "effort": action = torques; "position": action = joint targets
    mode: str = "clamp"  # "clamp": count and continue; "strict": any clamp trips
    torque_max: Any = None  # effort: |a| <= torque_max (scalar or per joint)
    max_action_delta: Any = None  # effort: |a - a_prev| <= max_action_delta per step
    q_min: Any = None  # position: joint target bounds
    q_max: Any = None
    max_relative_target: Any = None  # position: |target - measured q| <= max_relative_target per step
    qd_max: Any = None  # hard limit on measured joint speed: trips
    watchdog_s: Any = None  # controller reply deadline: trips
    consecutive_clamp_trip: int | None = None  # N clamped steps in a row: trips
    fk_sites: Any = None  # sites (end effector, ...) whose forward-kinematics position is bounded
    fk_joints: Any = None  # joint names the action/q vector maps to (needed when the model has other joints)
    ee_box_min: Any = None  # workspace box for every fk site, world frame; set together with ee_box_max
    ee_box_max: Any = None
    table_z: Any = None  # fk sites must stay at or above this height
    check_target_fk: bool = False  # position control: also check fk(clamped target) before commanding it

    def __post_init__(self) -> None:
        if self.control not in ("effort", "position"):
            raise ValueError(f"safety: control must be 'effort' or 'position', got {self.control!r}")
        if self.mode not in ("clamp", "strict"):
            raise ValueError(f"safety: mode must be 'clamp' or 'strict', got {self.mode!r}")
        wrong = _POSITION_ONLY if self.control == "effort" else _EFFORT_ONLY
        for name in wrong:
            if getattr(self, name) is not None:
                raise ValueError(f"safety: {name} is not valid in {self.control} control")
        for name in (*_EFFORT_ONLY, *_POSITION_ONLY, *_SCALAR):
            value = getattr(self, name)
            if value is not None:
                vec = _numbers(name, value, name in _POSITIVE)
                if name in _SCALAR and len(vec) != 1:
                    raise ValueError(f"safety: {name} must be a single number")
                object.__setattr__(self, name, vec[0] if len(vec) == 1 else vec)
        if (self.q_min is None) != (self.q_max is None):
            raise ValueError("safety: q_min and q_max must be set together")
        if self.q_min is not None:
            lo, hi = _expand(self.q_min, 1), _expand(self.q_max, 1)
            width = max(len(lo), len(hi))
            if len(lo) not in (1, width) or len(hi) not in (1, width):
                raise ValueError("safety: q_min and q_max lengths do not match")
            if any(a >= b for a, b in zip(lo * (width // len(lo)), hi * (width // len(hi)))):
                raise ValueError("safety: q_min must be below q_max")
        self._validate_workspace()
        n = self.consecutive_clamp_trip
        if n is not None and (isinstance(n, bool) or not isinstance(n, int) or n < 1):
            raise ValueError("safety: consecutive_clamp_trip must be a positive integer")

    def _validate_workspace(self) -> None:
        if (self.ee_box_min is None) != (self.ee_box_max is None):
            raise ValueError("safety: ee_box_min and ee_box_max must be set together")
        if not isinstance(self.check_target_fk, bool):
            raise ValueError("safety: check_target_fk must be true or false")
        for name in ("ee_box_min", "ee_box_max"):
            value = getattr(self, name)
            if value is not None:
                vec = _numbers(name, value, False)
                if len(vec) != 3:
                    raise ValueError(f"safety: {name} must be [x, y, z]")
                object.__setattr__(self, name, vec)
        if self.ee_box_min is not None and any(a >= b for a, b in zip(self.ee_box_min, self.ee_box_max)):
            raise ValueError("safety: ee_box_min must be below ee_box_max on every axis")
        if self.table_z is not None:
            vec = _numbers("table_z", self.table_z, False)
            if len(vec) != 1:
                raise ValueError("safety: table_z must be a single number")
            object.__setattr__(self, "table_z", vec[0])
        if self.fk_joints is not None:
            object.__setattr__(self, "fk_joints", _names("fk_joints", self.fk_joints))
        bounded = self.ee_box_min is not None or self.table_z is not None
        if self.fk_sites is not None:
            object.__setattr__(self, "fk_sites", _names("fk_sites", self.fk_sites))
        elif bounded:
            raise ValueError("safety: ee_box_* / table_z need fk_sites")
        if (self.fk_sites is not None or self.fk_joints is not None or self.check_target_fk) and not bounded:
            raise ValueError("safety: fk_sites / fk_joints / check_target_fk need ee_box_min+ee_box_max or table_z")
        if self.check_target_fk and self.control != "position":
            raise ValueError("safety: check_target_fk is only valid in position control")

    @property
    def uses_fk(self) -> bool:
        return self.ee_box_min is not None or self.table_z is not None


def _names(name: str, value: Any) -> tuple[str, ...]:
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)) or not items or not all(isinstance(x, str) and x for x in items):
        raise ValueError(f"safety: {name} must be a non-empty list of names, got {value!r}")
    return tuple(items)


def _expand(value: Any, n: int) -> tuple[float, ...]:
    return tuple(value) if isinstance(value, tuple) else (float(value),) * n


def _vec(value: Any, n: int, name: str) -> tuple[float, ...] | None:
    if value is None:
        return None
    out = _expand(value, n)
    if len(out) != n:
        raise ValueError(f"safety: {name} has {len(out)} entries but the action has {n}")
    return out


def load_safety_config(path: Path) -> SafetyConfig:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    unknown = sorted(set(raw) - set(SafetyConfig.__dataclass_fields__))
    if unknown:
        raise ValueError(f"safety: unknown keys in {path}: {', '.join(unknown)}")
    return SafetyConfig(**raw)


def task_safety_config(task: Any) -> SafetyConfig | None:
    """A task opts in by shipping safety.toml next to its scene (so it is part of the task hash)."""
    path = Path(task.xml_path).parent / "safety.toml"
    return load_safety_config(path) if path.is_file() else None


@dataclass
class SafetySummary:
    total_steps: int = 0
    clamped_steps: int = 0
    clamp_counts: dict[str, int] = field(default_factory=dict)
    trip_reason: str | None = None


class SafetyEnvelope:
    def __init__(
        self,
        config: SafetyConfig,
        action_dim: int,
        estop: Callable[[], bool] | None = None,
        fk: Callable[[Sequence[float]], Mapping[str, Sequence[float]]] | None = None,
    ) -> None:
        self.config, self.n, self._estop, self._fk = config, action_dim, estop, fk
        if config.uses_fk and fk is None:
            raise ValueError("safety: workspace/floor bounds need an fk callable (q -> {site: (x, y, z)})")
        c = config
        self._torque = _vec(c.torque_max, action_dim, "torque_max")
        self._delta = _vec(c.max_action_delta, action_dim, "max_action_delta")
        self._q_min, self._q_max = _vec(c.q_min, action_dim, "q_min"), _vec(c.q_max, action_dim, "q_max")
        self._rel = _vec(c.max_relative_target, action_dim, "max_relative_target")
        self._prev = [0.0] * action_dim  # start from rest
        self._last_q: list[float] | None = None
        self._streak = 0
        self._summary = SafetySummary()
        self.trip_message = ""

    @property
    def trip_reason(self) -> str | None:
        return self._summary.trip_reason

    @property
    def tripped(self) -> bool:
        return self._summary.trip_reason is not None

    def summary(self) -> SafetySummary:
        return SafetySummary(**{**asdict(self._summary), "clamp_counts": dict(self._summary.clamp_counts)})

    def trip(self, code: str, message: str) -> None:
        """Latch a hard trip. The first one wins."""
        if not self.tripped:
            self._summary.trip_reason, self.trip_message = code, message

    def _safe_action(self) -> list[float]:
        if self.config.control == "position" and self._last_q is not None:
            return list(self._last_q)  # hold position
        return [0.0] * self.n

    def _measured(self, state: Mapping[str, Any], key: str) -> list[float] | None:
        v = state.get(key)
        try:
            out = [float(x) for x in v]  # type: ignore[union-attr]
        except (TypeError, ValueError):
            return None
        return out if len(out) == self.n and all(math.isfinite(x) for x in out) else None

    def _check_pose(self, q: Sequence[float], t: float, what: str) -> bool:
        """Workspace box and table floor for every fk site at joint vector q; trips and returns False on a violation."""
        c = self.config
        try:
            sites = self._fk(q)  # type: ignore[misc]
            points = {k: [float(x) for x in v] for k, v in sites.items()}
            ok = bool(points) and set(c.fk_sites) <= set(points) and all(len(p) == 3 and all(math.isfinite(x) for x in p) for p in points.values())
        except Exception:  # fail closed: a broken fk must never read as 'inside the workspace'
            ok = False
        if not ok:
            self.trip(NONFINITE, f"forward kinematics of the {what} failed or was non-finite at t={t:.2f} s")
            return False
        for site, p in points.items():
            if c.table_z is not None and p[2] < c.table_z:
                self.trip(FLOOR, f"{site} {what} z={p[2]:.3f} m is below the table (z={c.table_z:g}) at t={t:.2f} s")
                return False
            if c.ee_box_min is not None and not all(lo <= x <= hi for x, lo, hi in zip(p, c.ee_box_min, c.ee_box_max)):
                self.trip(
                    WORKSPACE,
                    f"{site} {what} at ({p[0]:.3f}, {p[1]:.3f}, {p[2]:.3f}) m left the workspace box at t={t:.2f} s",
                )
                return False
        return True

    def check_state(self, state: Mapping[str, Any], t: float) -> bool:
        """Measured-state checks (joint speed limit, workspace/floor via fk); trips and returns False on a violation."""
        c = self.config
        if not self.tripped and self._estop is not None and self._estop():
            self.trip(ESTOP, f"emergency stop at t={t:.2f} s")
        if self.tripped:
            return False
        if c.qd_max is not None:
            qd = self._measured(state, "qd")
            if qd is None:
                self.trip(NONFINITE, f"measured joint velocities missing or non-finite at t={t:.2f} s")
                return False
            worst = max(abs(x) for x in qd)
            if worst > c.qd_max:
                self.trip(VEL_LIMIT, f"joint speed {worst:.2f} exceeded the {c.qd_max:g} limit at t={t:.2f} s")
                return False
        if c.uses_fk:
            q = self._measured(state, "q")
            if q is None:
                self.trip(NONFINITE, f"measured joint positions missing or non-finite at t={t:.2f} s")
                return False
            if not self._check_pose(q, t, "measured pose"):
                return False
        return True

    def filter(self, raw: Sequence[float], state: Mapping[str, Any], t: float) -> list[float]:
        c = self.config
        q = self._measured(state, "q")
        if q is not None:
            self._last_q = q
        if not self.tripped and self._estop is not None and self._estop():
            self.trip(ESTOP, f"emergency stop at t={t:.2f} s")
        if self.tripped:
            return self._safe_action()
        try:
            action = [float(a) for a in raw]
        except (TypeError, ValueError, OverflowError):  # OverflowError: int beyond float range
            action = []
        if len(action) != self.n or not all(math.isfinite(a) for a in action):
            self.trip(NONFINITE, f"action was not {self.n} finite numbers at t={t:.2f} s")
            return self._safe_action()
        if (self._rel is not None or c.control == "position" and self._q_min is not None) and q is None:
            self.trip(NONFINITE, f"measured joint positions missing or non-finite at t={t:.2f} s")
            return self._safe_action()

        counts: dict[str, int] = {}

        def limit(kind: str, lo: Sequence[float], hi: Sequence[float], tol: Sequence[float] | None = None) -> None:
            for i, a in enumerate(action):
                if not lo[i] <= a <= hi[i]:
                    action[i] = min(max(a, lo[i]), hi[i])
                    if tol is None or abs(a - action[i]) > tol[i]:
                        counts[kind] = 1  # counted per step, not per joint

        if self._torque is not None:
            limit("bounds", [-x for x in self._torque], self._torque)
        if self._rel is not None:
            limit("relative_target", [m - r for m, r in zip(q, self._rel)], [m + r for m, r in zip(q, self._rel)])
        if self._delta is not None:
            limit("slew", [p - d for p, d in zip(self._prev, self._delta)], [p + d for p, d in zip(self._prev, self._delta)])
        if self._q_min is not None:
            # Applied last so no earlier stage can push the output outside the bounds. Overshoots under 1% of the
            # span (soft joint limits let measured q settle slightly past the range) are still clamped but not counted,
            # so holding the measured position at a limit is not a "stuck controller".
            tol = [0.01 * (h - l) for l, h in zip(self._q_min, self._q_max)]
            limit("bounds", self._q_min, self._q_max, tol)
        if not self.check_state(state, t):
            return self._safe_action()
        if c.check_target_fk and not self._check_pose(action, t, "commanded target"):
            return self._safe_action()
        if counts and c.mode == "strict":
            self.trip(JOINT_LIMIT, f"strict mode: command clamped ({', '.join(counts)}) at t={t:.2f} s")
            return self._safe_action()

        s = self._summary
        s.total_steps += 1
        self._streak = self._streak + 1 if counts else 0
        if counts:
            s.clamped_steps += 1
            for kind, k in counts.items():
                s.clamp_counts[kind] = s.clamp_counts.get(kind, 0) + k
        if c.consecutive_clamp_trip is not None and self._streak >= c.consecutive_clamp_trip:
            self.trip(SUSTAINED, f"{self._streak} consecutive clamped steps at t={t:.2f} s")
            return self._safe_action()
        self._prev = action
        return action


def aggregate_safety(summaries: Sequence[Mapping[str, Any] | None]) -> dict[str, Any] | None:
    """Roll per-seed summaries up for a run record; None when no seed had an envelope."""
    present = [s for s in summaries if s]
    if not present:
        return None
    total = sum(s["total_steps"] for s in present)
    clamped = sum(s["clamped_steps"] for s in present)
    return {
        "total_steps": total,
        "clamped_steps": clamped,
        "clamp_pct": round(100 * clamped / total, 2) if total else 0.0,
        "trip_reasons": sorted({s["trip_reason"] for s in present if s["trip_reason"]}),
    }
