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
OBJECTS = ("cube", "drawer", "cabinet")
CUBE_HALF = 0.0125
DRAWER_Z = 0.0165  # centre of a cube lying flat on the floor of the drawer (12.5 mm on the table)
DRAWER_Z_TOL = 0.0025
DRAWER_XY = 0.02  # cube centre to drawer centre along each side; the walls stop a flat cube at 1.95 cm along, 1.85 cm across
FLAT_MIN = 0.98  # cosine between vertical and the nearest face direction of the cube (about 11 deg)
CLOSED_TOL = 0.004  # m
SPEED_TOL = 0.02  # m/s, cube and drawer
LIFT_Z = 0.045  # cube centre: its bottom is then above the walls of the drawer
CARRY_SEP = 0.06  # m: a lift only counts while horizontally this far from the centre of the drawer
OPEN_ENOUGH = 0.055  # m, only for partial credit
HOLD_TIME = 0.5
TIME_LIMIT = 30.0
GRIPPER_BODIES = ("gripper", "moving_jaw_so101_v1")
APPROACH_TOL = 0.03
SHOULDER_X = 0.0388


def reset(model: mujoco.MjModel, data: mujoco.MjData, rng: np.random.Generator) -> None:
    lo, hi = joint_ranges(model)
    # Cabinet to one side, cube to the other. The drawer opens towards the shoulder axis, up to 0.3 rad off.
    side = 1.0 if rng.random() < 0.5 else -1.0
    cabinet_angle, cube_angle = side * rng.uniform(0.25, 0.5), -side * rng.uniform(0.35, 0.75)
    start = (lo + hi) / 2 + rng.uniform(-0.05, 0.05, 6) * (hi - lo)
    start[5] = lo[5] + 0.5 * (hi[5] - lo[5])
    mujoco.mj_resetData(model, data)
    data.qpos[:6] = start
    data.ctrl[:6] = start
    r, yaw = rng.uniform(0.255, 0.275), cabinet_angle + np.pi + rng.uniform(-0.3, 0.3)
    data.mocap_pos[0] = [SHOULDER_X + r * np.cos(cabinet_angle), r * np.sin(cabinet_angle), 0.0]
    data.mocap_quat[0] = [np.cos(yaw / 2), 0.0, 0.0, np.sin(yaw / 2)]
    r, yaw = rng.uniform(0.17, 0.22), rng.uniform(-np.pi / 4, np.pi / 4)
    adr = model.joint("cube_free").qposadr[0]
    data.qpos[adr : adr + 7] = [SHOULDER_X + r * np.cos(cube_angle), r * np.sin(cube_angle), CUBE_HALF, np.cos(yaw / 2), 0.0, 0.0, np.sin(yaw / 2)]


def _contacts(model: mujoco.MjModel, data: mujoco.MjData) -> dict[str, list[float]]:
    """For cube, drawer and cabinet: contact points with [gripper body, moving jaw, any other robot part]."""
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
    cube, drawer = model.joint("cube_free"), model.joint("drawer")
    adr, dof = cube.qposadr[0], cube.dofadr[0]
    obs: Observation = {
        "q": [float(x) for x in q_norm],
        "q_rad": [float(x) for x in q_rad],
        "qd": [float(x) for x in data.qvel[:6]],
        "state": {f"{n}.pos": float(v) for n, v in zip(JOINTS, q_norm)},
        "ee": [float(x) for x in data.site("gripperframe").xpos],
        "cube": [float(x) for x in data.qpos[adr : adr + 3]],
        "cube_quat": [float(x) for x in data.qpos[adr + 3 : adr + 7]],
        "cube_vel": [float(x) for x in data.qvel[dof : dof + 3]],
        "cabinet": [float(x) for x in data.mocap_pos[0]],
        "cabinet_quat": [float(x) for x in data.mocap_quat[0]],
        "drawer_open": float(data.qpos[drawer.qposadr[0]]),
        "drawer_vel": float(data.qvel[drawer.dofadr[0]]),
        "handle": [float(x) for x in data.site("handle").xpos],
    }
    return {**obs, **_contacts(model, data)}


def apply(model: mujoco.MjModel, data: mujoco.MjData, action: np.ndarray) -> None:
    lo, hi = joint_ranges(model)
    data.ctrl[:6] = to_radians(np.clip(action, NORM_LO, NORM_HI), lo, hi)


def cube_in_drawer_frame(sample: Sample) -> tuple[float, float, float]:
    """Cube centre from the centre of the drawer: along the way it opens, across it, and height above the table."""
    w, _, _, z = sample.obs["cabinet_quat"]
    c, s = w * w - z * z, 2.0 * w * z
    dx, dy = np.subtract(sample.obs["cube"][:2], sample.obs["cabinet"][:2])
    return float(c * dx + s * dy - sample.obs["drawer_open"]), float(-s * dx + c * dy), float(sample.obs["cube"][2])


def drawer_distance(sample: Sample) -> float:
    return float(np.hypot(*cube_in_drawer_frame(sample)[:2]))


def is_flat(sample: Sample) -> bool:
    """One of the six faces is up: any of them, turned any way."""
    w, x, y, z = sample.obs["cube_quat"]
    return max(abs(2 * (x * z - w * y)), abs(2 * (y * z + w * x)), abs(1 - 2 * (x * x + y * y))) > FLAT_MIN


def in_drawer(sample: Sample) -> bool:
    """The cube lies flat on the floor of the drawer, between its walls."""
    x, y, z = cube_in_drawer_frame(sample)
    return is_flat(sample) and abs(x) < DRAWER_XY and abs(y) < DRAWER_XY and abs(z - DRAWER_Z) < DRAWER_Z_TOL


def is_closed(sample: Sample) -> bool:
    return abs(sample.obs["drawer_open"]) < CLOSED_TOL


def is_grasped(sample: Sample) -> bool:
    c = sample.obs["cube_contacts"]
    return c[0] > 0.0 and c[1] > 0.0


def is_released(sample: Sample) -> bool:
    return all(sum(sample.obs[f"{b}_contacts"]) == 0.0 for b in OBJECTS)


def _speed(sample: Sample) -> float:
    return max(float(np.linalg.norm(sample.obs["cube_vel"])), abs(sample.obs["drawer_vel"]))


def is_stored(sample: Sample) -> bool:
    return in_drawer(sample) and is_closed(sample) and _speed(sample) < SPEED_TOL and is_released(sample)


def _held_for(history: Sequence[Sample]) -> float | None:
    """Seconds the cube has been shut in the drawer, released, up to the last sample; None if it is not now."""
    start = None
    for sample in reversed(history):
        if not is_stored(sample):
            break
        start = sample.t
    return None if start is None else history[-1].t - start


def _is_lift(sample: Sample) -> bool:
    return sample.obs["cube"][2] > LIFT_Z and is_grasped(sample) and drawer_distance(sample) >= CARRY_SEP


def _was_lifted(history: Sequence[Sample]) -> bool:
    return any(_is_lift(s) for s in reversed(history))


def check(history: Sequence[Sample]) -> Verdict:
    last = history[-1]
    lifted = _was_lifted(history)
    metrics = {
        "drawer_open": float(last.obs["drawer_open"]),
        "in_drawer": float(in_drawer(last)),
        "lifted": float(lifted),
        "released": float(is_released(last)),
    }
    held = _held_for(history)
    stored = held is not None and held >= HOLD_TIME - 1e-9
    if stored and lifted:
        metrics["time_to_success"] = last.t
        return Verdict("passed", None, f"cube shut in the drawer and released for {held:.2f} s", metrics)
    if last.t < TIME_LIMIT - 1e-9:
        return Verdict("running", None, "", metrics)
    if stored:
        return Verdict("failed", "not_lifted", "the cube is shut in the drawer but was never lifted in a two-jaw grasp", metrics)
    if in_drawer(last) and not is_closed(last):
        return Verdict("failed", "not_closed", f"the cube is in the drawer, but the drawer is {metrics['drawer_open']:.3f} m open (needs < {CLOSED_TOL})", metrics)
    if not is_released(last):
        return Verdict("failed", "not_released", "robot still in contact with the cube, the drawer or the cabinet at the end (not released)", metrics)
    x, y, z = cube_in_drawer_frame(last)
    return Verdict(
        "failed",
        "timeout",
        f"cube not at rest in the shut drawer at the end: {x:.3f} m along and {y:.3f} m across from the drawer's centre (needs < {DRAWER_XY}), "
        f"z={z:.4f} m (needs {DRAWER_Z}), {'flat' if is_flat(last) else 'tilted'}, drawer {metrics['drawer_open']:.3f} m open, {HOLD_TIME} s hold",
        metrics,
    )


def progress(history: Sequence[Sample]) -> float:
    """Partial credit in [0, 0.99] from the final state, in seven equal stages: open, approach, grasp, lift, carry, close, release and hold."""
    if not history:
        return 0.0
    keys = ("ee", "cube", "cube_quat", "cube_vel", "cabinet", "cabinet_quat", "drawer_open", "drawer_vel")
    if not all(np.all(np.isfinite(s.obs[k])) for s in (history[0], history[-1]) for k in keys):
        return 0.0
    value = _stages(history) / 7.0
    return float(np.clip(value, 0.0, 0.99)) if np.isfinite(value) else 0.0


def _stages(history: Sequence[Sample]) -> float:
    last = history[-1]
    opened = float(np.clip(last.obs["drawer_open"] / OPEN_ENOUGH, 0.0, 1.0))
    if not in_drawer(last):
        return opened + _cube_stages(history)
    if not _was_lifted(history):
        return 2.0  # in the drawer without a valid lift: cannot pass like this
    if not is_closed(last):
        return 5.0 + 0.9 * (1.0 - opened)
    held = _held_for(history)
    if held is not None:
        return 6.3 + 0.7 * min(held / HOLD_TIME, 1.0)
    still = float(np.clip(1.0 - (_speed(last) - SPEED_TOL) / 0.2, 0.0, 1.0))
    return 6.0 + 0.3 * (0.6 * is_released(last) + 0.4 * still)


def _cube_stages(history: Sequence[Sample]) -> float:
    """0..4 for a cube outside the drawer: approach, grasp, lift, carry."""
    first, last = history[0], history[-1]
    if is_grasped(last):
        z, d = last.obs["cube"][2], drawer_distance(last)
        if not _was_lifted(history) or not (z > LIFT_Z or d < CARRY_SEP):
            return 2.0 + (float(np.clip((z - CUBE_HALF) / (LIFT_Z - CUBE_HALF), 0.0, 1.0)) if d >= CARRY_SEP else 0.0)
        d0 = drawer_distance(first)
        return 3.0 + 0.9 * float(np.clip((d0 - d) / max(d0 - DRAWER_XY, 0.05), 0.0, 1.0))
    ee_d = float(np.linalg.norm(np.subtract(last.obs["ee"], last.obs["cube"])))
    if ee_d <= APPROACH_TOL:
        touching = 0.5 if sum(last.obs["cube_contacts"][:2]) > 0.0 else 0.0
        return 1.0 + touching + 0.4 * (1.0 - ee_d / APPROACH_TOL)
    ee_d0 = float(np.linalg.norm(np.subtract(first.obs["ee"], first.obs["cube"])))
    return float(np.clip((ee_d0 - ee_d) / max(ee_d0 - APPROACH_TOL, 0.05), 0.0, 1.0))


TASK = TaskSpec(
    name="so101_drawer",
    difficulty="expert",
    goal="Pull a drawer open by its handle with an SO-101 arm, pick up a cube, put it in the drawer, push the drawer shut and let go (LeRobot joint interface).",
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
