from collections.abc import Sequence
from pathlib import Path

import mujoco
import numpy as np

from robocoder.types import Observation, Sample, TaskSpec, Verdict

HERE = Path(__file__).parent
GOAL_TOL = 0.05
TIME_LIMIT = 20.0
WALL_X = 0.0  # both wall segments are centred on x = 0
WALL_HALF_X = 0.03
WALL_HALF_Y = 0.25
GAP_CENTER_RANGE = 0.10  # gap centre y ~ U(-0.10, 0.10)
GAP_WIDTH_RANGE = (0.15, 0.19)  # clear opening between the two wall segments
BLOCK_X_RANGE = (0.25, 0.50)  # |x| of block start and of goal (opposite sides of the wall)
Y_RANGE = 0.30
PUSHER_MIN_ABS_X = 0.12
PUSHER_MAX_ABS_X = 0.50
PUSHER_MAX_ABS_Y = 0.40
PUSHER_MIN_FROM_BLOCK = 0.15
YAW_RANGE = 0.5


def reset(model: mujoco.MjModel, data: mujoco.MjData, rng: np.random.Generator) -> None:
    mujoco.mj_resetData(model, data)
    side = 1.0 if rng.random() < 0.5 else -1.0  # +1: block starts on the left (x < 0), goal on the right
    block = np.array([-side * rng.uniform(*BLOCK_X_RANGE), rng.uniform(-Y_RANGE, Y_RANGE)])
    goal = np.array([side * rng.uniform(*BLOCK_X_RANGE), rng.uniform(-Y_RANGE, Y_RANGE)])
    gap_center = rng.uniform(-GAP_CENTER_RANGE, GAP_CENTER_RANGE)
    gap_width = rng.uniform(*GAP_WIDTH_RANGE)
    while True:
        pusher = np.array([rng.choice([-1.0, 1.0]) * rng.uniform(PUSHER_MIN_ABS_X, PUSHER_MAX_ABS_X), rng.uniform(-PUSHER_MAX_ABS_Y, PUSHER_MAX_ABS_Y)])
        if np.linalg.norm(pusher - block) > PUSHER_MIN_FROM_BLOCK:
            break
    data.qpos[0:2] = pusher
    data.qpos[2:4] = block
    data.qpos[4] = rng.uniform(-YAW_RANGE, YAW_RANGE)
    data.mocap_pos[model.body("goal").mocapid[0]] = [goal[0], goal[1], 0.0]
    data.mocap_pos[model.body("wall_upper").mocapid[0]] = [WALL_X, gap_center + gap_width / 2 + WALL_HALF_Y, 0.0]
    data.mocap_pos[model.body("wall_lower").mocapid[0]] = [WALL_X, gap_center - gap_width / 2 - WALL_HALF_Y, 0.0]


def _wall(model: mujoco.MjModel, data: mujoco.MjData, name: str) -> list[float]:
    cx, cy = data.mocap_pos[model.body(name).mocapid[0], :2]
    hx, hy = model.geom(f"{name}_geom").size[:2]
    return [float(cx), float(cy), float(hx), float(hy)]


def observe(model: mujoco.MjModel, data: mujoco.MjData) -> Observation:
    return {
        "pusher": data.qpos[0:2].tolist(),
        "pusher_vel": data.qvel[0:2].tolist(),
        "block": data.qpos[2:4].tolist(),
        "block_yaw": float(data.qpos[4]),
        "block_vel": data.qvel[2:4].tolist(),
        "block_yaw_rate": float(data.qvel[4]),
        "goal": data.mocap_pos[model.body("goal").mocapid[0], :2].tolist(),
        "wall_upper": _wall(model, data, "wall_upper"),
        "wall_lower": _wall(model, data, "wall_lower"),
    }


def apply(model: mujoco.MjModel, data: mujoco.MjData, action: np.ndarray) -> None:
    data.ctrl[:] = action


def distance(sample: Sample) -> float:
    return float(np.hypot(*np.subtract(sample.obs["block"], sample.obs["goal"])))


def check(history: list[Sample]) -> Verdict:
    last = history[-1]
    dists = [distance(s) for s in history]
    metrics = {"final_distance": dists[-1], "min_distance": min(dists)}
    for s, d in zip(history, dists):
        if d < GOAL_TOL:
            metrics["time_to_success"] = s.t
            return Verdict("passed", None, f"block reached the goal at t={s.t:.2f} s", metrics)
    if last.t >= TIME_LIMIT - 1e-9:
        message = (
            f"block was {metrics['final_distance']:.3f} m from the goal at t={last.t:.2f} s "
            f"(closest {metrics['min_distance']:.3f} m, needs < {GOAL_TOL} m)"
        )
        return Verdict("failed", "timeout", message, metrics)
    return Verdict("running", None, "", metrics)


CONTACT_DIST = 0.09  # pusher radius (0.03) + block half-diagonal (~0.057)


def path_distance(obs: Observation) -> float:
    """Length of the shortest route for the block centre to the goal: straight if on the goal's side of the wall, else via the gap centre."""
    block, goal = np.asarray(obs["block"], dtype=float), np.asarray(obs["goal"], dtype=float)
    up, lo = obs["wall_upper"], obs["wall_lower"]
    gate = np.array([up[0], 0.5 * ((up[1] - up[3]) + (lo[1] + lo[3]))])
    if (block[0] - up[0]) * (goal[0] - up[0]) > 0:
        return float(np.linalg.norm(goal - block))
    return float(np.linalg.norm(gate - block) + np.linalg.norm(goal - gate))


def progress(history: Sequence[Sample]) -> float:
    """Best route progress (shortest block-to-goal path through the wall gap) reached so far, plus a small pusher-contact credit, capped at 0.99."""
    if not history:
        return 0.0
    first, last = history[0], history[-1]
    d0 = path_distance(first.obs)
    best = min(path_distance(s.obs) for s in history)
    if min(distance(s) for s in history) < GOAL_TOL:
        block_credit = 1.0
    else:
        block_credit = float(np.clip((d0 - best) / max(d0 - GOAL_TOL, GOAL_TOL), 0.0, 1.0))
    moved = max(float(np.hypot(*np.subtract(s.obs["block"], first.obs["block"]))) for s in history)
    contact_credit = float(np.clip(moved / 0.02, 0.0, 1.0))
    return float(np.clip(0.05 * contact_credit + 0.94 * block_credit, 0.0, 0.99))


TASK = TaskSpec(
    name="block_push_wall",
    difficulty="hard",
    goal="Push a sliding block through a gap in a wall onto a goal on the far side with a planar pusher.",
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
    progress=progress,
    version=2,  # 1: first release; 2: brief corrections (servo gain wording, held-out disclosure, noise-after-wrap); bump whenever check/reset/scene changes
)
