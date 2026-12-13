from collections.abc import Sequence
from pathlib import Path

import mujoco
import numpy as np

from robocoder.types import Observation, Sample, TaskSpec, Verdict

HERE = Path(__file__).parent
DISTANCE_TOL = 0.02
SPEED_TOL = 0.05
HOLD_TIME = 0.5
TIME_LIMIT = 6.0

# LeRobot SO-101 follower joint order. Action/obs vectors use exactly this order; LeRobot keys are f"{name}.pos".
JOINTS = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
N_ARM = 5  # the first five are RANGE_M100_100 (centered); the gripper is RANGE_0_100
EE_SITE = "gripperframe"
NORM_LO = np.array([-100.0] * N_ARM + [0.0])
NORM_HI = np.full(6, 100.0)


def joint_ranges(model: mujoco.MjModel) -> tuple[np.ndarray, np.ndarray]:
    """MJCF joint ranges (rad) in LeRobot order. Assumed to equal LeRobot's calibrated min/max."""
    ids = [model.joint(n).id for n in JOINTS]
    return model.jnt_range[ids, 0].copy(), model.jnt_range[ids, 1].copy()


def to_normalized(rad: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    frac = (np.asarray(rad, dtype=float) - lo) / (hi - lo)
    return np.where(np.arange(6) < N_ARM, frac * 200.0 - 100.0, frac * 100.0)


def to_radians(norm: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    norm = np.asarray(norm, dtype=float)
    frac = np.where(np.arange(6) < N_ARM, (norm + 100.0) / 200.0, norm / 100.0)
    return lo + frac * (hi - lo)


MIN_START_DISTANCE = 0.08  # m: a do-nothing controller must never start inside the success radius


def sample_goal(model: mujoco.MjModel, data: mujoco.MjData, rng: np.random.Generator) -> np.ndarray:
    """Target = forward kinematics of a random pose inside the middle 50% of the arm joints' ranges (reachable with
    margin), at least 6 cm above the floor and with the arm itself not in contact (so the pose is physically valid).
    Leaves `data` in that pose."""
    lo, hi = joint_ranges(model)
    mid = (lo + hi) / 2
    while True:
        q = mid + rng.uniform(-0.5, 0.5, 6) * (hi - lo) / 2
        q[0] = mid[0] + rng.uniform(-0.45, 0.45) * (hi[0] - lo[0])
        data.qpos[:] = q
        mujoco.mj_forward(model, data)
        goal = data.site(EE_SITE).xpos.copy()
        if goal[2] > 0.06 and data.ncon == 0:
            return goal


def reset(model: mujoco.MjModel, data: mujoco.MjData, rng: np.random.Generator) -> None:
    mujoco.mj_resetData(model, data)
    lo, hi = joint_ranges(model)
    mid = (lo + hi) / 2
    goal = sample_goal(model, data, rng)
    # Start: near the range centre, at rest, with the actuators already commanding the start pose (no sag at t=0).
    # Resampled until the gripper starts at least MIN_START_DISTANCE from the target.
    while True:
        start = mid + rng.uniform(-0.1, 0.1, 6) * (hi - lo)
        start[5] = lo[5] + 0.3 * (hi[5] - lo[5])
        data.qpos[:] = start
        mujoco.mj_forward(model, data)
        if np.linalg.norm(data.site(EE_SITE).xpos - goal) >= MIN_START_DISTANCE:
            break
    mujoco.mj_resetData(model, data)
    data.qpos[:] = start
    data.ctrl[:] = start
    data.mocap_pos[0] = goal


def observe(model: mujoco.MjModel, data: mujoco.MjData) -> Observation:
    mujoco.mj_kinematics(model, data)  # site pose / Jacobian must match the current qpos (mj_step leaves them one substep stale)
    mujoco.mj_comPos(model, data)
    lo, hi = joint_ranges(model)
    q_rad = data.qpos[:6].copy()
    q_norm = to_normalized(q_rad, lo, hi)
    site = model.site(EE_SITE).id
    jacp = np.zeros((3, model.nv))
    mujoco.mj_jacSite(model, data, jacp, None, site)
    ee = data.site(EE_SITE).xpos
    return {
        "q": [float(x) for x in q_norm],  # normalized, same space and order as the action
        "q_rad": q_rad.tolist(),
        "qd": data.qvel[:6].tolist(),  # rad/s
        "state": {f"{n}.pos": float(v) for n, v in zip(JOINTS, q_norm)},  # LeRobot-style keys
        "ee": [float(x) for x in ee],  # m, gripper frame in the robot base frame (x forward, z up)
        "ee_vel": (jacp @ data.qvel).tolist(),
        "ee_jac": jacp[:, :N_ARM].ravel().tolist(),  # 3x5 d ee / d q_rad (arm joints), row-major: x row, y row, z row
        "target": [float(x) for x in data.mocap_pos[0]],
    }


def apply(model: mujoco.MjModel, data: mujoco.MjData, action: np.ndarray) -> None:
    lo, hi = joint_ranges(model)
    data.ctrl[:6] = to_radians(np.clip(action, NORM_LO, NORM_HI), lo, hi)


def distance(sample: Sample) -> float:
    return float(np.linalg.norm(np.subtract(sample.obs["ee"], sample.obs["target"])))


def speed(sample: Sample) -> float:
    return float(np.linalg.norm(sample.obs["ee_vel"]))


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
        return Verdict("passed", None, f"gripper held on target from t={streak_start:.2f} s to t={last.t:.2f} s", metrics)
    if last.t >= TIME_LIMIT - 1e-9:
        message = (
            f"gripper was {metrics['final_distance']:.3f} m from the target at t={last.t:.2f} s moving at "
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
    name="so101_reach",
    difficulty="medium",
    goal="Move an SO-101 arm's gripper tip onto a 3-D target point and hold it still (LeRobot joint interface).",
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
    progress=progress,
    version=4,  # bump whenever check/reset/scene changes; v3: held-out seeds domain-randomized (randomize.toml); v4: partial credit progress()
)
