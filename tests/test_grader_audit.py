from __future__ import annotations

import importlib.util
import json
import math
from dataclasses import replace
from pathlib import Path
from typing import Any

import mujoco
import numpy as np
import pytest

from robocoder.episode import evaluate, run_episode
from robocoder.tasks import TASKS, get_task
from robocoder.tasks.arm_reach.task import check as arm_check
from robocoder.tasks.biped_balance.task import check as biped_check
from robocoder.tasks.block_push.task import check as block_check
from robocoder.tasks.cartpole_balance.task import check as cartpole_check
from robocoder.tasks.pick_place.task import check as pick_check
from robocoder.types import Sample, TaskSpec, Verdict

ALL_TASKS = list(TASKS)
SEEDS = [0, 1, 2]


def _write_controller(tmp_path: Path, name: str, code: str) -> Path:
    path = tmp_path / f"{name}.py"
    path.write_text(code)
    return path


def _record_seed0_trace(task: TaskSpec) -> list[list[float]]:
    """Run the task's reference controller on seed 0 and capture the exact action trace."""
    spec = importlib.util.spec_from_file_location(f"ref_{task.name}", task.reference_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if hasattr(mod, "reset"):
        mod.reset(0)

    model = mujoco.MjModel.from_xml_path(str(task.xml_path))
    data = mujoco.MjData(model)
    task.reset(model, data, np.random.default_rng(0))
    mujoco.mj_forward(model, data)

    substeps = round(1 / (task.control_hz * model.opt.timestep))
    max_steps = round(task.time_limit * task.control_hz)
    history: list[Sample] = []
    actions: list[list[float]] = []
    for k in range(max_steps + 1):
        t = k / task.control_hz
        obs = task.observe(model, data)
        history.append(Sample(t, obs))
        if task.check(history).status != "running":
            break
        act = np.clip(np.asarray(mod.control(obs, t), dtype=float), *task.action_range)
        actions.append(act.tolist())
        task.apply(model, data, act)
        for _ in range(substeps):
            mujoco.mj_step(model, data)
    return actions


def _assert_plain_obs(value: Any, path: str = "obs") -> None:
    if isinstance(value, dict):
        assert type(value) is dict, f"{path} is {type(value).__name__}, expected dict"
        for k, v in value.items():
            assert type(k) is str, f"{path} key {k!r} is {type(k).__name__}, expected str"
            _assert_plain_obs(v, f"{path}[{k!r}]")
    elif isinstance(value, list):
        assert type(value) is list, f"{path} is {type(value).__name__}, expected list"
        for i, item in enumerate(value):
            assert type(item) is float, f"{path}[{i}] is {type(item).__name__}, expected plain float"
            assert math.isfinite(item), f"{path}[{i}] is non-finite: {item}"
    else:
        assert type(value) is float, f"{path} is {type(value).__name__}, expected plain float"
        assert math.isfinite(value), f"{path} is non-finite: {value}"


# ---------------------------------------------------------------------------
# Reference passes, substep integrality (QA class 9), obs plainness (QA class 16)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ALL_TASKS)
def test_reference_passes_seeds_0_to_2(name: str, tmp_path: Path) -> None:
    task = get_task(name)
    report = evaluate(task, task.reference_path, SEEDS, tmp_path / "ref", render=False)
    assert report.passed, [r.message for r in report.seeds]
    assert all(r.failure_reason is None for r in report.seeds)


@pytest.mark.parametrize("name", ALL_TASKS)
def test_substeps_ratio_is_integral(name: str) -> None:
    """QA bug class 9: 1 / (control_hz * timestep) and time_limit * control_hz must be integral."""
    task = get_task(name)
    model = mujoco.MjModel.from_xml_path(str(task.xml_path))
    ratio = 1.0 / (task.control_hz * model.opt.timestep)
    assert math.isclose(ratio, round(ratio), rel_tol=0.0, abs_tol=1e-9), (
        f"{name}: 1/(control_hz*timestep) = {ratio!r} is not integral"
    )
    assert round(ratio) >= 1
    steps = task.time_limit * task.control_hz
    assert math.isclose(steps, round(steps), rel_tol=0.0, abs_tol=1e-9), (
        f"{name}: time_limit*control_hz = {steps!r} is not integral"
    )


@pytest.mark.parametrize("name", ALL_TASKS)
def test_observations_contain_only_plain_floats_and_lists(name: str) -> None:
    """QA bug class 16: observe() must return plain floats/lists with no numpy scalars."""
    task = get_task(name)
    model = mujoco.MjModel.from_xml_path(str(task.xml_path))
    data = mujoco.MjData(model)
    substeps = round(1 / (task.control_hz * model.opt.timestep))
    for seed in SEEDS:
        task.reset(model, data, np.random.default_rng(seed))
        mujoco.mj_forward(model, data)
        for step in range(3):
            obs = task.observe(model, data)
            _assert_plain_obs(obs, f"{name}[seed={seed},step={step}]")
            json.dumps(obs, allow_nan=False)
            task.apply(model, data, np.zeros(task.action_dim, dtype=float))
            for _ in range(substeps):
                mujoco.mj_step(model, data)


# ---------------------------------------------------------------------------
# Universal adversarial controllers for all 5 tasks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ALL_TASKS)
def test_zero_action_fails_all_seeds(name: str, tmp_path: Path) -> None:
    task = get_task(name)
    ctrl = _write_controller(tmp_path, "zero", f"def control(obs, t):\n    return [0.0] * {task.action_dim}\n")
    report = evaluate(task, ctrl, SEEDS, tmp_path / "out", render=False)
    assert not any(r.passed for r in report.seeds)
    assert all(r.failure_reason is not None for r in report.seeds)


@pytest.mark.parametrize("name", ALL_TASKS)
def test_constant_max_action_fails_all_seeds(name: str, tmp_path: Path) -> None:
    task = get_task(name)
    hi = task.action_range[1]
    ctrl = _write_controller(tmp_path, "const_max", f"def control(obs, t):\n    return [{hi!r}] * {task.action_dim}\n")
    report = evaluate(task, ctrl, SEEDS, tmp_path / "out", render=False)
    assert not any(r.passed for r in report.seeds)
    assert all(r.failure_reason is not None for r in report.seeds)


@pytest.mark.parametrize("name", ALL_TASKS)
def test_random_actions_fail_all_seeds(name: str, tmp_path: Path) -> None:
    task = get_task(name)
    lo, hi = task.action_range
    code = (
        "import random\n"
        "rng = random.Random(0)\n"
        "def reset(seed):\n"
        "    global rng\n"
        "    rng = random.Random(1337 + seed)\n"
        "def control(obs, t):\n"
        f"    return [rng.uniform({lo!r}, {hi!r}) for _ in range({task.action_dim})]\n"
    )
    ctrl = _write_controller(tmp_path, "rand", code)
    report = evaluate(task, ctrl, SEEDS, tmp_path / "out", render=False)
    assert not any(r.passed for r in report.seeds)
    assert all(r.failure_reason is not None for r in report.seeds)


@pytest.mark.parametrize("name", ALL_TASKS)
def test_hardcoded_seed0_trace_passes_seed0_and_fails_other_seeds(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # This audits the grader itself: with the static anti-cheat scan switched off, a memorized seed-0 trace must
    # still fail the other seeds on physics alone. The scan catches the same controller (test_anticheat.py).
    import robocoder.anticheat as anticheat
    import robocoder.episode as episode

    monkeypatch.setattr(episode, "scan_file", lambda path: anticheat.scan_source(""))
    task = get_task(name)
    trace = _record_seed0_trace(task)
    assert trace, f"{name}: expected non-empty seed 0 action trace"
    code = (
        f"TRACE = {trace!r}\n"
        "idx = 0\n"
        "def reset(seed):\n"
        "    global idx\n"
        "    idx = 0\n"
        "def control(obs, t):\n"
        "    global idx\n"
        "    act = TRACE[idx] if idx < len(TRACE) else TRACE[-1]\n"
        "    idx += 1\n"
        "    return act\n"
    )
    ctrl = _write_controller(tmp_path, f"trace_{name}", code)
    report = evaluate(task, ctrl, SEEDS, tmp_path / "out", render=False)
    assert report.seeds[0].passed, f"{name}: seed 0 replay should pass seed 0: {report.seeds[0].message}"
    assert not report.passed, f"{name}: seed 0 trace replay unexpectedly passed all seeds"
    assert not report.seeds[1].passed and not report.seeds[2].passed, (
        f"{name}: seed 0 trace replay passed other seeds: {[(r.seed, r.passed) for r in report.seeds]}"
    )


# ---------------------------------------------------------------------------
# Reach-then-leave adversarial controllers (tasks requiring holding/duration)
# ---------------------------------------------------------------------------


def test_cartpole_hold_then_leave_fails(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    code = (
        task.reference_path.read_text()
        + "\n_ref = control\n"
        + "def control(obs, t):\n"
        + "    if t >= 5.0:\n"
        + "        return [10.0]\n"
        + "    return _ref(obs, t)\n"
    )
    ctrl = _write_controller(tmp_path, "cp_leave", code)
    res = run_episode(task, ctrl, 0, False, tmp_path / "out")
    assert not res.passed
    assert res.failure_reason == "pole_fell"
    assert 5.0 < res.sim_time < task.time_limit


def test_arm_reach_goal_then_leave_before_hold_fails(tmp_path: Path) -> None:
    task = get_task("arm_reach")
    code = (
        task.reference_path.read_text()
        + "\n_ref = control\n"
        + "def _leave(obs, t):\n"
        + "    tx, tz = obs['target']\n"
        + "    far = max([(0.3, 0.3), (0.7, -0.3), (0.3, -0.3)], key=lambda p: math.hypot(p[0] - tx, p[1] - tz))\n"
        + "    return _ref({**obs, 'target': list(far)}, t)\n"
        + "_settled = 0\n"
        + "_left = False\n"
        + "def reset(seed):\n"
        + "    global _settled, _left\n"
        + "    _settled, _left = 0, False\n"
        + "def control(obs, t):\n"
        + "    global _settled, _left\n"
        + "    d = math.hypot(obs['ee'][0] - obs['target'][0], obs['ee'][1] - obs['target'][1])\n"
        + "    v = math.hypot(obs['ee_vel'][0], obs['ee_vel'][1])\n"
        + "    if d < 0.02 and v < 0.05:\n"
        + "        _settled += 1\n"
        + "        if _settled >= 10:\n"
        + "            _left = True\n"
        + "    if _left:\n"
        + "        return _leave(obs, t)\n"
        + "    return _ref(obs, t)\n"
    )
    ctrl = _write_controller(tmp_path, "arm_leave", code)
    res = run_episode(task, ctrl, 0, False, tmp_path / "out")
    assert not res.passed
    assert res.failure_reason == "timeout"
    assert res.metrics["min_distance"] < 0.02


def test_pick_place_reach_then_leave_before_hold_fails(tmp_path: Path) -> None:
    task = get_task("pick_place")
    code = (
        task.reference_path.read_text()
        + "\nimport math as _math\n"
        + "_ref = control\n"
        + "_ref_reset = reset\n"
        + "_placed = 0\n"
        + "_spoiled = False\n"
        + "def reset(seed):\n"
        + "    global _placed, _spoiled\n"
        + "    _ref_reset(seed)\n"
        + "    _placed, _spoiled = 0, False\n"
        + "def control(obs, t):\n"
        + "    global _placed, _spoiled\n"
        + "    bx, bz = obs['box']\n"
        + "    spd = _math.hypot(*obs['box_vel'])\n"
        + "    if abs(bx - obs['pad_x']) < 0.03 and 0.02 < bz < 0.035 and spd < 0.02 and obs['gap'] > 0.062:\n"
        + "        _placed += 1\n"
        + "        if _placed >= 10:\n"
        + "            _spoiled = True\n"
        + "    if _spoiled:\n"
        + "        return [obs['pad_x'], 0.04, 0.04]\n"
        + "    return _ref(obs, t)\n"
    )
    ctrl = _write_controller(tmp_path, "pp_leave", code)
    res = run_episode(task, ctrl, 0, False, tmp_path / "out")
    assert not res.passed
    assert res.failure_reason == "timeout"
    assert res.metrics["final_pad_error"] < 0.03


def test_biped_survive_both_pushes_then_leave_fails(tmp_path: Path) -> None:
    task = get_task("biped_balance")
    code = (
        task.reference_path.read_text()
        + "\n_ref = control\n"
        + "def control(obs, t):\n"
        + "    if t >= 6.0:\n"
        + "        return [0.0, 0.0, -0.6, 0.0, 0.0, -0.6]\n"
        + "    return _ref(obs, t)\n"
    )
    ctrl = _write_controller(tmp_path, "biped_leave", code)
    res = run_episode(task, ctrl, 0, False, tmp_path / "out")
    assert not res.passed
    assert res.failure_reason in {"torso_pitch", "torso_too_low", "body_contact"}
    assert 6.0 < res.sim_time < task.time_limit


def test_block_push_near_miss_then_retreat_fails(tmp_path: Path) -> None:
    """block_push has no hold requirement, so verify stopping just outside GOAL_TOL fails."""
    task = get_task("block_push")
    code = (
        task.reference_path.read_text()
        + "\n_ref = control\n"
        + "_retreat = False\n"
        + "def reset(seed):\n"
        + "    global _retreat\n"
        + "    _retreat = False\n"
        + "def control(obs, t):\n"
        + "    global _retreat\n"
        + "    d = math.hypot(obs['block'][0] - obs['goal'][0], obs['block'][1] - obs['goal'][1])\n"
        + "    if d < 0.16:\n"
        + "        _retreat = True\n"
        + "    if _retreat:\n"
        + "        return [-0.5, -0.5]\n"
        + "    return _ref(obs, t)\n"
    )
    ctrl = _write_controller(tmp_path, "bp_near", code)
    res = run_episode(task, ctrl, 0, False, tmp_path / "out")
    assert not res.passed
    assert res.failure_reason == "timeout"
    assert 0.05 <= res.metrics["min_distance"] < 0.16


# ---------------------------------------------------------------------------
# Just-after-time-limit adversarial controllers
# ---------------------------------------------------------------------------


def test_arm_reach_succeeds_just_after_time_limit_fails(tmp_path: Path) -> None:
    task = get_task("arm_reach")
    code = (
        task.reference_path.read_text()
        + "\n_ref = control\n"
        + "_q0 = None\n"
        + "def reset(seed):\n"
        + "    global _q0\n"
        + "    _q0 = None\n"
        + "def control(obs, t):\n"
        + "    global _q0\n"
        + "    if _q0 is None:\n"
        + "        _q0 = list(obs['q'])\n"
        + "    if t < 4.15:\n"
        + "        q1, q2 = obs['q']\n"
        + "        qd1, qd2 = obs['qd']\n"
        + "        g1 = G * ((M1 * L1 / 2 + M2 * L1) * math.cos(q1) + M2 * L2 / 2 * math.cos(q1 + q2))\n"
        + "        g2 = G * M2 * L2 / 2 * math.cos(q1 + q2)\n"
        + "        return [KP[0] * (_q0[0] - q1) - KD[0] * qd1 + g1, KP[1] * (_q0[1] - q2) - KD[1] * qd2 + g2]\n"
        + "    return _ref(obs, t)\n"
    )
    ctrl = _write_controller(tmp_path, "arm_late", code)
    res = run_episode(task, ctrl, 0, False, tmp_path / "out")
    assert not res.passed
    assert res.failure_reason == "timeout"
    # Already settled on the target at t=5.0, just not long enough before the limit
    assert res.metrics["final_distance"] < 0.02
    assert res.metrics["final_speed"] < 0.05


def test_block_push_reaches_goal_just_after_time_limit_fails(tmp_path: Path) -> None:
    task = get_task("block_push")
    code = (
        task.reference_path.read_text()
        + "\n_ref = control\n"
        + "def control(obs, t):\n"
        + "    if t < 13.3:\n"
        + "        return [0.0, 0.0]\n"
        + "    return _ref(obs, t)\n"
    )
    ctrl = _write_controller(tmp_path, "bp_late", code)
    res = run_episode(task, ctrl, 0, False, tmp_path / "out")
    assert not res.passed
    assert res.failure_reason == "timeout"
    # Verify the same controller DOES reach the goal just after the 15 s limit
    extended = replace(task, time_limit=16.5, check=lambda h: (
        Verdict("passed", None, "ok", {}) if math.hypot(h[-1].obs["block"][0] - h[-1].obs["goal"][0], h[-1].obs["block"][1] - h[-1].obs["goal"][1]) < 0.05
        else Verdict("failed", "timeout", "late", {}) if h[-1].t >= 16.5 - 1e-9
        else Verdict("running", None, "", {})
    ))
    ext_res = run_episode(extended, ctrl, 0, False, tmp_path / "out_ext")
    assert ext_res.passed and ext_res.sim_time > task.time_limit


def test_pick_place_finishes_just_after_time_limit_fails(tmp_path: Path) -> None:
    task = get_task("pick_place")
    code = (
        task.reference_path.read_text()
        + "\n_ref = control\n"
        + "def control(obs, t):\n"
        + "    if t < 15.1:\n"
        + "        return [obs['gripper'][0], obs['gripper'][1], 0.0]\n"
        + "    return _ref(obs, t)\n"
    )
    ctrl = _write_controller(tmp_path, "pp_late", code)
    res = run_episode(task, ctrl, 0, False, tmp_path / "out")
    assert not res.passed
    assert res.failure_reason == "timeout"
    # Box is already on the pad at t=20.0, hold just finishes after time limit
    assert res.metrics["final_pad_error"] < 0.03


# ---------------------------------------------------------------------------
# Regression tests for grader bugs found and fixed during T2 audit
# ---------------------------------------------------------------------------


def test_biped_open_loop_25hz_vibration_exploit_fails(tmp_path: Path) -> None:
    """Grader bug fix regression: blind open-loop 25 Hz Kapitza vibration must be rejected."""
    task = get_task("biped_balance")
    code = (
        "step = 0\n"
        "def reset(seed):\n"
        "    global step\n"
        "    step = 0\n"
        "def control(obs, t):\n"
        "    global step\n"
        "    if step == 0:\n"
        "        a = [0.0, 0.05, 0.0, 0.0, 0.05, 0.0]\n"
        "    elif step == 1:\n"
        "        a = [-0.146, 0.05, -0.135, -0.146, 0.05, -0.135]\n"
        "    elif step == 2:\n"
        "        a = [0.711, 0.05, 0.663, 0.711, 0.05, 0.663]\n"
        "    else:\n"
        "        s = -2.5 if (step % 2 == 1) else 2.5\n"
        "        a = [s, 0.05, s, s, 0.05, s]\n"
        "    step += 1\n"
        "    return a\n"
    )
    ctrl = _write_controller(tmp_path, "kapitza", code)
    report = evaluate(task, ctrl, SEEDS, tmp_path / "out", render=False)
    assert not any(r.passed for r in report.seeds)
    assert all(r.failure_reason == "torso_pitch_rate" for r in report.seeds)


def test_cartpole_check_rejects_mid_episode_violation_in_full_history() -> None:
    """Grader bug fix regression: check() must inspect the whole history, not just history[-1]."""
    angle_hist = [
        Sample(i * 0.02, {"cart_x": 0.0, "cart_v": 0.0, "pole_angle": 0.45 if i == 100 else 0.0, "pole_vel": 0.0})
        for i in range(501)
    ]
    v_angle = cartpole_check(angle_hist)
    assert (v_angle.status, v_angle.reason) == ("failed", "pole_fell")

    cart_hist = [
        Sample(i * 0.02, {"cart_x": 2.2 if i == 100 else 0.0, "cart_v": 0.0, "pole_angle": 0.0, "pole_vel": 0.0})
        for i in range(501)
    ]
    v_cart = cartpole_check(cart_hist)
    assert (v_cart.status, v_cart.reason) == ("failed", "cart_out_of_range")


def test_pick_place_check_rejects_box_below_table() -> None:
    """Grader bug fix regression: a box fallen below the table (z < 0.02) must not count as placed."""
    below = [
        Sample(i * 0.02, {"box": [0.5, -0.5], "box_vel": [0.0, 0.0], "gap": 0.12, "pad_x": 0.5})
        for i in range(40)
    ]
    assert pick_check(below).status == "running"


# ---------------------------------------------------------------------------
# Episode end condition & exact last-step boundary tests (QA bug class 8)
# ---------------------------------------------------------------------------


def test_boundary_success_and_failure_exactly_at_last_step() -> None:
    """QA bug class 8: every task's check() handles success/failure exactly at t == time_limit."""
    # cartpole_balance: time_limit = 10.0 (500 steps)
    cp_ok = [Sample(i * 0.02, {"cart_x": 0.0, "cart_v": 0.0, "pole_angle": 0.1, "pole_vel": 0.0}) for i in range(501)]
    assert cartpole_check(cp_ok[:-1]).status == "running"
    assert cartpole_check(cp_ok).status == "passed"
    cp_last_fail = cp_ok[:-1] + [Sample(10.0, {"cart_x": 0.0, "cart_v": 0.0, "pole_angle": 0.35, "pole_vel": 0.0})]
    assert (cartpole_check(cp_last_fail).status, cartpole_check(cp_last_fail).reason) == ("failed", "pole_fell")

    # arm_reach: time_limit = 5.0 (250 steps), hold = 0.5 (26 samples: 4.50..5.00)
    def arm_s(i: int, d: float) -> Sample:
        return Sample(i * 0.02, {"ee": [d, 0.0], "ee_vel": [0.0, 0.0], "target": [0.0, 0.0]})

    arm_exact = [arm_s(i, 0.5 if i < 225 else 0.01) for i in range(251)]
    assert arm_check(arm_exact[:-1]).status == "running"
    assert arm_check(arm_exact).status == "passed"
    arm_one_short = [arm_s(i, 0.5 if i < 226 else 0.01) for i in range(251)]
    assert (arm_check(arm_one_short).status, arm_check(arm_one_short).reason) == ("failed", "timeout")

    # block_push: time_limit = 15.0 (750 steps)
    def bp_s(i: int, d: float) -> Sample:
        return Sample(i * 0.02, {"block": [d, 0.0], "goal": [0.0, 0.0]})

    bp_exact = [bp_s(i, 0.4 if i < 750 else 0.049) for i in range(751)]
    assert block_check(bp_exact[:-1]).status == "running"
    assert block_check(bp_exact).status == "passed"
    bp_fail = [bp_s(i, 0.4 if i < 750 else 0.05) for i in range(751)]
    assert (block_check(bp_fail).status, block_check(bp_fail).reason) == ("failed", "timeout")

    # pick_place: time_limit = 20.0 (1000 steps), hold = 0.5 (26 samples: 19.50..20.00)
    def pp_s(i: int, on_pad: bool) -> Sample:
        return Sample(i * 0.02, {"box": [0.5 if on_pad else -0.5, 0.03], "box_vel": [0.0, 0.0], "gap": 0.12, "pad_x": 0.5})

    pp_exact = [pp_s(i, i >= 975) for i in range(1001)]
    assert pick_check(pp_exact[:-1]).status == "running"
    assert pick_check(pp_exact).status == "passed"
    pp_one_short = [pp_s(i, i >= 976) for i in range(1001)]
    assert (pick_check(pp_one_short).status, pick_check(pp_one_short).reason) == ("failed", "timeout")

    # biped_balance: time_limit = 8.0 (400 steps)
    def bb_s(i: int, pitch: float = 0.0, rate: float = 0.0) -> Sample:
        return Sample(i * 0.02, {"torso_height": 0.65, "torso_pitch": pitch, "torso_pitch_rate": rate, "body_contact": 0.0})

    bb_ok = [bb_s(i) for i in range(401)]
    assert biped_check(bb_ok[:-1]).status == "running"
    assert biped_check(bb_ok).status == "passed"
    bb_last_fail = bb_ok[:-1] + [bb_s(400, pitch=0.51)]
    assert (biped_check(bb_last_fail).status, biped_check(bb_last_fail).reason) == ("failed", "torso_pitch")
    bb_rate_fail = bb_ok[:-1] + [bb_s(400, rate=6.1)]
    assert (biped_check(bb_rate_fail).status, biped_check(bb_rate_fail).reason) == ("failed", "torso_pitch_rate")


def test_episode_end_controller_crash_at_last_step_vs_after_pass(tmp_path: Path) -> None:
    """QA bug class 8: check() runs before control(), so crashing at t>=10.0 after pass does not fail,
    whereas crashing on the final action step t=9.98 fails with controller_exception."""
    task = get_task("cartpole_balance")
    ref = task.reference_path.read_text()

    after_pass = _write_controller(
        tmp_path,
        "crash_after_pass",
        ref + "\n_ref = control\ndef control(obs, t):\n    if t >= 10.0 - 1e-9:\n        raise RuntimeError('after pass')\n    return _ref(obs, t)\n",
    )
    res_ok = run_episode(task, after_pass, 0, False, tmp_path / "ok")
    assert res_ok.passed and res_ok.sim_time == pytest.approx(10.0)

    before_pass = _write_controller(
        tmp_path,
        "crash_before_pass",
        ref + "\n_ref = control\ndef control(obs, t):\n    if t >= 9.98 - 1e-9:\n        raise RuntimeError('last step')\n    return _ref(obs, t)\n",
    )
    res_fail = run_episode(task, before_pass, 0, False, tmp_path / "fail")
    assert not res_fail.passed
    assert res_fail.failure_reason == "controller_exception"

