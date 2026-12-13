from collections.abc import Sequence
from pathlib import Path

import mujoco
import numpy as np

from robocoder.types import Observation, Sample, TaskSpec, Verdict

HERE = Path(__file__).parent
TIME_LIMIT = 8.0
MIN_HEIGHT = 0.5
MAX_PITCH = 0.5
MAX_PITCH_RATE = 6.0
PUSH_TIMES = (2.0, 5.0)
PUSH_DURATION = 0.1
PUSH_FORCE_RANGE = (60.0, 64.0)
JOINTS = ("hip_l", "knee_l", "ankle_l", "hip_r", "knee_r", "ankle_r")


def reset(model: mujoco.MjModel, data: mujoco.MjData, rng: np.random.Generator) -> None:
    mujoco.mj_resetData(model, data)
    data.userdata[:] = rng.choice([-1.0, 1.0], size=2) * rng.uniform(*PUSH_FORCE_RANGE, size=2)


def observe(model: mujoco.MjModel, data: mujoco.MjData) -> Observation:
    floor = model.geom("floor").id
    feet = {model.geom("foot_l").id: 0, model.geom("foot_r").id: 1}
    foot_contact = [0.0, 0.0]
    body_contact = 0.0
    for c in data.contact[: data.ncon]:
        other = c.geom2 if c.geom1 == floor else c.geom1 if c.geom2 == floor else None
        if other is None:
            continue
        if other in feet:
            foot_contact[feet[other]] = 1.0
        else:
            body_contact = 1.0
    qadr = [model.joint(j).qposadr[0] for j in JOINTS]
    dadr = [model.joint(j).dofadr[0] for j in JOINTS]
    return {
        "torso_height": float(data.qpos[1] + 0.65),
        "torso_pitch": float(data.qpos[2]),
        "torso_pitch_rate": float(data.qvel[2]),
        "torso_vel": [float(data.qvel[0]), float(data.qvel[1])],
        "q": data.qpos[qadr].tolist(),
        "qd": data.qvel[dadr].tolist(),
        "foot_contact": foot_contact,
        "body_contact": body_contact,
    }


def apply(model: mujoco.MjModel, data: mujoco.MjData, action: np.ndarray) -> None:
    data.ctrl[:] = action
    data.xfrc_applied[:] = 0.0
    for start, force in zip(PUSH_TIMES, data.userdata):
        if start - 1e-9 <= data.time < start + PUSH_DURATION - 1e-9:
            data.xfrc_applied[model.body("torso").id, 0] = force


def check(history: list[Sample]) -> Verdict:
    last = history[-1]
    metrics = {
        "min_height": min(s.obs["torso_height"] for s in history),
        "max_pitch": max(abs(s.obs["torso_pitch"]) for s in history),
    }
    for s in history:
        if s.obs["body_contact"]:
            return Verdict("failed", "body_contact", f"a non-foot body part touched the floor at t={s.t:.2f} s", metrics)
        if s.obs["torso_height"] < MIN_HEIGHT:
            message = f"torso height fell to {s.obs['torso_height']:.2f} m at t={s.t:.2f} s (limit {MIN_HEIGHT} m)"
            return Verdict("failed", "torso_too_low", message, metrics)
        if abs(s.obs["torso_pitch"]) > MAX_PITCH:
            message = f"torso pitch reached {abs(s.obs['torso_pitch']):.2f} rad at t={s.t:.2f} s (limit {MAX_PITCH} rad)"
            return Verdict("failed", "torso_pitch", message, metrics)
        pitch_rate = abs(s.obs.get("torso_pitch_rate", 0.0))
        if pitch_rate > MAX_PITCH_RATE:
            message = f"torso pitch rate reached {pitch_rate:.2f} rad/s at t={s.t:.2f} s (limit {MAX_PITCH_RATE} rad/s)"
            return Verdict("failed", "torso_pitch_rate", message, metrics)
    if last.t >= TIME_LIMIT - 1e-9:
        return Verdict("passed", None, f"stayed upright for {last.t:.1f} s through both pushes", metrics)
    return Verdict("running", None, "", metrics)


def _failed(sample: Sample) -> bool:
    obs = sample.obs
    return bool(
        obs["body_contact"]
        or obs["torso_height"] < MIN_HEIGHT
        or abs(obs["torso_pitch"]) > MAX_PITCH
        or abs(obs.get("torso_pitch_rate", 0.0)) > MAX_PITCH_RATE
    )


def progress(history: Sequence[Sample]) -> float:
    """Fraction of the time limit survived before the first failure sample, capped at 0.99."""
    if not history:
        return 0.0
    for s in history:
        if _failed(s):
            return float(np.clip(s.t / TIME_LIMIT, 0.0, 0.99))
    return float(np.clip(history[-1].t / TIME_LIMIT, 0.0, 0.99))


TASK = TaskSpec(
    name="biped_balance",
    difficulty="hard",
    goal="Keep a planar biped standing for 8 s while it is pushed twice.",
    xml_path=HERE / "scene.xml",
    readme_path=HERE / "README.md",
    reference_path=HERE / "reference_controller.py",
    control_hz=50,
    time_limit=TIME_LIMIT,
    action_dim=6,
    action_range=(-2.5, 2.5),
    reset=reset,
    observe=observe,
    apply=apply,
    check=check,
    progress=progress,
    version=4,  # bump whenever check/reset/scene changes; v3: held-out seeds domain-randomized (randomize.toml); v4: partial credit progress()
)
