import math
from collections.abc import Sequence
from pathlib import Path

import mujoco
import numpy as np

from robocoder.types import Observation, Sample, TaskSpec, Verdict

HERE = Path(__file__).parent
ANGLE_TOL = 0.2  # rad: |pole_angle| must stay below this during the hold window
RAIL_LIMIT = 0.8  # m: |cart_x| must stay below this at every sample
HOLD_TIME = 3.0  # s: the pole must be within ANGLE_TOL for this final stretch of the episode
DURATION = 14.0  # s: episode length (the hold window is [DURATION - HOLD_TIME, DURATION])
FORCE_LIMIT = 3.0  # N
START_OFFSET = (0.05, 0.15)  # rad: pole starts at pi + (random sign) * U(START_OFFSET)
_EPS = 1e-9


def _wrap(a: float) -> float:
    """Wrap an angle into (-pi, pi]."""
    w = (a + math.pi) % (2 * math.pi) - math.pi
    return math.pi if w == -math.pi else w


def reset(model: mujoco.MjModel, data: mujoco.MjData, rng: np.random.Generator) -> None:
    mujoco.mj_resetData(model, data)
    data.qpos[1] = math.pi + rng.choice([-1, 1]) * rng.uniform(*START_OFFSET)


def observe(model: mujoco.MjModel, data: mujoco.MjData) -> Observation:
    return {
        "cart_x": float(data.qpos[0]),
        "cart_v": float(data.qvel[0]),
        "pole_angle": _wrap(float(data.qpos[1])),
        "pole_vel": float(data.qvel[1]),
    }


def apply(model: mujoco.MjModel, data: mujoco.MjData, action: np.ndarray) -> None:
    data.ctrl[:] = action


def _first_rail_violation(history: Sequence[Sample]) -> int | None:
    for i, s in enumerate(history):
        if abs(s.obs["cart_x"]) >= RAIL_LIMIT:
            return i
    return None


def _longest_upright_run(history: Sequence[Sample]) -> float:
    """Longest stretch of consecutive samples with |pole_angle| < ANGLE_TOL, in seconds."""
    best = run_start = None
    best_len = 0.0
    for s in history:
        if abs(s.obs["pole_angle"]) < ANGLE_TOL:
            if run_start is None:
                run_start = s.t
            best_len = max(best_len, s.t - run_start)
        else:
            run_start = None
    return best_len


def check(history: list[Sample]) -> Verdict:
    last = history[-1]
    max_x = max(abs(s.obs["cart_x"]) for s in history)
    window = [s for s in history if s.t >= DURATION - HOLD_TIME - _EPS]
    hold = _longest_upright_run(history)
    metrics = {
        "max_cart_x": max_x,
        "longest_upright_s": hold,
        "max_angle_in_window": max((abs(s.obs["pole_angle"]) for s in window), default=math.pi),
    }
    bad = _first_rail_violation(history)
    if bad is not None:
        s = history[bad]
        return Verdict("failed", "cart_out_of_range", f"cart reached x={s.obs['cart_x']:.2f} m at t={s.t:.2f} s (rail limit {RAIL_LIMIT})", metrics)
    if last.t >= DURATION - _EPS:
        off = [s for s in window if abs(s.obs["pole_angle"]) >= ANGLE_TOL]
        if off:
            return Verdict("failed", "not_upright", f"pole left |angle| < {ANGLE_TOL} rad at t={off[-1].t:.2f} s inside the final {HOLD_TIME:g} s window (angle {off[-1].obs['pole_angle']:.2f})", metrics)
        return Verdict("passed", None, f"pole held within {ANGLE_TOL} rad for the final {HOLD_TIME:g} s (max cart |x| {max_x:.2f} m)", metrics)
    return Verdict("running", None, "", metrics)


def progress(history: Sequence[Sample]) -> float:
    """Partial credit in [0, 0.99): half for the swing (highest the pole tip got, (1 + cos(angle)) / 2 at its best
    sample), half for the balance (longest continuous |angle| < 0.2 stretch as a fraction of the 3 s hold).
    Samples from the first rail violation onward are ignored; both terms only grow with the history."""
    if not history:
        return 0.0
    bad = _first_rail_violation(history)
    h = history if bad is None else history[:bad]
    if not h:
        return 0.0
    height = max((1.0 + math.cos(s.obs["pole_angle"])) / 2.0 for s in h)
    swing = 0.5 * height ** 2  # squared: hanging-ish partial swings earn little, near-top earns most
    hold = 0.5 * min(1.0, _longest_upright_run(h) / HOLD_TIME)
    return float(np.clip(swing + hold, 0.0, 0.99))


TASK = TaskSpec(
    name="cartpole_swingup",
    difficulty="hard",
    goal="Swing a hanging pole up by pumping the cart on a short rail, then balance it upright for the final 3 s of a 14 s episode.",
    xml_path=HERE / "scene.xml",
    readme_path=HERE / "README.md",
    reference_path=HERE / "reference_controller.py",
    control_hz=50,
    time_limit=DURATION,
    action_dim=1,
    action_range=(-FORCE_LIMIT, FORCE_LIMIT),
    reset=reset,
    observe=observe,
    apply=apply,
    check=check,
    progress=progress,
    version=2,  # 1: first release; 2: brief corrections (servo gain wording, held-out disclosure, noise-after-wrap); bump whenever check/reset/scene changes
)
