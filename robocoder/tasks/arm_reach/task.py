from collections.abc import Sequence
from pathlib import Path

import mujoco
import numpy as np

from robocoder.types import Observation, Sample, TaskSpec, Verdict

HERE = Path(__file__).parent
DISTANCE_TOL = 0.02
SPEED_TOL = 0.05
HOLD_TIME = 0.5
TIME_LIMIT = 5.0


def reset(model: mujoco.MjModel, data: mujoco.MjData, rng: np.random.Generator) -> None:
    mujoco.mj_resetData(model, data)
    data.qpos[0] = rng.uniform(-0.3, 0.3)
    data.qpos[1] = rng.uniform(0.5, 1.1)
    radius = rng.uniform(0.3, 0.8)
    phi = rng.uniform(-1.0, 1.0)
    data.mocap_pos[0] = [radius * np.cos(phi), 0.0, radius * np.sin(phi)]


def observe(model: mujoco.MjModel, data: mujoco.MjData) -> Observation:
    jacp = np.zeros((3, model.nv))
    mujoco.mj_jacSite(model, data, jacp, None, model.site("ee").id)
    ee_vel = jacp @ data.qvel
    ee = data.site("ee").xpos
    target = data.mocap_pos[0]
    return {
        "q": data.qpos.tolist(),
        "qd": data.qvel.tolist(),
        "ee": [float(ee[0]), float(ee[2])],
        "ee_vel": [float(ee_vel[0]), float(ee_vel[2])],
        "target": [float(target[0]), float(target[2])],
    }


def apply(model: mujoco.MjModel, data: mujoco.MjData, action: np.ndarray) -> None:
    data.ctrl[:] = action


def distance(sample: Sample) -> float:
    return float(np.hypot(*(np.subtract(sample.obs["ee"], sample.obs["target"]))))


def speed(sample: Sample) -> float:
    return float(np.hypot(*sample.obs["ee_vel"]))


def is_settled(sample: Sample) -> bool:
    return distance(sample) < DISTANCE_TOL and speed(sample) < SPEED_TOL


def check(history: list[Sample]) -> Verdict:
    last = history[-1]
    metrics = {
        "final_distance": distance(last),
        "min_distance": min(distance(s) for s in history),
        "final_speed": speed(last),
    }
    streak_start = None
    for sample in reversed(history):
        if not is_settled(sample):
            break
        streak_start = sample.t
    if streak_start is not None and last.t - streak_start >= HOLD_TIME - 1e-9:
        metrics["time_to_success"] = last.t
        return Verdict("passed", None, f"end effector held on target from t={streak_start:.2f} s to t={last.t:.2f} s", metrics)
    if last.t >= TIME_LIMIT - 1e-9:
        message = (
            f"end effector was {metrics['final_distance']:.3f} m from the target at t={last.t:.2f} s moving at "
            f"{metrics['final_speed']:.3f} m/s (needs < {DISTANCE_TOL} m and < {SPEED_TOL} m/s for {HOLD_TIME} s)"
        )
        return Verdict("failed", "timeout", message, metrics)
    return Verdict("running", None, "", metrics)


def progress(history: Sequence[Sample]) -> float:
    """Graded progress in [0, 0.99] from final state and trailing settled-hold streak."""
    if not history:
        return 0.0
    last = history[-1]
    d0 = distance(history[0])
    df = distance(last)
    if df <= DISTANCE_TOL:
        dist_credit = 1.0
    else:
        dist_credit = float(np.clip((d0 - df) / max(d0 - DISTANCE_TOL, DISTANCE_TOL), 0.0, 1.0))
    vf = speed(last)
    speed_credit = float(np.clip(1.0 - max(0.0, vf - SPEED_TOL) / 0.5, 0.0, 1.0))
    streak_start = None
    for sample in reversed(history):
        if not is_settled(sample):
            break
        streak_start = sample.t
    hold_frac = min(max(0.0, last.t - streak_start) / HOLD_TIME, 1.0) if streak_start is not None else 0.0
    raw = 0.60 * dist_credit + 0.20 * dist_credit * speed_credit + 0.19 * hold_frac
    return float(np.clip(raw, 0.0, 0.99))


TASK = TaskSpec(
    name="arm_reach",
    difficulty="easy-medium",
    goal="Move a 2-link arm's end effector onto a target point and hold it still.",
    xml_path=HERE / "scene.xml",
    readme_path=HERE / "README.md",
    reference_path=HERE / "reference_controller.py",
    control_hz=50,
    time_limit=TIME_LIMIT,
    action_dim=2,
    action_range=(-15.0, 15.0),
    reset=reset,
    observe=observe,
    apply=apply,
    check=check,
    progress=progress,
    version=3,  # bump whenever check/reset/scene changes; v2: held-out seeds domain-randomized (randomize.toml); v3: partial credit progress()
)
