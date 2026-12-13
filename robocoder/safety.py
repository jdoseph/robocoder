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
TRIP_CODES = (NONFINITE, JOINT_LIMIT, VEL_LIMIT, WATCHDOG, ESTOP, SUSTAINED)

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
        n = self.consecutive_clamp_trip
        if n is not None and (isinstance(n, bool) or not isinstance(n, int) or n < 1):
            raise ValueError("safety: consecutive_clamp_trip must be a positive integer")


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
    def __init__(self, config: SafetyConfig, action_dim: int, estop: Callable[[], bool] | None = None) -> None:
        self.config, self.n, self._estop = config, action_dim, estop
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

    def check_state(self, state: Mapping[str, Any], t: float) -> bool:
        """Measured-state checks (joint speed limit); trips and returns False on a violation."""
        c = self.config
        if self.tripped or c.qd_max is None:
            return not self.tripped
        qd = self._measured(state, "qd")
        if qd is None:
            self.trip(NONFINITE, f"measured joint velocities missing or non-finite at t={t:.2f} s")
            return False
        worst = max(abs(x) for x in qd)
        if worst > c.qd_max:
            self.trip(VEL_LIMIT, f"joint speed {worst:.2f} exceeded the {c.qd_max:g} limit at t={t:.2f} s")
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

        def limit(kind: str, lo: Sequence[float], hi: Sequence[float]) -> None:
            for i, a in enumerate(action):
                if not lo[i] <= a <= hi[i]:
                    action[i] = min(max(a, lo[i]), hi[i])
                    counts[kind] = 1  # counted per step, not per joint

        if self._torque is not None:
            limit("bounds", [-x for x in self._torque], self._torque)
        if self._q_min is not None:
            limit("bounds", self._q_min, self._q_max)
        if self._rel is not None:
            limit("relative_target", [m - r for m, r in zip(q, self._rel)], [m + r for m, r in zip(q, self._rel)])
        if self._delta is not None:
            limit("slew", [p - d for p, d in zip(self._prev, self._delta)], [p + d for p, d in zip(self._prev, self._delta)])
        if not self.check_state(state, t):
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
