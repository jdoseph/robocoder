"""acrobot_swingup: reference reliability (nominal + held-out randomized), grader semantics, partial credit, brief."""

from __future__ import annotations

import re
from pathlib import Path

import mujoco
import pytest

from robocoder.episode import run_episode
from robocoder.randomize import load_config, sample_params
from robocoder.tasks import get_task
from robocoder.tasks.acrobot_swingup import task as acro
from robocoder.types import Sample

TASK = get_task("acrobot_swingup")
README = Path(TASK.readme_path).read_text()
N_SEEDS = 40


def _write(tmp_path: Path, body: str, name: str = "controller.py") -> Path:
    path = tmp_path / name
    path.write_text(body)
    return path


def _obs(z: float) -> dict:
    return {"q": [0.0, 0.0], "qd": [0.0, 0.0], "tip": [0.0, z], "tip_vel": [0.0, 0.0]}


def _hist(heights, dt: float = 0.02) -> list[Sample]:
    return [Sample(round(i * dt, 10), _obs(z)) for i, z in enumerate(heights)]


# --- reference reliability (the 200+ seed runs are in the lane report; the committed test uses fewer) ---------------


@pytest.mark.parametrize("mode", ["nominal", "heldout"])
def test_reference_passes_every_seed(mode: str, tmp_path: Path) -> None:
    salt = "" if mode == "heldout" else None
    start = 0 if mode == "nominal" else 1000
    failed = []
    for seed in range(start, start + N_SEEDS):
        r = run_episode(TASK, TASK.reference_path, seed, False, tmp_path / f"{mode}_{seed}", rand_salt=salt)
        if not r.passed:
            failed.append((seed, r.failure_reason, r.message))
    assert not failed, failed


def test_zero_action_fails(tmp_path: Path) -> None:
    ctrl = _write(tmp_path, "def control(obs, t):\n    return [0.0]\n")
    for seed in range(3):
        r = run_episode(TASK, ctrl, seed, False, tmp_path / f"z{seed}")
        assert not r.passed and r.failure_reason == "timeout"
        assert r.sim_time == pytest.approx(acro.TIME_LIMIT)
        assert 0.0 <= r.score < 0.2


def test_deterministic(tmp_path: Path) -> None:
    a = run_episode(TASK, TASK.reference_path, 7, False, tmp_path / "a", rand_salt="")
    b = run_episode(TASK, TASK.reference_path, 7, False, tmp_path / "b", rand_salt="")
    assert (a.passed, a.sim_time, a.metrics, a.trajectory_sha256) == (b.passed, b.sim_time, b.metrics, b.trajectory_sha256)


def test_randomization_config_is_valid() -> None:
    cfg = load_config(TASK)
    assert cfg is not None
    p = sample_params(TASK, 3, "")
    assert set(cfg.q_keys + cfg.qd_keys) <= {"q", "qd", "tip", "tip_vel"}
    obs = TASK.observe(*(lambda m: (m, mujoco.MjData(m)))(mujoco.MjModel.from_xml_path(str(TASK.xml_path))))
    assert set(cfg.q_keys + cfg.qd_keys) <= set(obs) and p["latency_steps"] in (0, 1)


# --- check() semantics -------------------------------------------------------------------------------------------


def test_hold_exactly_one_second_passes_and_stops_at_hold_end() -> None:
    n_hold = round(acro.HOLD_TIME * TASK.control_hz) + 1  # first and last sample exactly HOLD_TIME apart
    h = _hist([-2.0] * 10 + [acro.TIP_HEIGHT] * n_hold)
    v = acro.check(h)
    assert v.status == "passed" and v.metrics["time_to_success"] == pytest.approx(h[-1].t)
    assert acro.check(h[:-1]).status == "running"  # one sample earlier the hold is 0.02 s short


def test_dip_below_line_restarts_the_hold() -> None:
    n = round(acro.HOLD_TIME * TASK.control_hz)
    h = _hist([acro.TIP_HEIGHT] * n + [acro.TIP_HEIGHT - 0.001] + [acro.TIP_HEIGHT] * n)
    assert acro.check(h).status == "running"
    assert acro.check(_hist([acro.TIP_HEIGHT] * (n + 1))).status == "passed"


def test_pass_earlier_in_history_still_counts() -> None:
    n = round(acro.HOLD_TIME * TASK.control_hz) + 1
    h = _hist([acro.TIP_HEIGHT + 0.1] * n + [-2.0] * 20)
    assert acro.check(h).status == "passed"


def test_timeout_verdict_at_last_sample_only() -> None:
    steps = round(acro.TIME_LIMIT * TASK.control_hz)
    h = _hist([-2.0] * (steps + 1))
    v = acro.check(h)
    assert v.status == "failed" and v.reason == "timeout" and h[-1].t == pytest.approx(acro.TIME_LIMIT)
    assert acro.check(h[:-1]).status == "running"


def test_hold_completing_on_last_sample_passes() -> None:
    steps = round(acro.TIME_LIMIT * TASK.control_hz)
    n = round(acro.HOLD_TIME * TASK.control_hz) + 1
    h = _hist([-2.0] * (steps + 1 - n) + [acro.TIP_HEIGHT] * n)
    assert h[-1].t == pytest.approx(acro.TIME_LIMIT) and acro.check(h).status == "passed"


def test_only_tip_height_matters_not_speed() -> None:
    n = round(acro.HOLD_TIME * TASK.control_hz) + 1
    h = [Sample(i * 0.02, {**_obs(2.0), "tip_vel": [9.0, 9.0], "qd": [9.0, 9.0]}) for i in range(n)]
    assert acro.check(h).status == "passed"


# --- progress() -------------------------------------------------------------------------------------------------


def test_progress_bounds_monotone_and_capped() -> None:
    assert acro.progress([]) == 0.0
    assert acro.progress(_hist([-2.0] * 30)) == pytest.approx(0.0)
    steps = round(acro.TIME_LIMIT * TASK.control_hz)
    vals = []
    for z in (-2.0, -1.0, 0.0, 1.0, 1.59, 1.6):
        vals.append(acro.progress(_hist([-2.0] * 5 + [z] * 5 + [-2.0] * (steps - 10))))
    assert vals == sorted(vals) and vals[0] == pytest.approx(0.0) and all(0.0 <= v <= 0.99 for v in vals)
    prefix = [acro.progress(_hist([-2.0] * 5 + [1.0, 1.7, 1.7, 1.7, -1.0, -2.0])[:k]) for k in range(1, 11)]
    assert prefix == sorted(prefix)  # more history never lowers it
    assert acro.progress(_hist([2.0] * 200)) == pytest.approx(0.99)  # never 1.0 itself; the harness grants 1.0 on a pass


def test_partial_credit_reflects_progress_and_pass_is_one(tmp_path: Path) -> None:
    ref = run_episode(TASK, TASK.reference_path, 0, False, tmp_path / "r")
    assert ref.passed and ref.score == 1.0
    kick = _write(tmp_path, "def control(obs, t):\n    return [8.0 if obs['qd'][0] >= 0 else -8.0]\n", "kick.py")
    r = run_episode(TASK, kick, 0, False, tmp_path / "k")
    zero = run_episode(TASK, _write(tmp_path, "def control(obs, t):\n    return [0.0]\n", "z.py"), 0, False, tmp_path / "z")
    assert not r.passed and zero.score < r.score <= 0.99


# --- the brief states every number the grader uses --------------------------------------------------------------


def _mentions(value: float) -> bool:
    text = f"{value:g}"
    return re.search(rf"(?<![\d.]){re.escape(text)}(?![\d])", README) is not None or f"{value:.1f}" in README


@pytest.mark.parametrize("name", ["TIP_HEIGHT", "HOLD_TIME", "TIME_LIMIT", "TORQUE_LIMIT", "START_ANGLE", "L1", "L2"])
def test_brief_states_check_constants(name: str) -> None:
    assert _mentions(getattr(acro, name)), f"README.md does not mention {name}={getattr(acro, name)}"


def test_brief_states_physics_and_obs_keys() -> None:
    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    masses = set(round(float(m), 3) for m in model.body_mass[1:])
    assert masses == {1.0} and "1.0 kg" in README
    assert set(round(float(d), 3) for d in model.dof_damping) == {0.01} and "0.01" in README
    assert abs(model.opt.timestep - 0.005) < 1e-12 and "5 ms" in README
    assert "9.81" in README and "50 Hz" in README and "40 s" in README
    for key in ("`q`", "`qd`", "`tip`", "`tip_vel`"):
        assert key in README
    obs = TASK.observe(model, mujoco.MjData(model))
    assert set(obs) == {"q", "qd", "tip", "tip_vel"}
    assert TASK.action_range == (-acro.TORQUE_LIMIT, acro.TORQUE_LIMIT)
    assert float(model.actuator_ctrlrange[0, 1]) == acro.TORQUE_LIMIT


def test_registered_and_metadata() -> None:
    assert TASK.difficulty == "expert" and TASK.version == 1 and TASK.control_hz == 50
    assert Path(TASK.reference_path).name == "reference_controller.py"
