from pathlib import Path

import mujoco
import numpy as np

from robocoder.tasks.so101_reach.task import (  # shared LeRobot-compatible joint interface
    JOINTS,
    N_ARM,
    NORM_HI,
    NORM_LO,
    joint_ranges,
    to_normalized,
    to_radians,
)
from robocoder.types import Observation, Sample, TaskSpec, Verdict

HERE = Path(__file__).parent
CUBE_HALF = 0.0125
GOAL_TOL = 0.03  # cube centre within this xy distance of the goal centre
REST_Z_TOL = 0.004  # cube centre within this of resting on the table (CUBE_HALF)
SPEED_TOL = 0.02  # m/s
LIFT_Z = 0.03  # cube centre must exceed this at some point ("lifted")
HOLD_TIME = 0.5
TIME_LIMIT = 15.0
GRIPPER_BODIES = ("gripper", "moving_jaw_so101_v1")


def reset(model: mujoco.MjModel, data: mujoco.MjData, rng: np.random.Generator) -> None:
    mujoco.mj_resetData(model, data)
    lo, hi = joint_ranges(model)
    # Cube on the table in front of the arm on one side, goal zone on the other side, at least 0.1 m apart.
    r_c, a_c = rng.uniform(0.17, 0.235), rng.uniform(-0.75, -0.3)
    r_g, a_g = rng.uniform(0.17, 0.235), rng.uniform(0.3, 0.75)
    if rng.random() < 0.5:
        a_c, a_g = -a_c, -a_g
    cube_xy = r_c * np.array([np.cos(a_c), np.sin(a_c)]) + [0.0388, 0.0]
    goal_xy = r_g * np.array([np.cos(a_g), np.sin(a_g)]) + [0.0388, 0.0]
    yaw = rng.uniform(-0.3, 0.3)
    start = (lo + hi) / 2 + rng.uniform(-0.05, 0.05, 6) * (hi - lo)  # near the range centre, at rest, holding that pose
    start[5] = lo[5] + 0.5 * (hi[5] - lo[5])
    mujoco.mj_resetData(model, data)
    data.qpos[:6] = start
    data.ctrl[:6] = start
    adr = model.joint("cube_free").qposadr[0]
    data.qpos[adr : adr + 7] = [cube_xy[0], cube_xy[1], CUBE_HALF, np.cos(yaw / 2), 0, 0, np.sin(yaw / 2)]
    data.mocap_pos[0] = [goal_xy[0], goal_xy[1], 0.001]


def _contacts(model: mujoco.MjModel, data: mujoco.MjData) -> list[float]:
    """[contacts with the fixed jaw/gripper body, with the moving jaw, with any other robot body]."""
    cube = model.geom("cube").id
    counts = [0.0, 0.0, 0.0]
    for c in data.contact[: data.ncon]:
        if cube not in (c.geom1, c.geom2):
            continue
        other = c.geom2 if c.geom1 == cube else c.geom1
        body = model.body(model.geom_bodyid[other]).name
        if body == "world":
            continue
        counts[GRIPPER_BODIES.index(body) if body in GRIPPER_BODIES else 2] += 1.0
    return counts


def observe(model: mujoco.MjModel, data: mujoco.MjData) -> Observation:
    mujoco.mj_kinematics(model, data)  # mj_step leaves site poses / contacts one substep stale vs qpos
    mujoco.mj_comPos(model, data)
    mujoco.mj_collision(model, data)
    lo, hi = joint_ranges(model)
    q_rad = data.qpos[:6].copy()
    q_norm = to_normalized(q_rad, lo, hi)
    adr, dof = model.joint("cube_free").qposadr[0], model.joint("cube_free").dofadr[0]
    return {
        "q": [float(x) for x in q_norm],  # normalized, same space and order as the action
        "q_rad": q_rad.tolist(),
        "qd": data.qvel[:6].tolist(),  # rad/s
        "state": {f"{n}.pos": float(v) for n, v in zip(JOINTS, q_norm)},  # LeRobot-style keys
        "ee": [float(x) for x in data.site("gripperframe").xpos],  # m, fixed-jaw tip in the base frame
        "cube": [float(x) for x in data.qpos[adr : adr + 3]],  # m, cube centre
        "cube_quat": [float(x) for x in data.qpos[adr + 3 : adr + 7]],  # w x y z
        "cube_vel": [float(x) for x in data.qvel[dof : dof + 3]],  # m/s
        "cube_contacts": _contacts(model, data),  # contact counts: fixed jaw/gripper, moving jaw, other robot parts
        "goal": [float(x) for x in data.mocap_pos[0]],  # m, goal-zone centre on the table
    }


def apply(model: mujoco.MjModel, data: mujoco.MjData, action: np.ndarray) -> None:
    lo, hi = joint_ranges(model)
    data.ctrl[:6] = to_radians(np.clip(action, NORM_LO, NORM_HI), lo, hi)


def goal_distance(sample: Sample) -> float:
    return float(np.hypot(*(np.subtract(sample.obs["cube"][:2], sample.obs["goal"][:2]))))


def is_grasped(sample: Sample) -> bool:
    c = sample.obs["cube_contacts"]
    return c[0] > 0 and c[1] > 0


def is_placed(sample: Sample) -> bool:
    o = sample.obs
    return (
        goal_distance(sample) < GOAL_TOL
        and abs(o["cube"][2] - CUBE_HALF) < REST_Z_TOL
        and float(np.linalg.norm(o["cube_vel"])) < SPEED_TOL
        and sum(o["cube_contacts"]) == 0
    )


def check(history: list[Sample]) -> Verdict:
    last = history[-1]
    # a lift only counts while grasped and while carried outside the goal zone (so drag-then-pop at the goal fails)
    lifted = any(s.obs["cube"][2] > LIFT_Z and is_grasped(s) and goal_distance(s) >= GOAL_TOL for s in history)
    metrics = {
        "final_goal_distance": goal_distance(last),
        "min_goal_distance": min(goal_distance(s) for s in history),
        "max_cube_height": max(s.obs["cube"][2] for s in history),
        "lifted": float(lifted),
        "grasped": float(any(is_grasped(s) for s in history)),
        "released": float(not any(last.obs["cube_contacts"])),
    }
    streak_start = None
    for sample in reversed(history):
        if not is_placed(sample):
            break
        streak_start = sample.t
    if lifted and streak_start is not None and last.t - streak_start >= HOLD_TIME - 1e-9:
        metrics["time_to_success"] = last.t
        return Verdict("passed", None, f"cube placed in the goal zone and released from t={streak_start:.2f} s", metrics)
    if last.t >= TIME_LIMIT - 1e-9:
        if streak_start is not None and not lifted and last.t - streak_start >= HOLD_TIME - 1e-9:
            reason, msg = "not_lifted", "cube ended in the goal zone but was never lifted (pushing does not count)"
        elif any(last.obs["cube_contacts"]):
            reason, msg = "not_released", "cube still in contact with the robot at the end (not released)"
        else:
            reason = "timeout"
            msg = (f"cube ended {metrics['final_goal_distance']:.3f} m from the goal centre "
                   f"(needs < {GOAL_TOL} m, resting, released, for {HOLD_TIME} s)")
        return Verdict("failed", reason, msg, metrics)
    return Verdict("running", None, "", metrics)


TASK = TaskSpec(
    name="so101_pick_place",
    difficulty="hard",
    goal="Pick up a cube with an SO-101 arm's gripper and place it in a goal zone, then release it (LeRobot joint interface).",
    xml_path=HERE / "scene.xml",
    readme_path=HERE / "README.md",
    reference_path=HERE / "reference_controller.py",
    control_hz=50,
    time_limit=TIME_LIMIT,
    action_dim=6,
    action_range=(-100.0, 100.0),
    reset=reset,
    observe=observe,
    apply=apply,
    check=check,
    version=3,  # bump whenever check/reset/scene changes; v3: held-out seeds are domain-randomized (randomize.toml)
    shared_dirs=(HERE.parent / "so101_reach",),
)
