from collections.abc import Sequence
from pathlib import Path

import mujoco
import numpy as np

from robocoder.tasks.so101_reach.task import (  # shared LeRobot-compatible joint interface
    JOINTS,
    NORM_HI,
    NORM_LO,
    joint_ranges,
    to_normalized,
    to_radians,
)
from robocoder.types import Observation, Sample, TaskSpec, Verdict

HERE = Path(__file__).parent
OBJECTS = ("peg", "socket")
PEG_HALF_H = 0.025  # the peg is 2 x 2 x 5 cm
SOCKET_HALF_H = 0.01  # the socket is fixed to the table and 2 cm high; its 2.2 cm square hole goes through to the table
SEAT_XY_TOL = 0.003  # peg centre to socket centre; the hole allows 1 mm in each direction, a little more if turned
REST_Z_TOL = 0.003  # z within 3 mm of standing on the table
UPRIGHT_MIN = 0.98  # cosine of the tilt from vertical (about 11 deg)
SPEED_TOL = 0.02  # m/s
LIFT_Z = 0.047  # peg centre: its bottom is then 2 mm above the top of the socket
CARRY_SEP = 0.04  # m: a lift only counts while horizontally this far from the socket
HOLD_TIME = 0.5
TIME_LIMIT = 20.0
GRIPPER_BODIES = ("gripper", "moving_jaw_so101_v1")
APPROACH_TOL = 0.03
SHOULDER_X = 0.0388


def reset(model: mujoco.MjModel, data: mujoco.MjData, rng: np.random.Generator) -> None:
    lo, hi = joint_ranges(model)
    # Peg to one side, socket to the other (more than 8 cm apart). Yaws in +-45 deg cover every orientation of a square.
    side = 1.0 if rng.random() < 0.5 else -1.0
    angles = (side * rng.uniform(0.4, 0.8), -side * rng.uniform(0.1, 0.4))
    start = (lo + hi) / 2 + rng.uniform(-0.05, 0.05, 6) * (hi - lo)
    start[5] = lo[5] + 0.5 * (hi[5] - lo[5])
    mujoco.mj_resetData(model, data)
    data.qpos[:6] = start
    data.ctrl[:6] = start
    poses = []
    for angle, z in zip(angles, (PEG_HALF_H, SOCKET_HALF_H)):
        r, yaw = rng.uniform(0.17, 0.22), rng.uniform(-np.pi / 4, np.pi / 4)
        poses.append([SHOULDER_X + r * np.cos(angle), r * np.sin(angle), z, np.cos(yaw / 2), 0.0, 0.0, np.sin(yaw / 2)])
    adr = model.joint("peg_free").qposadr[0]
    data.qpos[adr : adr + 7] = poses[0]
    data.mocap_pos[0], data.mocap_quat[0] = poses[1][:3], poses[1][3:]


def _contacts(model: mujoco.MjModel, data: mujoco.MjData) -> dict[str, list[float]]:
    """For peg and socket: contact points with [gripper body, moving jaw, any other robot part]."""
    robot = {b: [0.0, 0.0, 0.0] for b in OBJECTS}
    for c in data.contact[: data.ncon]:
        pair = [model.body(model.geom_bodyid[g]).name for g in (c.geom1, c.geom2)]
        for body, other in (pair, pair[::-1]):
            if body in robot and other not in ("world", *OBJECTS):
                robot[body][GRIPPER_BODIES.index(other) if other in GRIPPER_BODIES else 2] += 1.0
    return {f"{b}_contacts": v for b, v in robot.items()}


def observe(model: mujoco.MjModel, data: mujoco.MjData) -> Observation:
    mujoco.mj_kinematics(model, data)  # mj_step leaves site poses / contacts one substep stale vs qpos
    mujoco.mj_comPos(model, data)
    mujoco.mj_collision(model, data)
    lo, hi = joint_ranges(model)
    q_rad = data.qpos[:6].copy()
    q_norm = to_normalized(q_rad, lo, hi)
    joint = model.joint("peg_free")
    adr, dof = joint.qposadr[0], joint.dofadr[0]
    obs: Observation = {
        "q": [float(x) for x in q_norm],
        "q_rad": [float(x) for x in q_rad],
        "qd": [float(x) for x in data.qvel[:6]],
        "state": {f"{n}.pos": float(v) for n, v in zip(JOINTS, q_norm)},
        "ee": [float(x) for x in data.site("gripperframe").xpos],
        "peg": [float(x) for x in data.qpos[adr : adr + 3]],
        "peg_quat": [float(x) for x in data.qpos[adr + 3 : adr + 7]],
        "peg_vel": [float(x) for x in data.qvel[dof : dof + 3]],
        "socket": [float(x) for x in data.mocap_pos[0]],
        "socket_quat": [float(x) for x in data.mocap_quat[0]],
    }
    return {**obs, **_contacts(model, data)}


def apply(model: mujoco.MjModel, data: mujoco.MjData, action: np.ndarray) -> None:
    lo, hi = joint_ranges(model)
    data.ctrl[:6] = to_radians(np.clip(action, NORM_LO, NORM_HI), lo, hi)


def peg_distance(sample: Sample) -> float:
    return float(np.hypot(*np.subtract(sample.obs["peg"][:2], sample.obs["socket"][:2])))


def is_grasped(sample: Sample) -> bool:
    c = sample.obs["peg_contacts"]
    return c[0] > 0.0 and c[1] > 0.0


def is_released(sample: Sample) -> bool:
    return all(sum(sample.obs[f"{b}_contacts"]) == 0.0 for b in OBJECTS)


def _upright(sample: Sample) -> bool:
    _, x, y, _ = sample.obs["peg_quat"]
    return 1.0 - 2.0 * (x * x + y * y) > UPRIGHT_MIN


def _in_hole(sample: Sample) -> bool:
    """The peg stands on the table inside the hole of the socket."""
    return _upright(sample) and peg_distance(sample) < SEAT_XY_TOL and abs(sample.obs["peg"][2] - PEG_HALF_H) < REST_Z_TOL


def _speed(sample: Sample) -> float:
    return float(np.linalg.norm(sample.obs["peg_vel"]))


def is_inserted(sample: Sample) -> bool:
    return _in_hole(sample) and _speed(sample) < SPEED_TOL and is_released(sample)


def _held_for(history: Sequence[Sample]) -> float | None:
    """Seconds the peg has stood released in the hole up to the last sample; None if it does not now."""
    start = None
    for sample in reversed(history):
        if not is_inserted(sample):
            break
        start = sample.t
    return None if start is None else history[-1].t - start


def _is_lift(sample: Sample) -> bool:
    return sample.obs["peg"][2] > LIFT_Z and is_grasped(sample) and peg_distance(sample) >= CARRY_SEP


def _was_lifted(history: Sequence[Sample]) -> bool:
    return any(_is_lift(s) for s in reversed(history))


def check(history: Sequence[Sample]) -> Verdict:
    last = history[-1]
    lifted = _was_lifted(history)
    metrics = {
        "final_xy": peg_distance(last),
        "final_peg_z": float(last.obs["peg"][2]),
        "lifted": float(lifted),
        "released": float(is_released(last)),
    }
    held = _held_for(history)
    stood = held is not None and held >= HOLD_TIME - 1e-9
    if stood and lifted:
        metrics["time_to_success"] = last.t
        return Verdict("passed", None, f"peg released and standing in the socket for {held:.2f} s", metrics)
    if last.t < TIME_LIMIT - 1e-9:
        return Verdict("running", None, "", metrics)
    if stood:
        return Verdict("failed", "not_lifted", "the peg is in the socket but was never lifted in a two-jaw grasp", metrics)
    if not is_released(last):
        return Verdict("failed", "not_released", "robot still in contact with the peg or the socket at the end (not released)", metrics)
    return Verdict(
        "failed",
        "timeout",
        f"peg not standing in the socket at the end: peg z={last.obs['peg'][2]:.3f} m (needs {PEG_HALF_H}), xy offset "
        f"{metrics['final_xy']:.3f} m (needs < {SEAT_XY_TOL}), {HOLD_TIME} s hold",
        metrics,
    )


def progress(history: Sequence[Sample]) -> float:
    """Partial credit in [0, 0.99] from the final state, in six equal stages: approach, grasp, lift, carry, insert, release and hold."""
    if not history:
        return 0.0
    keys = ("ee", "peg", "peg_quat", "peg_vel", "socket")
    if not all(np.all(np.isfinite(s.obs[k])) for s in (history[0], history[-1]) for k in keys):
        return 0.0
    value = _stages(history) / 6.0
    return float(np.clip(value, 0.0, 0.99)) if np.isfinite(value) else 0.0


def _stages(history: Sequence[Sample]) -> float:
    first, last = history[0], history[-1]
    lifted, z = _was_lifted(history), last.obs["peg"][2]
    if _in_hole(last):
        if not lifted:
            return 2.0  # in the hole without a valid lift: cannot pass like this, keeps the grasp credit
        held = _held_for(history)
        if held is not None:
            return 5.3 + 0.7 * min(held / HOLD_TIME, 1.0)
        still = float(np.clip(1.0 - (_speed(last) - SPEED_TOL) / 0.2, 0.0, 1.0))
        return 5.0 + 0.3 * (0.6 * is_released(last) + 0.4 * still)
    if is_grasped(last):
        d = peg_distance(last)
        if not lifted or not (z > LIFT_Z or d < CARRY_SEP):
            return 2.0 + (float(np.clip((z - PEG_HALF_H) / (LIFT_Z - PEG_HALF_H), 0.0, 1.0)) if d >= CARRY_SEP else 0.0)
        if d >= SEAT_XY_TOL:
            d0 = peg_distance(first)
            return 3.0 + float(np.clip((d0 - d) / max(d0 - SEAT_XY_TOL, 0.05), 0.0, 1.0))
        if not _upright(last):
            return 3.0
        return 4.0 + float(np.clip((LIFT_Z - z) / (LIFT_Z - PEG_HALF_H), 0.0, 1.0))
    ee_d = float(np.linalg.norm(np.subtract(last.obs["ee"], last.obs["peg"])))
    if ee_d <= APPROACH_TOL:
        touching = 0.5 if sum(last.obs["peg_contacts"][:2]) > 0.0 else 0.0
        return 1.0 + touching + 0.4 * (1.0 - ee_d / APPROACH_TOL)
    ee_d0 = float(np.linalg.norm(np.subtract(first.obs["ee"], first.obs["peg"])))
    return float(np.clip((ee_d0 - ee_d) / max(ee_d0 - APPROACH_TOL, 0.05), 0.0, 1.0))


TASK = TaskSpec(
    name="so101_insert",
    difficulty="expert",
    goal="Pick up a square peg with an SO-101 arm's gripper, turn it to match a square socket, put it in the hole and release it (LeRobot joint interface).",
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
    version=1,
    shared_dirs=(HERE.parent / "so101_reach",),
)
