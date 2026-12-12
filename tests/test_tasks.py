from pathlib import Path

import pytest

from robocoder.episode import evaluate
from robocoder.tasks import TASKS, get_task
from robocoder.tasks.arm_reach.task import check as arm_check
from robocoder.tasks.cartpole_balance.task import check as cartpole_check
from robocoder.types import Sample

SEEDS = [0, 1, 2]


def zero_controller(tmp_path: Path, action_dim: int) -> Path:
    path = tmp_path / "zero.py"
    path.write_text(f"def control(obs, t):\n    return [0.0] * {action_dim}\n")
    return path


@pytest.mark.parametrize("name", list(TASKS))
def test_reference_passes_all_seeds(name: str, tmp_path: Path) -> None:
    task = get_task(name)
    report = evaluate(task, task.reference_path, SEEDS, tmp_path, render=False)
    assert report.passed, [r.message for r in report.seeds]
    assert len(report.seeds) == 3


@pytest.mark.parametrize("name", list(TASKS))
def test_zero_controller_fails(name: str, tmp_path: Path) -> None:
    task = get_task(name)
    report = evaluate(task, zero_controller(tmp_path, task.action_dim), SEEDS, tmp_path / "out", render=False)
    assert not any(r.passed for r in report.seeds)
    assert all(r.failure_reason for r in report.seeds)


@pytest.mark.parametrize("name", list(TASKS))
def test_task_readme_and_reference_exist(name: str) -> None:
    task = get_task(name)
    assert task.readme_path.read_text().startswith(f"# {name}")
    assert task.reference_path.exists()


def test_episodes_are_deterministic(tmp_path: Path) -> None:
    task = get_task("arm_reach")
    first = evaluate(task, task.reference_path, [1], tmp_path / "a", render=False)
    second = evaluate(task, task.reference_path, [1], tmp_path / "b", render=False)
    assert first.seeds == second.seeds


def test_controller_failure_is_reported_in_episode(tmp_path: Path) -> None:
    bad = tmp_path / "bad.py"
    bad.write_text("def control(obs, t):\n    return [0.0, 0.0]\n")
    report = evaluate(get_task("cartpole_balance"), bad, [0], tmp_path / "out", render=False)
    assert report.seeds[0].failure_reason == "bad_action"
    assert report.seeds[0].steps == 0


def cartpole_history(angles: list[float], xs: list[float] | None = None, dt: float = 0.02) -> list[Sample]:
    xs = xs or [0.0] * len(angles)
    return [Sample(i * dt, {"cart_x": x, "cart_v": 0.0, "pole_angle": a, "pole_vel": 0.0}) for i, (a, x) in enumerate(zip(angles, xs))]


def test_cartpole_check_pole_fell() -> None:
    verdict = cartpole_check(cartpole_history([0.1, 0.2, 0.41]))
    assert (verdict.status, verdict.reason) == ("failed", "pole_fell")
    assert "0.41 rad at t=0.04 s" in verdict.message


def test_cartpole_check_cart_out_of_range() -> None:
    verdict = cartpole_check(cartpole_history([0.0, 0.0], [1.0, 2.1]))
    assert verdict.reason == "cart_out_of_range"


def test_cartpole_check_pass_needs_full_duration() -> None:
    assert cartpole_check(cartpole_history([0.1] * 500)).status == "running"
    assert cartpole_check(cartpole_history([0.1] * 501)).status == "passed"


def arm_history(distances: list[float], speed: float = 0.0, dt: float = 0.02) -> list[Sample]:
    return [
        Sample(i * dt, {"ee": [d, 0.0], "ee_vel": [speed, 0.0], "target": [0.0, 0.0]}) for i, d in enumerate(distances)
    ]


def test_arm_check_requires_continuous_hold() -> None:
    near, far = 0.01, 0.1
    assert arm_check(arm_history([near] * 25)).status == "running"
    assert arm_check(arm_history([near] * 26)).status == "passed"
    assert arm_check(arm_history([near] * 20 + [far] + [near] * 20)).status == "running"


def test_arm_check_rejects_fast_pass_through() -> None:
    assert arm_check(arm_history([0.01] * 40, speed=0.2)).status == "running"


def test_arm_check_times_out() -> None:
    verdict = arm_check(arm_history([0.5] * 251))
    assert (verdict.status, verdict.reason) == ("failed", "timeout")
