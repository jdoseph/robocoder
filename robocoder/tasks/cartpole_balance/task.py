from collections.abc import Sequence
from pathlib import Path

import mujoco
import numpy as np

from robocoder.types import Observation, Sample, TaskSpec, Verdict

HERE = Path(__file__).parent
ANGLE_LIMIT = 0.35
CART_LIMIT = 2.0
DURATION = 10.0


def reset(model: mujoco.MjModel, data: mujoco.MjData, rng: np.random.Generator) -> None:
    mujoco.mj_resetData(model, data)
    data.qpos[1] = rng.choice([-1, 1]) * rng.uniform(0.05, 0.2)


def observe(model: mujoco.MjModel, data: mujoco.MjData) -> Observation:
    return {
        "cart_x": float(data.qpos[0]),
        "cart_v": float(data.qvel[0]),
        "pole_angle": float(data.qpos[1]),
        "pole_vel": float(data.qvel[1]),
    }


def apply(model: mujoco.MjModel, data: mujoco.MjData, action: np.ndarray) -> None:
    data.ctrl[:] = action


def check(history: list[Sample]) -> Verdict:
    last = history[-1]
    max_angle = max(abs(s.obs["pole_angle"]) for s in history)
    max_x = max(abs(s.obs["cart_x"]) for s in history)
    metrics = {"max_angle": max_angle, "max_cart_x": max_x}
    for s in history:
        angle = abs(s.obs["pole_angle"])
        if angle >= ANGLE_LIMIT:
            return Verdict("failed", "pole_fell", f"pole angle reached {angle:.2f} rad at t={s.t:.2f} s (limit {ANGLE_LIMIT})", metrics)
        x = abs(s.obs["cart_x"])
        if x >= CART_LIMIT:
            return Verdict("failed", "cart_out_of_range", f"cart reached x={x:.2f} m at t={s.t:.2f} s (limit {CART_LIMIT})", metrics)
    if last.t >= DURATION - 1e-9:
        return Verdict("passed", None, f"pole stayed up for {DURATION:g} s (max angle {max_angle:.2f} rad)", metrics)
    return Verdict("running", None, "", metrics)


def progress(history: Sequence[Sample]) -> float:
    """Fraction of the time limit survived before the first failure sample, capped at 0.99."""
    if not history:
        return 0.0
    for s in history:
        if abs(s.obs["pole_angle"]) >= ANGLE_LIMIT or abs(s.obs["cart_x"]) >= CART_LIMIT:
            return float(np.clip(s.t / DURATION, 0.0, 0.99))
    return float(np.clip(history[-1].t / DURATION, 0.0, 0.99))


TASK = TaskSpec(
    name="cartpole_balance",
    difficulty="easy",
    goal="Balance a pole upright on a moving cart for 10 s.",
    xml_path=HERE / "scene.xml",
    readme_path=HERE / "README.md",
    reference_path=HERE / "reference_controller.py",
    control_hz=50,
    time_limit=DURATION,
    action_dim=1,
    action_range=(-10.0, 10.0),
    reset=reset,
    observe=observe,
    apply=apply,
    check=check,
    progress=progress,
    version=4,  # bump whenever check/reset/scene changes; v3: held-out seeds domain-randomized (randomize.toml); v4: partial credit progress()
)
