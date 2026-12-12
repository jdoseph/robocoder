from pathlib import Path

import pytest

from robocoder.episode import evaluate
from robocoder.tasks import get_task
from robocoder.tasks.biped_balance.task import check as biped_check
from robocoder.tasks.pick_place.task import check as pick_check
from robocoder.types import Sample

P2_TASKS = ["block_push", "pick_place", "biped_balance"]
SEEDS = [0, 1, 2]


def write_controller(tmp_path: Path, action_dim: int) -> Path:
    path = tmp_path / "zero.py"
    path.write_text(f"def control(obs, t):\n    return [0.0] * {action_dim}\n")
    return path


@pytest.mark.parametrize("name", P2_TASKS)
def test_reference_passes_all_seeds(name: str, tmp_path: Path) -> None:
    task = get_task(name)
    report = evaluate(task, task.reference_path, SEEDS, tmp_path, render=False)
    assert report.passed, [r.message for r in report.seeds]
    assert all(r.failure_reason is None for r in report.seeds)


@pytest.mark.parametrize("name", P2_TASKS)
def test_zero_controller_fails_all_seeds(name: str, tmp_path: Path) -> None:
    task = get_task(name)
    report = evaluate(task, write_controller(tmp_path, task.action_dim), SEEDS, tmp_path / "out", render=False)
    assert not any(r.passed for r in report.seeds)
    assert all(r.failure_reason for r in report.seeds)


def test_pick_place_pushing_along_the_table_fails(tmp_path: Path) -> None:
    pusher = tmp_path / "push.py"
    pusher.write_text(
        "def control(obs, t):\n"
        "    return [min(obs['pad_x'], obs['gripper'][0] + 0.01), 0.04, 0.0]\n"
    )
    report = evaluate(get_task("pick_place"), pusher, [0], tmp_path / "out", render=False)
    assert not report.passed


def pick_sample(t: float, box_x: float, box_z: float, gap: float, speed: float = 0.0) -> Sample:
    return Sample(t, {"box": [box_x, box_z], "box_vel": [speed, 0.0], "gap": gap, "pad_x": 0.5})


def test_pick_place_check_requires_open_gripper_and_hold() -> None:
    held = [pick_sample(i * 0.02, 0.5, 0.03, 0.06) for i in range(40)]
    assert pick_check(held).status == "running"
    released = [pick_sample(i * 0.02, 0.5, 0.03, 0.12) for i in range(40)]
    assert pick_check(released).status == "passed"


def test_pick_place_check_rejects_box_off_pad_or_lifted() -> None:
    assert pick_check([pick_sample(i * 0.02, 0.6, 0.03, 0.12) for i in range(40)]).status == "running"
    assert pick_check([pick_sample(i * 0.02, 0.5, 0.2, 0.12) for i in range(40)]).status == "running"


def biped_sample(t: float, height: float = 0.65, pitch: float = 0.0, body_contact: float = 0.0) -> Sample:
    return Sample(t, {"torso_height": height, "torso_pitch": pitch, "body_contact": body_contact})


def test_biped_check_failure_modes() -> None:
    assert biped_check([biped_sample(0.0), biped_sample(0.02, pitch=-0.6)]).reason == "torso_pitch"
    assert biped_check([biped_sample(0.0), biped_sample(0.02, height=0.4)]).reason == "torso_too_low"
    assert biped_check([biped_sample(0.0), biped_sample(0.02, body_contact=1.0)]).reason == "body_contact"


def test_biped_check_passes_only_at_full_duration() -> None:
    assert biped_check([biped_sample(i * 0.02) for i in range(400)]).status == "running"
    assert biped_check([biped_sample(i * 0.02) for i in range(401)]).status == "passed"
