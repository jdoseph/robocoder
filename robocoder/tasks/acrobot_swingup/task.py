import math
from collections.abc import Sequence
from pathlib import Path

import mujoco
import numpy as np

from robocoder.types import Observation, Sample, TaskSpec, Verdict

HERE = Path(__file__).parent
L1 = 1.0  # link lengths (m); the tip is the end of link 2
L2 = 1.0
TIP_HEIGHT = 1.6  # tip z (m, pivot at z = 0) must be at least this ...
HOLD_TIME = 1.0  # ... continuously for this long (s)
TIME_LIMIT = 40.0
TORQUE_LIMIT = 8.0
START_ANGLE = 0.1  # initial q1 and q2 are each uniform in [-START_ANGLE, START_ANGLE] rad, at rest
TOL = 1e-9


def reset(model: mujoco.MjModel, data: mujoco.MjData, rng: np.random.Generator) -> None:
    mujoco.mj_resetData(model, data)
    data.qpos[:] = rng.uniform(-START_ANGLE, START_ANGLE, size=2)


def observe(model: mujoco.MjModel, data: mujoco.MjData) -> Observation:
    q1, q2 = float(data.qpos[0]), float(data.qpos[1])
    w1, w2 = float(data.qvel[0]), float(data.qvel[1])
    a, wa = q1 + q2, w1 + w2  # absolute angle of link 2 and its rate
    return {
        "q": [q1, q2],
        "qd": [w1, w2],
        "tip": [L1 * math.sin(q1) + L2 * math.sin(a), -L1 * math.cos(q1) - L2 * math.cos(a)],
        "tip_vel": [L1 * math.cos(q1) * w1 + L2 * math.cos(a) * wa, L1 * math.sin(q1) * w1 + L2 * math.sin(a) * wa],
    }


def apply(model: mujoco.MjModel, data: mujoco.MjData, action: np.ndarray) -> None:
    data.ctrl[:] = action


def _height(sample: Sample) -> float:
    return float(sample.obs["tip"][1])


def _streaks(history: Sequence[Sample]) -> tuple[float, float | None]:
    """(longest span in seconds of consecutive samples at/above TIP_HEIGHT, time at which a span first reached HOLD_TIME)."""
    best, start, done = 0.0, None, None
    for s in history:
        if _height(s) >= TIP_HEIGHT:
            if start is None:
                start = s.t
            span = s.t - start
            best = max(best, span)
            if done is None and span >= HOLD_TIME - TOL:
                done = s.t
        else:
            start = None
    return best, done


def check(history: list[Sample]) -> Verdict:
    last = history[-1]
    heights = [_height(s) for s in history]
    longest, done = _streaks(history)
    metrics = {"max_tip_height": max(heights), "final_tip_height": heights[-1], "longest_hold": longest}
    if done is not None:
        metrics["time_to_success"] = done
        return Verdict("passed", None, f"tip stayed above {TIP_HEIGHT:g} m for {HOLD_TIME:g} s (done at t={done:.2f} s)", metrics)
    if last.t >= TIME_LIMIT - TOL:
        message = (
            f"tip never stayed above {TIP_HEIGHT:g} m for {HOLD_TIME:g} s before t={last.t:.2f} s "
            f"(highest {metrics['max_tip_height']:.2f} m, longest hold {longest:.2f} s)"
        )
        return Verdict("failed", "timeout", message, metrics)
    return Verdict("running", None, "", metrics)


def progress(history: Sequence[Sample]) -> float:
    """Half credit for the highest tip reached (hanging -2 m to the line), half for the longest hold; capped at 0.99."""
    if not history:
        return 0.0
    longest, _ = _streaks(history)
    top = max(_height(s) for s in history)
    height_credit = float(np.clip((top + L1 + L2) / (TIP_HEIGHT + L1 + L2), 0.0, 1.0))
    hold_credit = float(np.clip(longest / HOLD_TIME, 0.0, 1.0))
    return float(np.clip(0.5 * height_credit + 0.5 * hold_credit, 0.0, 0.99))


TASK = TaskSpec(
    name="acrobot_swingup",
    difficulty="expert",
    goal="Swing a two-link pendulum with a motor only at the elbow from hanging at rest up above a height line and hold it there.",
    xml_path=HERE / "scene.xml",
    readme_path=HERE / "README.md",
    reference_path=HERE / "reference_controller.py",
    control_hz=50,
    time_limit=TIME_LIMIT,
    action_dim=1,
    action_range=(-TORQUE_LIMIT, TORQUE_LIMIT),
    reset=reset,
    observe=observe,
    apply=apply,
    check=check,
    progress=progress,
    version=1,  # first release; bump whenever check/reset/scene changes
)
