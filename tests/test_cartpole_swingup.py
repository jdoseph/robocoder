"""cartpole_swingup: reference, baselines, determinism, check()/progress() semantics, brief matches the grader."""

from __future__ import annotations

import math
import re
from multiprocessing import Pool
from pathlib import Path

import pytest

from robocoder.audit import load_entries
from robocoder.episode import evaluate, run_episode
from robocoder.randomize import load_config
from robocoder.tasks import get_task
from robocoder.tasks.cartpole_swingup import task as mod
from robocoder.types import Sample

TASK = get_task("cartpole_swingup")
N_SEEDS = 40  # the 200+ seed runs are in the lane report; keep CI fast


def _run_one(args: tuple[int, str | None]) -> tuple[int, bool, str | None]:
    import tempfile

    seed, salt = args
    with tempfile.TemporaryDirectory() as d:
        r = run_episode(TASK, TASK.reference_path, seed, False, Path(d), rand_salt=salt)
    return seed, r.passed, r.failure_reason


def _hist(points: list[tuple[float, float, float]]) -> list[Sample]:
    """(t, cart_x, pole_angle) triples."""
    return [Sample(t, {"cart_x": x, "cart_v": 0.0, "pole_angle": a, "pole_vel": 0.0}) for t, x, a in points]


def _ramp(angle_fn, x_fn=lambda t: 0.0, upto: float = mod.DURATION) -> list[Sample]:
    n = round(upto * TASK.control_hz)
    return _hist([(k / TASK.control_hz, x_fn(k / TASK.control_hz), angle_fn(k / TASK.control_hz)) for k in range(n + 1)])


def test_registered_and_spec() -> None:
    assert TASK.difficulty == "hard"
    assert TASK.version == 2
    assert TASK.time_limit == 14.0 and TASK.control_hz == 50
    assert TASK.action_range == (-3.0, 3.0)
    assert TASK.progress is not None


@pytest.mark.parametrize("salt", [None, ""], ids=["nominal", "heldout-randomized"])
def test_reference_passes_seeds(salt: str | None) -> None:
    seeds = range(N_SEEDS) if salt is None else range(1000, 1000 + N_SEEDS)
    with Pool(4) as p:
        res = p.map(_run_one, [(s, salt) for s in seeds])
    failed = [(s, why) for s, ok, why in res if not ok]
    assert not failed, failed
    if salt is not None:
        assert load_config(TASK) is not None


def test_zero_controller_fails(tmp_path: Path) -> None:
    ctl = tmp_path / "zero.py"
    ctl.write_text("def control(obs, t):\n    return [0.0]\n")
    report = evaluate(TASK, ctl, [0, 1, 2], tmp_path / "out", render=False)
    assert not report.passed and not any(s.passed for s in report.seeds)
    assert all(s.failure_reason == "not_upright" for s in report.seeds)
    assert report.score is not None and report.score < 0.05


def test_pure_balance_controller_cannot_swing_up(tmp_path: Path) -> None:
    ctl = tmp_path / "balance.py"
    ctl.write_text(
        "def control(obs, t):\n"
        "    return [2.2 * obs['cart_x'] + 4.0 * obs['cart_v'] + 37.0 * obs['pole_angle'] + 7.5 * obs['pole_vel']]\n"
    )
    report = evaluate(TASK, ctl, [0, 1, 2, 3], tmp_path / "out", render=False)
    assert not any(s.passed for s in report.seeds)


def test_single_max_push_does_not_swing_up(tmp_path: Path) -> None:
    ctl = tmp_path / "push.py"
    ctl.write_text("def control(obs, t):\n    return [3.0 if t < 0.5 else 0.0]\n")
    assert not evaluate(TASK, ctl, [0, 1], tmp_path / "out", render=False).passed


def test_determinism(tmp_path: Path) -> None:
    a = run_episode(TASK, TASK.reference_path, 7, False, tmp_path / "a", rand_salt="")
    b = run_episode(TASK, TASK.reference_path, 7, False, tmp_path / "b", rand_salt="")
    assert (a.passed, a.metrics, a.trajectory_sha256, a.randomization) == (b.passed, b.metrics, b.trajectory_sha256, b.randomization)
    c = run_episode(TASK, TASK.reference_path, 8, False, tmp_path / "c")
    assert a.trajectory_sha256 != c.trajectory_sha256


def test_reset_starts_hanging_at_rest() -> None:
    from robocoder.backend import MujocoBackend

    for seed in range(30):
        b = MujocoBackend(TASK)
        b.reset(seed)
        o = b.observe()
        assert o["cart_x"] == 0.0 and o["cart_v"] == 0.0 and o["pole_vel"] == 0.0
        off = math.pi - abs(o["pole_angle"])
        assert mod.START_OFFSET[0] - 1e-9 <= off <= mod.START_OFFSET[1] + 1e-9
        assert -math.pi < o["pole_angle"] <= math.pi


def test_observation_angle_is_wrapped() -> None:
    import mujoco
    import numpy as np

    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    data = mujoco.MjData(model)
    TASK.reset(model, data, np.random.default_rng(0))
    for raw in (0.0, 1.0, 3.5, -3.5, 7.0, -9.0, 2 * math.pi + 0.1):
        data.qpos[1] = raw
        assert -math.pi < TASK.observe(model, data)["pole_angle"] <= math.pi
    data.qpos[1] = 2 * math.pi + 0.1
    assert TASK.observe(model, data)["pole_angle"] == pytest.approx(0.1)


def test_noise_keys_are_real_obs_keys() -> None:
    from robocoder.backend import MujocoBackend

    b = MujocoBackend(TASK)
    b.reset(0)
    keys = set(b.observe())
    cfg = load_config(TASK)
    assert cfg is not None
    assert set(cfg.q_keys) | set(cfg.qd_keys) <= keys


# --- check() semantics ----------------------------------------------------------------------------------------


def test_check_running_before_the_end() -> None:
    v = mod.check(_ramp(lambda t: 0.0, upto=5.0))
    assert v.status == "running"


def test_check_passes_when_upright_for_final_window() -> None:
    v = mod.check(_ramp(lambda t: math.pi if t < 6.0 else 0.05))
    assert v.status == "passed" and v.reason is None


def test_check_hold_must_cover_whole_final_window() -> None:
    # upright from 11.02 s: the sample at 11.0 s is still inside the window and is down
    v = mod.check(_ramp(lambda t: 0.05 if t > 11.01 else math.pi))
    assert v.status == "failed" and v.reason == "not_upright"
    # upright from exactly 11.0 s passes
    assert mod.check(_ramp(lambda t: 0.05 if t >= 11.0 - 1e-9 else math.pi)).status == "passed"
    # a single bad sample inside the window fails
    assert mod.check(_ramp(lambda t: 0.5 if abs(t - 12.5) < 1e-6 else 0.0)).reason == "not_upright"


def test_check_angle_tolerance_boundary() -> None:
    assert mod.check(_ramp(lambda t: 0.199)).status == "passed"
    assert mod.check(_ramp(lambda t: 0.2)).reason == "not_upright"
    assert mod.check(_ramp(lambda t: -0.2)).reason == "not_upright"


def test_check_early_fall_before_window_is_allowed() -> None:
    v = mod.check(_ramp(lambda t: 0.0 if 3.0 < t < 5.0 or t >= 8.0 else math.pi))
    assert v.status == "passed"


def test_check_rail_violation_fails_immediately_and_even_after_recovery() -> None:
    h = _ramp(lambda t: 0.0, x_fn=lambda t: mod.RAIL_LIMIT if abs(t - 2.0) < 1e-6 else 0.0, upto=2.5)
    v = mod.check(h)
    assert v.status == "failed" and v.reason == "cart_out_of_range"
    # just inside the rail is fine
    assert mod.check(_ramp(lambda t: 0.0, x_fn=lambda t: mod.RAIL_LIMIT - 1e-3)).status == "passed"
    assert mod.check(_ramp(lambda t: 0.0, x_fn=lambda t: -mod.RAIL_LIMIT)).reason == "cart_out_of_range"
    # a rail violation outranks an otherwise upright final window
    full = _ramp(lambda t: 0.0, x_fn=lambda t: 0.9 if abs(t - 1.0) < 1e-6 else 0.0)
    assert mod.check(full).reason == "cart_out_of_range"


def test_check_nonrunning_at_last_sample() -> None:
    for angle in (0.0, math.pi):
        assert mod.check(_ramp(lambda t: angle)).status != "running"


# --- progress() -----------------------------------------------------------------------------------------------


def test_progress_bounds_and_empty() -> None:
    assert TASK.progress([]) == 0.0
    hanging = _ramp(lambda t: math.pi)
    assert TASK.progress(hanging) == pytest.approx(0.0, abs=1e-9)
    for h in (hanging, _ramp(lambda t: 0.0), _ramp(lambda t: 0.1 * math.sin(t))):
        s = TASK.progress(h)
        assert isinstance(s, float) and 0.0 <= s <= 0.99


def test_progress_monotone_in_history_length() -> None:
    full = _ramp(lambda t: (math.pi - min(t, 4.0) * (math.pi / 4.0)) if t < 8 else math.pi)  # swings up, then falls back at t=8
    scores = [TASK.progress(full[: k + 1]) for k in range(0, len(full), 10)]
    assert all(b >= a - 1e-12 for a, b in zip(scores, scores[1:]))
    assert scores[-1] > 0.9


def test_progress_ranks_stages() -> None:
    hanging = TASK.progress(_ramp(lambda t: math.pi))
    half_swing = TASK.progress(_ramp(lambda t: math.pi / 2))
    touched_top = TASK.progress(_ramp(lambda t: 0.0 if abs(t - 4.0) < 1e-6 else math.pi))
    held_short = TASK.progress(_ramp(lambda t: 0.0 if 4.0 <= t < 5.0 else math.pi))
    held_full = TASK.progress(_ramp(lambda t: 0.0 if t >= 4.0 else math.pi))
    assert hanging < half_swing < touched_top < held_short < held_full <= 0.99


def test_progress_ignores_samples_after_rail_violation() -> None:
    good = _ramp(lambda t: math.pi, upto=3.0)
    after = [Sample(3.02, {"cart_x": 2.0, "cart_v": 0.0, "pole_angle": 0.0, "pole_vel": 0.0})]
    before_only = TASK.progress(good)
    assert TASK.progress(good + after) == pytest.approx(before_only)
    later_up = good + after + _hist([(3.04, 0.0, 0.0)])
    assert TASK.progress(later_up) == pytest.approx(before_only)


def test_progress_is_pure() -> None:
    h = _ramp(lambda t: math.pi - t * 0.3, upto=5.0)
    snap = list(h)
    assert TASK.progress(h) == TASK.progress(h) and h == snap


def test_reference_scores_one(tmp_path: Path) -> None:
    r = evaluate(TASK, TASK.reference_path, [0, 1], tmp_path / "ref", render=False)
    assert r.passed and r.score == 1.0


# --- the brief states every number the grader uses ------------------------------------------------------------


def _numbers(text: str) -> list[float]:
    return [float(m) for m in re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?", text)]


def test_readme_states_every_grader_constant() -> None:
    text = TASK.readme_path.read_text()
    nums = _numbers(text.replace(",", ""))
    for name, value in {
        "RAIL_LIMIT": mod.RAIL_LIMIT,
        "ANGLE_TOL": mod.ANGLE_TOL,
        "HOLD_TIME": mod.HOLD_TIME,
        "DURATION": mod.DURATION,
        "FORCE_LIMIT": mod.FORCE_LIMIT,
        "window start": mod.DURATION - mod.HOLD_TIME,
        "start offset lo": mod.START_OFFSET[0],
        "start offset hi": mod.START_OFFSET[1],
        "control rate": TASK.control_hz,
    }.items():
        assert any(abs(n - value) < 1e-9 for n in nums), f"README does not state {name} = {value}"
    for key in ("cart_x", "cart_v", "pole_angle", "pole_vel"):
        assert f"`{key}`" in text
    assert "(-pi, pi]" in text and "wrapped" in text
    for phrase in ("0.8", "swing", "final 3 s"):
        assert phrase in text


def test_readme_physics_matches_scene() -> None:
    import mujoco

    text = TASK.readme_path.read_text()
    m = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    cart, pole = m.body_mass[1], m.body_mass[2]
    assert (cart, pole) == (1.0, pytest.approx(0.1))
    assert "Cart mass 1 kg, pole mass 0.1 kg, pole length 0.6 m" in text
    assert m.actuator_ctrlrange[0].tolist() == [-mod.FORCE_LIMIT, mod.FORCE_LIMIT]
    assert m.dof_damping.tolist() == [0.1, 0.001] and "0.1 N·s/m" in text and "0.001 N·m·s/rad" in text
    assert m.opt.timestep == 0.005 and abs(m.opt.gravity[2] + 9.81) < 1e-12
    rail = [g for g in range(m.ngeom) if m.geom(g).name == "rail"][0]
    assert m.geom_size[rail][0] == pytest.approx(mod.RAIL_LIMIT)  # drawn rail ends where the grader fails you


def test_audit_entries_present() -> None:
    kinds = {e["kind"] for e in load_entries("cartpole_swingup")}
    assert {"reference_variant", "near_miss", "exploit"} <= kinds


def test_brief_says_noise_is_added_after_wrapping() -> None:
    """#78: held-out noise is added to the already wrapped angle, so the observation can leave (-pi, pi] slightly."""
    readme = (Path(TASK.xml_path).parent / "README.md").read_text()
    assert "after wrapping" in readme
