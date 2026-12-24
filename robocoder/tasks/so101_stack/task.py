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
CUBE_HALF = 0.0125  # both cubes are 2.5 cm
STACK_XY_TOL = 0.015  # cube_a centre within 1.5 cm (xy) of cube_b centre
REST_Z_TOL = 0.004  # z within 4 mm of resting on table / resting on top of cube_b
SPEED_TOL = 0.02  # m/s for both cubes
LIFT_Z = 0.045  # cube_a centre must exceed 4.5 cm (above stacked height 3.75 cm) while grasped
CARRY_SEP = 0.03  # m: valid lift must occur while cube_a is horizontally separated from cube_b
HOLD_TIME = 0.5
TIME_LIMIT = 18.0
GRIPPER_BODIES = ("gripper", "moving_jaw_so101_v1")
APPROACH_TOL = 0.03


def reset(model: mujoco.MjModel, data: mujoco.MjData, rng: np.random.Generator) -> None:
    lo, hi = joint_ranges(model)
    # Two cubes on the table on opposite sides in front of the arm, at least 0.10 m apart.
    r_a, a_a = rng.uniform(0.17, 0.23), rng.uniform(-0.75, -0.3)
    r_b, a_b = rng.uniform(0.17, 0.23), rng.uniform(0.3, 0.75)
    if rng.random() < 0.5:
        a_a, a_b = -a_a, -a_b
    xy_a = r_a * np.array([np.cos(a_a), np.sin(a_a)]) + [0.0388, 0.0]
    xy_b = r_b * np.array([np.cos(a_b), np.sin(a_b)]) + [0.0388, 0.0]
    yaw_a = rng.uniform(-0.3, 0.3)
    yaw_b = rng.uniform(-0.3, 0.3)
    start = (lo + hi) / 2 + rng.uniform(-0.05, 0.05, 6) * (hi - lo)
    start[5] = lo[5] + 0.5 * (hi[5] - lo[5])
    mujoco.mj_resetData(model, data)
    data.qpos[:6] = start
    data.ctrl[:6] = start
    adr_a = model.joint("cube_a_free").qposadr[0]
    adr_b = model.joint("cube_b_free").qposadr[0]
    data.qpos[adr_a : adr_a + 7] = [xy_a[0], xy_a[1], CUBE_HALF, np.cos(yaw_a / 2), 0.0, 0.0, np.sin(yaw_a / 2)]
    data.qpos[adr_b : adr_b + 7] = [xy_b[0], xy_b[1], CUBE_HALF, np.cos(yaw_b / 2), 0.0, 0.0, np.sin(yaw_b / 2)]


def _contact_summary(model: mujoco.MjModel, data: mujoco.MjData) -> tuple[list[float], list[float], float]:
    """Return (cube_a robot contacts, cube_b robot contacts, cube_a-to-cube_b contact count)."""
    gid_a = model.geom("cube_a").id
    gid_b = model.geom("cube_b").id
    ca = [0.0, 0.0, 0.0]
    cb = [0.0, 0.0, 0.0]
    ab = 0.0
    for c in data.contact[: data.ncon]:
        g1, g2 = c.geom1, c.geom2
        if (g1 == gid_a and g2 == gid_b) or (g1 == gid_b and g2 == gid_a):
            ab += 1.0
            continue
        if gid_a in (g1, g2):
            other = g2 if g1 == gid_a else g1
            body = model.body(model.geom_bodyid[other]).name
            if body not in ("world", "cube_b"):
                ca[GRIPPER_BODIES.index(body) if body in GRIPPER_BODIES else 2] += 1.0
        if gid_b in (g1, g2):
            other = g2 if g1 == gid_b else g1
            body = model.body(model.geom_bodyid[other]).name
            if body not in ("world", "cube_a"):
                cb[GRIPPER_BODIES.index(body) if body in GRIPPER_BODIES else 2] += 1.0
    return ca, cb, ab


def observe(model: mujoco.MjModel, data: mujoco.MjData) -> Observation:
    mujoco.mj_kinematics(model, data)  # mj_step leaves site poses / contacts one substep stale vs qpos
    mujoco.mj_comPos(model, data)
    mujoco.mj_collision(model, data)
    lo, hi = joint_ranges(model)
    q_rad = data.qpos[:6].copy()
    q_norm = to_normalized(q_rad, lo, hi)
    adr_a, dof_a = model.joint("cube_a_free").qposadr[0], model.joint("cube_a_free").dofadr[0]
    adr_b, dof_b = model.joint("cube_b_free").qposadr[0], model.joint("cube_b_free").dofadr[0]
    ca, cb, ab = _contact_summary(model, data)
    return {
        "q": [float(x) for x in q_norm],
        "q_rad": [float(x) for x in q_rad],
        "qd": [float(x) for x in data.qvel[:6]],
        "state": {f"{n}.pos": float(v) for n, v in zip(JOINTS, q_norm)},
        "ee": [float(x) for x in data.site("gripperframe").xpos],
        "cube_a": [float(x) for x in data.qpos[adr_a : adr_a + 3]],
        "cube_a_quat": [float(x) for x in data.qpos[adr_a + 3 : adr_a + 7]],
        "cube_a_vel": [float(x) for x in data.qvel[dof_a : dof_a + 3]],
        "cube_a_contacts": ca,
        "cube_b": [float(x) for x in data.qpos[adr_b : adr_b + 3]],
        "cube_b_quat": [float(x) for x in data.qpos[adr_b + 3 : adr_b + 7]],
        "cube_b_vel": [float(x) for x in data.qvel[dof_b : dof_b + 3]],
        "cube_b_contacts": cb,
        "cube_ab_contact": float(ab),
    }


def apply(model: mujoco.MjModel, data: mujoco.MjData, action: np.ndarray) -> None:
    lo, hi = joint_ranges(model)
    data.ctrl[:6] = to_radians(np.clip(action, NORM_LO, NORM_HI), lo, hi)


def xy_distance(sample: Sample) -> float:
    return float(np.hypot(*(np.subtract(sample.obs["cube_a"][:2], sample.obs["cube_b"][:2]))))


def is_grasped(sample: Sample) -> bool:
    c = sample.obs["cube_a_contacts"]
    return c[0] > 0.0 and c[1] > 0.0


def is_released(sample: Sample) -> bool:
    o = sample.obs
    return sum(o["cube_a_contacts"]) == 0.0 and sum(o["cube_b_contacts"]) == 0.0


def _is_resting_on_base(sample: Sample) -> bool:
    o = sample.obs
    return (
        xy_distance(sample) < STACK_XY_TOL
        and abs(o["cube_b"][2] - CUBE_HALF) < REST_Z_TOL
        and abs(o["cube_a"][2] - (o["cube_b"][2] + 2.0 * CUBE_HALF)) < REST_Z_TOL
        and o["cube_ab_contact"] > 0.0
    )


def is_stacked(sample: Sample) -> bool:
    o = sample.obs
    return (
        _is_resting_on_base(sample)
        and float(np.linalg.norm(o["cube_a_vel"])) < SPEED_TOL
        and float(np.linalg.norm(o["cube_b_vel"])) < SPEED_TOL
        and is_released(sample)
    )


def check(history: list[Sample]) -> Verdict:
    last = history[-1]
    lifted = any(_is_valid_lift(s) for s in history)
    metrics = {
        "final_xy_distance": xy_distance(last),
        "min_xy_distance": min(xy_distance(s) for s in history),
        "final_cube_a_z": float(last.obs["cube_a"][2]),
        "final_cube_b_z": float(last.obs["cube_b"][2]),
        "max_cube_a_height": max(float(s.obs["cube_a"][2]) for s in history),
        "lifted": float(lifted),
        "grasped": float(any(is_grasped(s) for s in history)),
        "cube_ab_contact": float(last.obs["cube_ab_contact"] > 0.0),
        "released": float(is_released(last)),
    }
    streak_start = None
    for sample in reversed(history):
        if not is_stacked(sample):
            break
        streak_start = sample.t
    if lifted and streak_start is not None and last.t - streak_start >= HOLD_TIME - 1e-9:
        metrics["time_to_success"] = last.t
        return Verdict("passed", None, f"cube_a stacked on cube_b and released from t={streak_start:.2f} s", metrics)
    if last.t >= TIME_LIMIT - 1e-9:
        if streak_start is not None and not lifted and last.t - streak_start >= HOLD_TIME - 1e-9:
            reason = "not_lifted"
            msg = "cube_a ended stacked on cube_b but was never lifted while grasped away from cube_b"
        elif not is_released(last):
            reason = "not_released"
            msg = "robot still in contact with a cube at the end (not released)"
        else:
            reason = "timeout"
            msg = (
                f"cube_a ended {metrics['final_xy_distance']:.3f} m (xy) from cube_b at z={metrics['final_cube_a_z']:.3f} m "
                f"(needs xy < {STACK_XY_TOL} m, stacked on cube_b at z~{3 * CUBE_HALF:.4f} m, touching, settled, released for {HOLD_TIME} s)"
            )
        return Verdict("failed", reason, msg, metrics)
    return Verdict("running", None, "", metrics)


def _is_valid_lift(sample: Sample) -> bool:
    return sample.obs["cube_a"][2] > LIFT_Z and is_grasped(sample) and xy_distance(sample) >= CARRY_SEP


def _last_lift_index(history: Sequence[Sample]) -> int | None:
    """Index of the last valid lift (same rule as check()'s `lifted`), tolerant of later grasp flickers."""
    for i in range(len(history) - 1, -1, -1):
        if _is_valid_lift(history[i]):
            return i
    return None


def progress(history: Sequence[Sample]) -> float:
    try:
        value = _progress(history)
    except (ValueError, FloatingPointError):
        return 0.0
    return value if np.isfinite(value) else 0.0  # non-finite observations never yield NaN credit


def _progress(history: Sequence[Sample]) -> float:
    """Ordered 6-stage progress in [0, 0.99] derived from observations only:
    0. approach: move gripper tip (ee) close to cube_a.
    1. grasp: establish two-jaw contact on cube_a (is_grasped).
    2. lift: while grasped away from cube_b, lift cube_a centre above LIFT_Z.
    3. carry: while grasped and lifted, carry cube_a horizontally over cube_b.
    4. place: lower the validly lifted/carried cube_a onto cube_b.
    5. release_settle: rest cube_a on cube_b (in contact), release all robot contacts,
       settle both cube speeds < SPEED_TOL, and hold for HOLD_TIME.
    Stages only count when completed in order and not undone by the final sample.
    """
    if not history:
        return 0.0
    first, last = history[0], history[-1]
    o0, ol = first.obs, last.obs
    za = ol["cube_a"][2]
    zb = ol["cube_b"][2]
    stack_z = zb + 2.0 * CUBE_HALF
    n_stages = 6.0

    lift_i = _last_lift_index(history)

    if _is_resting_on_base(last) and lift_i is not None:
        carried_over = any(
            is_grasped(s) and xy_distance(s) < STACK_XY_TOL + 0.025 for s in history[lift_i + 1 :]
        )
        if carried_over:
            if is_stacked(last):
                streak_start = last.t
                for sample in reversed(history):
                    if not is_stacked(sample):
                        break
                    streak_start = sample.t
                hold_frac = min(max(0.0, last.t - streak_start) / HOLD_TIME, 1.0)
                stage_val = 5.0 + 0.3 + 0.7 * hold_frac
            else:
                released_frac = 1.0 if is_released(last) else 0.0
                spd = max(float(np.linalg.norm(ol["cube_a_vel"])), float(np.linalg.norm(ol["cube_b_vel"])))
                still_frac = 1.0 if spd < SPEED_TOL else float(np.clip(1.0 - (spd - SPEED_TOL) / 0.2, 0.0, 1.0))
                stage_val = 5.0 + 0.3 * (0.6 * released_frac + 0.4 * still_frac)
            return float(np.clip(stage_val / n_stages, 0.0, 0.99))

    if is_grasped(last):
        d_xy = xy_distance(last)
        has_lift = lift_i is not None and (za > LIFT_Z or d_xy < STACK_XY_TOL + 0.02)
        if not has_lift:
            lift_frac = float(np.clip((za - CUBE_HALF) / (LIFT_Z - CUBE_HALF), 0.0, 1.0)) if d_xy >= CARRY_SEP else 0.0
            return float(np.clip((2.0 + lift_frac) / n_stages, 0.0, 0.99))
        if d_xy >= STACK_XY_TOL:
            d0 = xy_distance(first)
            carry_frac = float(np.clip((d0 - d_xy) / max(d0 - STACK_XY_TOL, 0.05), 0.0, 1.0))
            return float(np.clip((3.0 + carry_frac) / n_stages, 0.0, 0.99))
        base_flat = abs(zb - CUBE_HALF) < REST_Z_TOL and za >= stack_z - REST_Z_TOL
        if not base_flat:  # cube_b knocked/tipped or cube_a underneath: no place credit
            return float(np.clip(3.0 / n_stages, 0.0, 0.99))
        assert lift_i is not None
        peak_z = max(s.obs["cube_a"][2] for s in history[lift_i:])
        lower_frac = float(np.clip(1.0 - (za - (stack_z + REST_Z_TOL)) / max(peak_z - (stack_z + REST_Z_TOL), 0.015), 0.0, 1.0))
        return float(np.clip((4.0 + lower_frac) / n_stages, 0.0, 0.99))

    ee_d = float(np.linalg.norm(np.subtract(ol["ee"], ol["cube_a"])))
    if ee_d <= APPROACH_TOL:
        c = ol["cube_a_contacts"]
        contact_frac = 0.5 if (c[0] > 0.0 or c[1] > 0.0) else 0.0
        close_frac = 0.4 * float(np.clip(1.0 - ee_d / APPROACH_TOL, 0.0, 1.0))
        return float(np.clip((1.0 + contact_frac + close_frac) / n_stages, 0.0, 0.99))

    ee_d0 = float(np.linalg.norm(np.subtract(o0["ee"], o0["cube_a"])))
    approach_frac = float(np.clip((ee_d0 - ee_d) / max(ee_d0 - APPROACH_TOL, 0.05), 0.0, 1.0))
    return float(np.clip(approach_frac / n_stages, 0.0, 0.99))


TASK = TaskSpec(
    name="so101_stack",
    difficulty="expert",
    goal="Pick up the red cube with an SO-101 arm's gripper and stack it stably on top of the free blue cube, then release it (LeRobot joint interface).",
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
