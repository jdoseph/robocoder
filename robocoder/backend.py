"""Robot backends: the thing the episode loop drives. MuJoCo today, a fake plant for tests, hardware later.

The safety envelope and the episode loop only see this interface, so a real-arm backend can be dropped in.
"""

from __future__ import annotations

import signal
import threading
from typing import Any, Callable, Mapping, Protocol, Sequence

import mujoco
import numpy as np

from robocoder.randomize import ModelRandomizer
from robocoder.render import Snapshot, snapshot
from robocoder.types import Observation, TaskSpec


class RobotBackend(Protocol):
    def reset(self, seed: int) -> None: ...

    def observe(self) -> Observation: ...

    def apply(self, action: Sequence[float]) -> None: ...

    def step(self) -> None: ...

    def torque_off(self) -> None:
        """Cut actuator power / zero the command. Must be idempotent and safe to call at any time."""
        ...


class MujocoBackend:
    def __init__(self, task: TaskSpec) -> None:
        self.task = task
        self.model = mujoco.MjModel.from_xml_path(str(task.xml_path))
        self.data = mujoco.MjData(self.model)
        self.substeps = round(1 / (task.control_hz * self.model.opt.timestep))
        self.torque_is_off = False
        self._randomizer = ModelRandomizer(self.model)

    def randomize(self, params: Mapping[str, Any] | None) -> None:
        """Apply (or, with None / the nominal dict, restore) domain-randomized physics. Call before reset()."""
        self._randomizer.apply(self.model, params)

    def reset(self, seed: int) -> None:
        self.task.reset(self.model, self.data, np.random.default_rng(seed))
        mujoco.mj_forward(self.model, self.data)
        self.torque_is_off = False

    def observe(self) -> Observation:
        return self.task.observe(self.model, self.data)

    def apply(self, action: Sequence[float]) -> None:
        self.task.apply(self.model, self.data, np.clip(action, *self.task.action_range))

    def step(self) -> None:
        for _ in range(self.substeps):
            mujoco.mj_step(self.model, self.data)

    def torque_off(self) -> None:
        self.data.ctrl[:] = 0.0
        self.torque_is_off = True

    def snapshot(self, t: float) -> Snapshot:
        return snapshot(self.data, t)

    @property
    def render_model(self) -> mujoco.MjModel:
        return self.model


class FakeBackend:
    """A sim-testable plant: records every call so tests can assert on ordering (e.g. torque_off after a trip)."""

    def __init__(
        self,
        action_dim: int,
        obs_fn: Callable[["FakeBackend"], Observation] | None = None,
        on_step: Callable[["FakeBackend"], None] | None = None,
        q0: Sequence[float] | None = None,
    ) -> None:
        self.action_dim = action_dim
        self.obs_fn, self.on_step = obs_fn, on_step
        self.actions: list[list[float]] = []
        self.events: list[str] = []
        self.torque_off_calls = 0
        self.torque_is_off = False
        self.steps = 0
        self.q0 = [float(x) for x in q0] if q0 is not None else [0.0] * action_dim
        self.q = list(self.q0)

    def reset(self, seed: int) -> None:
        self.events.append("reset")
        self.steps, self.q, self.torque_is_off = 0, list(self.q0), False

    def observe(self) -> Observation:
        self.events.append("observe")
        if self.obs_fn is not None:
            return self.obs_fn(self)
        n = self.action_dim  # never satisfies a reach-style check: the episode ends by timeout
        return {"q": list(self.q), "qd": [0.0] * n, "ee": [0.0, 0.0], "ee_vel": [0.0, 0.0], "target": [1.0, 1.0]}

    def apply(self, action: Sequence[float]) -> None:
        self.events.append("apply")
        self.actions.append([float(a) for a in action])

    def step(self) -> None:
        self.events.append("step")
        self.steps += 1
        if self.on_step is not None:
            self.on_step(self)

    def torque_off(self) -> None:
        self.events.append("torque_off")
        self.torque_off_calls += 1
        self.torque_is_off = True

    def snapshot(self, t: float) -> None:
        return None

    render_model = None


class SigintEstop:
    """Context manager: the first Ctrl-C latches a stop flag (read it as the envelope's estop); the second raises.

    Only installs a handler on the main thread (signal.signal raises elsewhere); off-thread it is an inert flag.
    """

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self.triggered = False
        self._previous: Any = None
        self._installed = False

    def __call__(self) -> bool:
        return self.triggered

    def _handler(self, signum: int, frame: Any) -> None:
        if self.triggered:
            raise KeyboardInterrupt
        self.triggered = True

    def __enter__(self) -> "SigintEstop":
        if self.enabled and threading.current_thread() is threading.main_thread():
            self._previous = signal.signal(signal.SIGINT, self._handler)
            self._installed = True
        return self

    def __exit__(self, *exc: object) -> None:
        if self._installed:
            signal.signal(signal.SIGINT, self._previous)
            self._installed = False


def combine_estops(*flags: Callable[[], bool] | None) -> Callable[[], bool] | None:
    active = [f for f in flags if f is not None]
    return (lambda: any(f() for f in active)) if active else None
