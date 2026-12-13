from pathlib import Path

import mujoco
import numpy as np

from robocoder.types import Observation, Sample, TaskSpec, Verdict

HERE = Path(__file__).parent
GOAL_TOL = 0.05
TIME_LIMIT = 15.0
MIN_START_TO_GOAL = 0.3


def reset(model: mujoco.MjModel, data: mujoco.MjData, rng: np.random.Generator) -> None:
    mujoco.mj_resetData(model, data)
    block = rng.uniform(-0.3, 0.3, size=2)
    while True:
        goal = rng.uniform(-0.3, 0.3, size=2)
        if np.linalg.norm(goal - block) > MIN_START_TO_GOAL:
            break
    while True:
        pusher = rng.uniform(-0.4, 0.4, size=2)
        if np.linalg.norm(pusher - block) > 0.15:
            break
    data.qpos[0:2] = pusher
    data.qpos[2:4] = block
    data.qpos[4] = rng.uniform(-0.5, 0.5)
    data.mocap_pos[0] = [goal[0], goal[1], 0.0]


def observe(model: mujoco.MjModel, data: mujoco.MjData) -> Observation:
    return {
        "pusher": data.qpos[0:2].tolist(),
        "pusher_vel": data.qvel[0:2].tolist(),
        "block": data.qpos[2:4].tolist(),
        "block_yaw": float(data.qpos[4]),
        "block_vel": data.qvel[2:4].tolist(),
        "block_yaw_rate": float(data.qvel[4]),
        "goal": data.mocap_pos[0, :2].tolist(),
    }


def apply(model: mujoco.MjModel, data: mujoco.MjData, action: np.ndarray) -> None:
    data.ctrl[:] = action


def distance(sample: Sample) -> float:
    return float(np.hypot(*np.subtract(sample.obs["block"], sample.obs["goal"])))


def check(history: list[Sample]) -> Verdict:
    last = history[-1]
    metrics = {"final_distance": distance(last), "min_distance": min(distance(s) for s in history)}
    if metrics["final_distance"] < GOAL_TOL:
        metrics["time_to_success"] = last.t
        return Verdict("passed", None, f"block reached the goal at t={last.t:.2f} s", metrics)
    if last.t >= TIME_LIMIT - 1e-9:
        message = (
            f"block was {metrics['final_distance']:.3f} m from the goal at t={last.t:.2f} s "
            f"(closest {metrics['min_distance']:.3f} m, needs < {GOAL_TOL} m)"
        )
        return Verdict("failed", "timeout", message, metrics)
    return Verdict("running", None, "", metrics)


TASK = TaskSpec(
    name="block_push",
    difficulty="medium",
    goal="Push a sliding block across a table onto a goal location with a planar pusher.",
    xml_path=HERE / "scene.xml",
    readme_path=HERE / "README.md",
    reference_path=HERE / "reference_controller.py",
    control_hz=50,
    time_limit=TIME_LIMIT,
    action_dim=2,
    action_range=(-0.5, 0.5),
    reset=reset,
    observe=observe,
    apply=apply,
    check=check,
    version=2,  # bump whenever check/reset/scene changes; v2: held-out seeds are domain-randomized (randomize.toml)
)
