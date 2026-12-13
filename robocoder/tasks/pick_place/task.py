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
    version=3,  # bump whenever check/reset/scene changes; v3: held-out seeds are domain-randomized (randomize.toml)
)
