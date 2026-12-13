from collections.abc import Sequence
from pathlib import Path

import mujoco
import numpy as np

from robocoder.types import Observation, Sample, TaskSpec, Verdict

HERE = Path(__file__).parent
PAD_TOL = 0.03
BOX_HALF = 0.03
MIN_GAP = 0.062
MAX_BOX_SPEED = 0.02
HOLD_TIME = 0.5
TIME_LIMIT = 20.0
FINGER_INNER_OPEN = 0.065


def reset(model: mujoco.MjModel, data: mujoco.MjData, rng: np.random.Generator) -> None:
    mujoco.mj_resetData(model, data)
    box_x = rng.uniform(-0.65, -0.35)
    pad_x = rng.uniform(0.35, 0.65)
    data.qpos[model.joint("gx").qposadr[0]] = rng.uniform(-0.2, 0.2)
    data.qpos[model.joint("gz").qposadr[0]] = 0.3
    box = model.joint("box_free").qposadr[0]
    data.qpos[box : box + 3] = [box_x, 0.0, BOX_HALF]
    data.mocap_pos[0] = [pad_x, 0.0, 0.0]
    data.ctrl[:] = [data.qpos[0], 0.3, 0.0, 0.0]


def observe(model: mujoco.MjModel, data: mujoco.MjData) -> Observation:
    q = lambda name: float(data.qpos[model.joint(name).qposadr[0]])
    v = lambda name: float(data.qvel[model.joint(name).dofadr[0]])
    box = data.body("box")
    return {
        "gripper": [q("gx"), q("gz")],
        "gripper_vel": [v("gx"), v("gz")],
        "finger_close": (q("fl") + q("fr")) / 2,
        "gap": 2 * (FINGER_INNER_OPEN - (q("fl") + q("fr")) / 2),
        "box": [float(box.xpos[0]), float(box.xpos[2])],
        "box_vel": [float(data.qvel[model.joint("box_free").dofadr[0]]), float(data.qvel[model.joint("box_free").dofadr[0] + 2])],
        "pad_x": float(data.mocap_pos[0, 0]),
    }


def apply(model: mujoco.MjModel, data: mujoco.MjData, action: np.ndarray) -> None:
    data.ctrl[:] = [action[0], action[1], action[2], action[2]]


def box_speed(sample: Sample) -> float:
    return float(np.hypot(*sample.obs["box_vel"]))


def is_placed(sample: Sample) -> bool:
    obs = sample.obs
    return (
        abs(obs["box"][0] - obs["pad_x"]) < PAD_TOL
        and BOX_HALF - 0.01 < obs["box"][1] < BOX_HALF + 0.005
        and box_speed(sample) < MAX_BOX_SPEED
        and obs["gap"] > MIN_GAP
    )


def check(history: list[Sample]) -> Verdict:
    last = history[-1]
    start_x = history[0].obs["box"][0]
    metrics = {
        "max_box_height": max(s.obs["box"][1] for s in history) - BOX_HALF,
        "final_pad_error": abs(last.obs["box"][0] - last.obs["pad_x"]),
        "box_travel": abs(last.obs["box"][0] - start_x),
    }
    streak_start = None
    for sample in reversed(history):
        if not is_placed(sample):
            break
        streak_start = sample.t
    if streak_start is not None and last.t - streak_start >= HOLD_TIME - 1e-9:
        metrics["time_to_success"] = last.t
        return Verdict("passed", None, f"box rested on the pad with the gripper open from t={streak_start:.2f} s to t={last.t:.2f} s", metrics)
    if last.t >= TIME_LIMIT - 1e-9:
        message = (
            f"box was {metrics['final_pad_error']:.3f} m from the pad centre at t={last.t:.2f} s, "
            f"height {last.obs['box'][1] - BOX_HALF:.3f} m above the table, gap {last.obs['gap']:.3f} m "
            f"(needs < {PAD_TOL} m, resting, gap > {MIN_GAP} m for {HOLD_TIME} s)"
        )
        return Verdict("failed", "timeout", message, metrics)
    return Verdict("running", None, "", metrics)


APPROACH_TOL = 0.05
LIFT_Z = 0.13  # box centre height so bottom clears the 0.10 m wall
WALL_CLEAR_X = 0.05


def _is_grasped(sample: Sample) -> bool:
    o = sample.obs
    return (
        abs(o["gripper"][0] - o["box"][0]) < 0.04
        and abs(o["gripper"][1] - o["box"][1]) < 0.04
        and 0.051 <= o["gap"] <= MIN_GAP
    )


def _is_resting_on_pad(sample: Sample) -> bool:
    o = sample.obs
    return abs(o["box"][0] - o["pad_x"]) < PAD_TOL and BOX_HALF - 0.01 < o["box"][1] < BOX_HALF + 0.005


def _last_grasp_run(history: Sequence[Sample]) -> tuple[int, int] | None:
    end = None
    for i in range(len(history) - 1, -1, -1):
        if _is_grasped(history[i]):
            end = i
            break
    if end is None:
        return None
    start = end
    while start > 0 and _is_grasped(history[start - 1]):
        start -= 1
    return start, end


def progress(history: Sequence[Sample]) -> float:
    """Ordered 6-stage progress in [0, 0.99] derived from observations only:
    0. approach: move gripper to the box.
    1. grasp: close fingers onto the box while aligned with it.
    2. lift: while grasped, lift the box to wall-clearing height (z >= 0.13 m).
    3. carry: while grasped and lifted, carry the box horizontally to the pad.
    4. place: lower the validly lifted/carried box onto the pad resting height.
    5. release_settle: open gripper (> MIN_GAP), keep box still, and hold for HOLD_TIME.
    Credit requires stages to be completed in order without being undone by the final sample
    (dropping the box loses grasp/lift/carry credit; knocking it onto the pad without a grasp
    and lift earns no place credit).
    """
    if not history:
        return 0.0
    first, last = history[0], history[-1]
    o0, ol = first.obs, last.obs
    pad_x = ol["pad_x"]
    bx, bz = ol["box"]
    gx, gz = ol["gripper"]
    n_stages = 6.0

    if _is_resting_on_pad(last):
        run = _last_grasp_run(history)
        if run is not None:
            g_start, g_end = run
            lifted_in_run = any(s.obs["box"][1] >= LIFT_Z for s in history[g_start : g_end + 1])
            carried_to_pad = abs(history[g_end].obs["box"][0] - pad_x) < PAD_TOL + 0.05
            if lifted_in_run and carried_to_pad:
                if is_placed(last):
                    streak_start = last.t
                    for sample in reversed(history):
                        if not is_placed(sample):
                            break
                        streak_start = sample.t
                    hold_frac = min(max(0.0, last.t - streak_start) / HOLD_TIME, 1.0)
                    stage_val = 5.0 + 0.3 + 0.7 * hold_frac
                else:
                    open_frac = 1.0 if ol["gap"] > MIN_GAP else float(np.clip((ol["gap"] - 0.055) / (MIN_GAP - 0.055), 0.0, 1.0))
                    spd = box_speed(last)
                    still_frac = 1.0 if spd < MAX_BOX_SPEED else float(np.clip(1.0 - (spd - MAX_BOX_SPEED) / 0.2, 0.0, 1.0))
                    stage_val = 5.0 + 0.3 * (0.5 * open_frac + 0.5 * still_frac)
                return float(np.clip(stage_val / n_stages, 0.0, 0.99))

    if _is_grasped(last):
        run = _last_grasp_run(history)
        assert run is not None
        g_start, g_end = run
        run_samples = history[g_start : g_end + 1]
        peak_z = max(s.obs["box"][1] for s in run_samples)
        lifted_in_run = peak_z >= LIFT_Z
        has_lift = lifted_in_run and (bz >= LIFT_Z or bx > WALL_CLEAR_X or abs(bx - pad_x) < PAD_TOL)
        if not has_lift:
            lift_frac = float(np.clip((bz - BOX_HALF) / (LIFT_Z - BOX_HALF), 0.0, 1.0))
            return float(np.clip((2.0 + lift_frac) / n_stages, 0.0, 0.99))
        if abs(bx - pad_x) >= PAD_TOL:
            d0 = abs(o0["box"][0] - pad_x)
            df = abs(bx - pad_x)
            carry_frac = float(np.clip((d0 - df) / max(d0 - PAD_TOL, 0.1), 0.0, 1.0))
            return float(np.clip((3.0 + carry_frac) / n_stages, 0.0, 0.99))
        lower_frac = float(np.clip(1.0 - (bz - (BOX_HALF + 0.005)) / max(peak_z - (BOX_HALF + 0.005), 0.1), 0.0, 1.0))
        return float(np.clip((4.0 + lower_frac) / n_stages, 0.0, 0.99))

    if abs(gx - bx) < 0.04 and abs(gz - bz) < 0.04:
        full_open = 2.0 * FINGER_INNER_OPEN
        close_frac = 0.0 if ol["gap"] < 0.051 else float(np.clip((full_open - ol["gap"]) / (full_open - MIN_GAP), 0.0, 0.95))
        return float(np.clip((1.0 + close_frac) / n_stages, 0.0, 0.99))

    d0 = float(np.hypot(o0["gripper"][0] - o0["box"][0], o0["gripper"][1] - o0["box"][1]))
    df = float(np.hypot(gx - bx, gz - bz))
    approach_frac = 1.0 if df <= APPROACH_TOL else float(np.clip((d0 - df) / max(d0 - APPROACH_TOL, 0.05), 0.0, 1.0))
    return float(np.clip(approach_frac / n_stages, 0.0, 0.99))


TASK = TaskSpec(
    name="pick_place",
    difficulty="medium-hard",
    goal="Pick up a box with a gantry gripper, carry it over a wall and set it down on a target pad.",
    xml_path=HERE / "scene.xml",
    readme_path=HERE / "README.md",
    reference_path=HERE / "reference_controller.py",
    control_hz=50,
    time_limit=TIME_LIMIT,
    action_dim=3,
    action_range=(-1.0, 1.0),
    reset=reset,
    observe=observe,
    apply=apply,
    check=check,
    progress=progress,
    version=4,  # bump whenever check/reset/scene changes; v3: held-out seeds domain-randomized (randomize.toml); v4: partial credit progress()
)
