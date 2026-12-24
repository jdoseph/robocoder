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
CUBES = ("cube_a", "cube_b", "cube_c")  # top, middle, base
CUBE_HALF = 0.0125  # all cubes are 2.5 cm
STACK_XY_TOL = 0.012  # each cube centre within 1.2 cm (xy) of the cube below it
REST_Z_TOL = 0.004  # z within 4 mm of resting on the table / on the cube below
SPEED_TOL = 0.02  # m/s for every cube
LIFT_Z = 0.045  # a cube centre must exceed 4.5 cm (above second-level height 3.75 cm) while grasped
CARRY_SEP = 0.03  # m: a lift only counts while horizontally this far from the cube it goes on
HOLD_TIME = 0.5
TIME_LIMIT = 30.0
GRIPPER_BODIES = ("gripper", "moving_jaw_so101_v1")
APPROACH_TOL = 0.03
SHOULDER_X = 0.0388


def reset(model: mujoco.MjModel, data: mujoco.MjData, rng: np.random.Generator) -> None:
    lo, hi = joint_ranges(model)
    # Base cube roughly straight ahead, the other two on opposite sides of it (always more than 7 cm apart).
    side = 1.0 if rng.random() < 0.5 else -1.0
    angles = (side * rng.uniform(0.55, 0.85), -side * rng.uniform(0.55, 0.85), rng.uniform(-0.1, 0.1))
    start = (lo + hi) / 2 + rng.uniform(-0.05, 0.05, 6) * (hi - lo)
    start[5] = lo[5] + 0.5 * (hi[5] - lo[5])
    mujoco.mj_resetData(model, data)
    data.qpos[:6] = start
    data.ctrl[:6] = start
    for cube, angle in zip(CUBES, angles):
        r, yaw = rng.uniform(0.17, 0.22), rng.uniform(-0.3, 0.3)
        adr = model.joint(f"{cube}_free").qposadr[0]
        data.qpos[adr : adr + 7] = [SHOULDER_X + r * np.cos(angle), r * np.sin(angle), CUBE_HALF,
                                    np.cos(yaw / 2), 0.0, 0.0, np.sin(yaw / 2)]


def _contacts(model: mujoco.MjModel, data: mujoco.MjData) -> dict[str, float | list[float]]:
    """Per cube: contact points with [gripper body, moving jaw, any other robot part]; plus the two cube-cube counts."""
    robot = {c: [0.0, 0.0, 0.0] for c in CUBES}
    between = {frozenset(CUBES[:2]): 0.0, frozenset(CUBES[1:]): 0.0}
    for c in data.contact[: data.ncon]:
        bodies = [model.body(model.geom_bodyid[g]).name for g in (c.geom1, c.geom2)]
        if frozenset(bodies) in between:
            between[frozenset(bodies)] += 1.0
        for cube, other in (bodies, bodies[::-1]):
            if cube in robot and other not in ("world", *CUBES):
                robot[cube][GRIPPER_BODIES.index(other) if other in GRIPPER_BODIES else 2] += 1.0
    return {**{f"{c}_contacts": v for c, v in robot.items()},
            "cube_ab_contact": between[frozenset(CUBES[:2])], "cube_bc_contact": between[frozenset(CUBES[1:])]}


def observe(model: mujoco.MjModel, data: mujoco.MjData) -> Observation:
    mujoco.mj_kinematics(model, data)  # mj_step leaves site poses / contacts one substep stale vs qpos
    mujoco.mj_comPos(model, data)
    mujoco.mj_collision(model, data)
    lo, hi = joint_ranges(model)
    q_rad = data.qpos[:6].copy()
    q_norm = to_normalized(q_rad, lo, hi)
    obs: Observation = {
        "q": [float(x) for x in q_norm],
        "q_rad": [float(x) for x in q_rad],
        "qd": [float(x) for x in data.qvel[:6]],
        "state": {f"{n}.pos": float(v) for n, v in zip(JOINTS, q_norm)},
        "ee": [float(x) for x in data.site("gripperframe").xpos],
    }
    for cube in CUBES:
        joint = model.joint(f"{cube}_free")
        adr, dof = joint.qposadr[0], joint.dofadr[0]
        obs[cube] = [float(x) for x in data.qpos[adr : adr + 3]]
        obs[f"{cube}_quat"] = [float(x) for x in data.qpos[adr + 3 : adr + 7]]
        obs[f"{cube}_vel"] = [float(x) for x in data.qvel[dof : dof + 3]]
    return {**obs, **_contacts(model, data)}


def apply(model: mujoco.MjModel, data: mujoco.MjData, action: np.ndarray) -> None:
    lo, hi = joint_ranges(model)
    data.ctrl[:6] = to_radians(np.clip(action, NORM_LO, NORM_HI), lo, hi)


def xy_distance(sample: Sample, top: str, base: str) -> float:
    return float(np.hypot(*np.subtract(sample.obs[top][:2], sample.obs[base][:2])))


def is_grasped(sample: Sample, cube: str) -> bool:
    c = sample.obs[f"{cube}_contacts"]
    return c[0] > 0.0 and c[1] > 0.0


def is_released(sample: Sample) -> bool:
    return all(sum(sample.obs[f"{c}_contacts"]) == 0.0 for c in CUBES)


def _base_flat(sample: Sample) -> bool:
    return abs(sample.obs["cube_c"][2] - CUBE_HALF) < REST_Z_TOL


def _rests_on(sample: Sample, top: str, base: str) -> bool:
    o = sample.obs
    return (
        xy_distance(sample, top, base) < STACK_XY_TOL
        and abs(o[top][2] - (o[base][2] + 2.0 * CUBE_HALF)) < REST_Z_TOL
        and o["cube_ab_contact" if top == "cube_a" else "cube_bc_contact"] > 0.0
    )


def _is_tower(sample: Sample) -> bool:
    return _base_flat(sample) and _rests_on(sample, "cube_b", "cube_c") and _rests_on(sample, "cube_a", "cube_b")


def _max_speed(sample: Sample) -> float:
    return max(float(np.linalg.norm(sample.obs[f"{c}_vel"])) for c in CUBES)


def is_stacked(sample: Sample) -> bool:
    return _is_tower(sample) and _max_speed(sample) < SPEED_TOL and is_released(sample)


def _held_for(history: Sequence[Sample]) -> float | None:
    """Seconds the released, settled tower has stood up to the last sample; None if it does not stand now."""
    start = None
    for sample in reversed(history):
        if not is_stacked(sample):
            break
        start = sample.t
    return None if start is None else history[-1].t - start


def _is_lift(sample: Sample, cube: str, base: str) -> bool:
    return sample.obs[cube][2] > LIFT_Z and is_grasped(sample, cube) and xy_distance(sample, cube, base) >= CARRY_SEP


def _last_lift(history: Sequence[Sample], cube: str, base: str) -> int | None:
    return next((i for i in range(len(history) - 1, -1, -1) if _is_lift(history[i], cube, base)), None)


def check(history: Sequence[Sample]) -> Verdict:
    last = history[-1]
    lifted_a = _last_lift(history, "cube_a", "cube_b") is not None
    lifted_b = _last_lift(history, "cube_b", "cube_c") is not None
    metrics = {
        "final_xy_ab": xy_distance(last, "cube_a", "cube_b"),
        "final_xy_bc": xy_distance(last, "cube_b", "cube_c"),
        **{f"final_{c}_z": float(last.obs[c][2]) for c in CUBES},
        "lifted_a": float(lifted_a),
        "lifted_b": float(lifted_b),
        "released": float(is_released(last)),
    }
    held = _held_for(history)
    stood = held is not None and held >= HOLD_TIME - 1e-9
    if stood and lifted_a and lifted_b:
        metrics["time_to_success"] = last.t
        return Verdict("passed", None, f"three-cube tower released and standing for {held:.2f} s", metrics)
    if last.t < TIME_LIMIT - 1e-9:
        return Verdict("running", None, "", metrics)
    if stood:
        missing = " and ".join(c for c, ok in (("cube_a", lifted_a), ("cube_b", lifted_b)) if not ok)
        return Verdict("failed", "not_lifted", f"the tower stands but {missing} was never lifted in a two-jaw grasp", metrics)
    if not is_released(last):
        return Verdict("failed", "not_released", "robot still in contact with a cube at the end (not released)", metrics)
    heights = ", ".join(f"{c} z={last.obs[c][2]:.3f}" for c in CUBES)
    return Verdict(
        "failed",
        "timeout",
        f"no settled tower at the end: {heights} m, xy offsets a-b {metrics['final_xy_ab']:.3f} m, b-c "
        f"{metrics['final_xy_bc']:.3f} m (needs z~0.0625/0.0375/0.0125 m, offsets < {STACK_XY_TOL} m, {HOLD_TIME} s hold)",
        metrics,
    )


def progress(history: Sequence[Sample]) -> float:
    """Partial credit in [0, 0.99]: half for cube_b placed on cube_c, half for cube_a placed on cube_b.

    Each half has six equal stages: approach, grasp, lift, carry, place, release (and, for cube_a, the hold). Credit follows the
    final state, so a tower that falls over loses it; the cube_a half only counts while cube_b stands on cube_c."""
    if not history:
        return 0.0
    keys = ("ee", *CUBES, *(f"{c}_vel" for c in CUBES))
    if not all(np.all(np.isfinite(s.obs[k])) for s in (history[0], history[-1]) for k in keys):
        return 0.0
    last = history[-1]
    b_placed = (
        _base_flat(last)
        and _rests_on(last, "cube_b", "cube_c")
        and not is_grasped(last, "cube_b")
        and _last_lift(history, "cube_b", "cube_c") is not None
    )
    if not b_placed:
        value = 0.5 * _place_progress(history, "cube_b", "cube_c")
    elif _is_tower(last) and _last_lift(history, "cube_a", "cube_b") is not None:
        held = _held_for(history)
        if held is not None:
            final = 0.3 + 0.7 * min(held / HOLD_TIME, 1.0)
        else:
            still = float(np.clip(1.0 - (_max_speed(last) - SPEED_TOL) / 0.2, 0.0, 1.0))
            final = 0.3 * (0.6 * is_released(last) + 0.4 * still)
        value = 0.5 + 0.5 * (5.0 + final) / 6.0
    else:
        value = 0.5 + 0.5 * _place_progress(history, "cube_a", "cube_b")
    return float(np.clip(value, 0.0, 0.99)) if np.isfinite(value) else 0.0


def _place_progress(history: Sequence[Sample], cube: str, base: str) -> float:
    """0..5/6 for bringing `cube` onto `base`: approach, grasp, lift, carry, place."""
    first, last = history[0], history[-1]
    z, base_z = last.obs[cube][2], last.obs[base][2]
    if is_grasped(last, cube):
        d = xy_distance(last, cube, base)
        lift_i = _last_lift(history, cube, base)
        if lift_i is None or not (z > LIFT_Z or d < CARRY_SEP):
            lift = np.clip((z - CUBE_HALF) / (LIFT_Z - CUBE_HALF), 0.0, 1.0) if d >= CARRY_SEP else 0.0
            return float(2.0 + lift) / 6.0
        if d >= STACK_XY_TOL:
            d0 = xy_distance(first, cube, base)
            return float(3.0 + np.clip((d0 - d) / max(d0 - STACK_XY_TOL, 0.05), 0.0, 1.0)) / 6.0
        rest_z = base_z + 2.0 * CUBE_HALF
        if not _base_flat(last) or z < rest_z - REST_Z_TOL:  # base knocked over, or the cube is under or beside it
            return 3.0 / 6.0
        peak = max(s.obs[cube][2] for s in history[lift_i:])
        above = (z - rest_z - REST_Z_TOL) / max(peak - rest_z - REST_Z_TOL, 0.015)
        return float(4.0 + np.clip(1.0 - above, 0.0, 1.0)) / 6.0
    if _rests_on(last, cube, base):  # placed without a valid lift: letting go keeps the grasp credit
        return 2.0 / 6.0
    ee_d = float(np.linalg.norm(np.subtract(last.obs["ee"], last.obs[cube])))
    if ee_d <= APPROACH_TOL:
        touching = 0.5 if sum(last.obs[f"{cube}_contacts"][:2]) > 0.0 else 0.0
        return (1.0 + touching + 0.4 * (1.0 - ee_d / APPROACH_TOL)) / 6.0
    ee_d0 = float(np.linalg.norm(np.subtract(first.obs["ee"], first.obs[cube])))
    return float(np.clip((ee_d0 - ee_d) / max(ee_d0 - APPROACH_TOL, 0.05), 0.0, 1.0)) / 6.0


TASK = TaskSpec(
    name="so101_stack_three",
    difficulty="expert",
    goal="Build a three-cube tower with an SO-101 arm's gripper: the green cube on the free blue cube, then the red cube on the green one, and release it (LeRobot joint interface).",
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
