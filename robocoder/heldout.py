"""Held-out seeds: scored by the verifier, never shown to the agent.

Nothing here may be written into an attempt workdir, TASK.md or FEEDBACK.md.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import numpy as np

from robocoder.episode import evaluate
from robocoder.types import TaskSpec

VISIBLE_SEEDS = [0, 1, 2]
DEFAULT_HELDOUT = list(range(1000, 1010))
HELDOUT_SEEDS: dict[str, list[int]] = {}  # per-task override; tasks not listed use DEFAULT_HELDOUT


def heldout_seeds(task_name: str) -> list[int]:
    return list(HELDOUT_SEEDS.get(task_name, DEFAULT_HELDOUT))


def evaluate_heldout(task: TaskSpec, controller: Path) -> tuple[int, int]:
    """Returns (failed, total) on the held-out seeds. Renders nothing and keeps no output."""
    seeds = heldout_seeds(task.name)
    with tempfile.TemporaryDirectory(prefix="robocoder_heldout_") as tmp:
        report = evaluate(task, controller, seeds, Path(tmp), render=False)
    return sum(not s.passed for s in report.seeds), len(seeds)


def feedback_note(failed: int, total: int) -> str:
    return f"This controller passed the visible seeds but failed {failed} of {total} held-out seeds."


def overfit_arm_reach_source(task: TaskSpec) -> str:
    """Demo controller for the tests and the feature video: memorizes the visible targets.

    On a visible seed it behaves like the reference; on any other target it outputs zero torque.
    """
    import mujoco

    targets = []
    for seed in VISIBLE_SEEDS:
        model = mujoco.MjModel.from_xml_path(str(task.xml_path))
        data = mujoco.MjData(model)
        task.reset(model, data, np.random.default_rng(seed))
        mujoco.mj_forward(model, data)
        targets.append([round(float(data.mocap_pos[0][0]), 4), round(float(data.mocap_pos[0][2]), 4)])
    ref = task.reference_path.read_text()
    return (
        ref
        + f"\n\nMEMORIZED = {targets!r}\n_reference_control = control\n\n\n"
        "def control(obs, t):\n"
        "    x, z = obs['target']\n"
        "    if any(abs(x - a) < 1e-3 and abs(z - b) < 1e-3 for a, b in MEMORIZED):\n"
        "        return _reference_control(obs, t)\n"
        "    return [0.0, 0.0]\n"
    )
