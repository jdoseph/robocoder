"""Per-task partial credit tests: presence, version bump, reference/zero bounds,
monotonicity across degraded controllers, and anti-loophole guarantees."""

from __future__ import annotations

import copy
import math
from pathlib import Path

import pytest

from robocoder.episode import evaluate
from robocoder.tasks import TASKS, get_task
from robocoder.types import Sample, TaskSpec

REPO_ROOT = Path(__file__).resolve().parent.parent

# Expected TaskSpec.version: domain randomization bumped each task once (28b8152), progress() bumped it again.
EXPECTED_VERSIONS: dict[str, int] = {
    "arm_reach": 3,
    "biped_balance": 4,
    "block_push": 3,
    "cartpole_balance": 4,
    "pick_place": 4,
    "so101_pick_place": 4,
    "so101_reach": 4,
}

# TaskSpec.version at the domain-randomization commit 28b8152, pinned here because
# CI's actions/checkout is a shallow clone without that history (#28).
BASE_VERSIONS_28B8152: dict[str, int] = {
    "arm_reach": 2,
    "biped_balance": 3,
    "block_push": 2,
    "cartpole_balance": 3,
    "pick_place": 3,
    "so101_pick_place": 3,
    "so101_reach": 3,
}

ALL_TASK_NAMES = sorted(TASKS.keys())
# the version-bump history and the hand-built quality ladders only exist for the original seven; the ladder tasks
# (cartpole_swingup, block_push_wall, acrobot_swingup) test their own progress() in tests/test_<task>.py.
LEGACY_TASK_NAMES = sorted(EXPECTED_VERSIONS)


def _write_controller(path: Path, source: str) -> Path:
    path.write_text(source)
    return path


def _zero_controller(tmp_path: Path, task: TaskSpec) -> Path:
    return _write_controller(
        tmp_path / f"zero_{task.name}.py",
        f"def control(obs, t):\n    return {[0.0] * task.action_dim!r}\n",
    )


def _mean_score(scores: list[float | None]) -> float:
    vals = [s for s in scores if s is not None]
    assert len(vals) == len(scores) and vals
    return sum(vals) / len(vals)


# ---------------------------------------------------------------------------
# 1. Presence, version bumps, purity, and reference/zero bounds (every task)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("task_name", ALL_TASK_NAMES)
def test_task_defines_progress(task_name: str) -> None:
    task = get_task(task_name)
    assert task.progress is not None and callable(task.progress)
    assert task.version >= 1


@pytest.mark.parametrize("task_name", LEGACY_TASK_NAMES)
def test_task_defines_progress_and_bumps_version(task_name: str) -> None:
    task = get_task(task_name)
    assert task.progress is not None and callable(task.progress)
    assert task_name in EXPECTED_VERSIONS
    assert task.version == EXPECTED_VERSIONS[task_name]

    # Confirm the bumped version is strictly +1 over the domain-randomization base commit.
    assert task.version == BASE_VERSIONS_28B8152[task_name] + 1


@pytest.mark.parametrize("task_name", ALL_TASK_NAMES)
def test_progress_empty_history_and_determinism(task_name: str) -> None:
    task = get_task(task_name)
    assert task.progress is not None
    assert task.progress([]) == 0.0

    # Single initial observation from the real task backend: pure, finite, bounded.
    from robocoder.backend import MujocoBackend

    backend = MujocoBackend(task)
    backend.reset(0)
    history = [Sample(0.0, backend.observe())]
    snapshot = copy.deepcopy(history)
    s1 = task.progress(history)
    s2 = task.progress(history)
    assert isinstance(s1, float) and math.isfinite(s1)
    assert 0.0 <= s1 <= 0.99
    assert s1 == s2
    assert history == snapshot


def test_pick_place_stage_docstrings() -> None:
    for name in ("pick_place", "so101_pick_place"):
        doc = (get_task(name).progress.__doc__ or "").lower()
        for stage in ("approach", "grasp", "lift", "carry", "place", "release"):
            assert stage in doc, f"{name}.progress docstring missing stage {stage!r}"


@pytest.mark.parametrize("task_name", ALL_TASK_NAMES)
def test_reference_scores_one_and_zero_scores_below_one(task_name: str, tmp_path: Path) -> None:
    task = get_task(task_name)
    seeds = [0, 1, 2]

    ref_report = evaluate(task, task.reference_path, seeds, tmp_path / "ref", render=False)
    assert ref_report.passed is True
    assert ref_report.score == 1.0
    for r in ref_report.seeds:
        assert r.passed is True
        assert r.score == 1.0

    zero_ctrl = _zero_controller(tmp_path, task)
    zero_report = evaluate(task, zero_ctrl, seeds, tmp_path / "zero", render=False)
    assert zero_report.passed is False
    assert zero_report.score is not None and 0.0 <= zero_report.score <= 0.99
    for r in zero_report.seeds:
        assert r.passed is False
        assert r.score is not None
        assert 0.0 <= r.score <= 0.99
        assert r.score < 1.0


# ---------------------------------------------------------------------------
# 2. Monotonicity across 3 quality levels for every registered task
# ---------------------------------------------------------------------------


def _build_monotonic_controllers(task: TaskSpec, tmp_path: Path) -> list[Path]:
    """Return 3 controllers of strictly increasing quality [low, mid, high=ref]."""
    ref_src = task.reference_path.read_text()

    if task.name == "arm_reach":
        low = _zero_controller(tmp_path, task)
        # Mid: aims 60% of the way from start ee to target and settles there (never passes).
        mid_src = ref_src + """
_start_ee = None
_orig_control = control

def reset(seed):
    global _start_ee
    _start_ee = None

def control(obs, t):
    global _start_ee
    if _start_ee is None:
        _start_ee = list(obs["ee"])
    tx, tz = obs["target"]
    sx, sz = _start_ee
    mid_obs = dict(obs)
    mid_obs["target"] = [sx + 0.6 * (tx - sx), sz + 0.6 * (tz - sz)]
    return _orig_control(mid_obs, t)
"""
        mid = _write_controller(tmp_path / "arm_reach_mid.py", mid_src)
        return [low, mid, task.reference_path]

    if task.name == "so101_reach":
        # Low: hold initial pose (no progress toward target).
        low = _write_controller(
            tmp_path / "so101_reach_low.py",
            """
_q0 = None
def reset(seed):
    global _q0
    _q0 = None
def control(obs, t):
    global _q0
    if _q0 is None:
        _q0 = list(obs["q"])
    return list(_q0)
""",
        )
        # Mid: run reference for 0.45 s, then freeze at that pose (partial reach, settled).
        mid_src = ref_src + """
_orig_control = control
_hold = None

def reset(seed):
    global _hold
    _hold = None

def control(obs, t):
    global _hold
    if t < 0.45:
        return _orig_control(obs, t)
    if _hold is None:
        _hold = list(obs["q"])
    return list(_hold)
"""
        mid = _write_controller(tmp_path / "so101_reach_mid.py", mid_src)
        return [low, mid, task.reference_path]

    if task.name == "cartpole_balance":
        low = _zero_controller(tmp_path, task)
        # Mid: balance with reference until t=3.5 s, then zero torque so it falls around t~4 s.
        mid_src = ref_src + """
_orig_control = control
def control(obs, t):
    return _orig_control(obs, t) if t < 3.5 else [0.0]
"""
        mid = _write_controller(tmp_path / "cartpole_mid.py", mid_src)
        return [low, mid, task.reference_path]

    if task.name == "biped_balance":
        low = _zero_controller(tmp_path, task)
        # Mid: survive the first push (t=2 s), then zero feedback at t=2.5 s so the second push (t=5 s) topples it.
        mid_src = ref_src + """
_orig_control = control
def control(obs, t):
    return _orig_control(obs, t) if t < 2.5 else [0.0] * 6
"""
        mid = _write_controller(tmp_path / "biped_mid.py", mid_src)
        return [low, mid, task.reference_path]

    if task.name == "block_push":
        low = _zero_controller(tmp_path, task)
        # Mid: push with reference for 1.4 s (moves block partway toward goal), then stop.
        mid_src = ref_src + """
_orig_control = control
def control(obs, t):
    return _orig_control(obs, t) if t < 1.4 else [0.0, 0.0]
"""
        mid = _write_controller(tmp_path / "block_push_mid.py", mid_src)
        return [low, mid, task.reference_path]

    if task.name == "pick_place":
        low = _zero_controller(tmp_path, task)
        # Mid: run reference until lifted & partway through carry (t=3.0 s), then hold box in place.
        mid_src = ref_src + """
_orig_control = control
_orig_reset = reset
_frozen = None

def reset(seed):
    global _frozen
    _frozen = None
    _orig_reset(seed)

def control(obs, t):
    global _frozen
    if t < 3.0:
        act = _orig_control(obs, t)
        _frozen = list(act)
        return act
    return list(_frozen)
"""
        mid = _write_controller(tmp_path / "pick_place_mid.py", mid_src)
        return [low, mid, task.reference_path]

    if task.name == "so101_pick_place":
        # Low: hold initial pose (no progress toward cube).
        low = _write_controller(
            tmp_path / "so101_pp_low.py",
            """
_q0 = None
def reset(seed):
    global _q0
    _q0 = None
def control(obs, t):
    global _q0
    if _q0 is None:
        _q0 = list(obs["q"])
    return list(_q0)
""",
        )
        # Mid: run reference until cube is grasped and lifted (t=3.2 s), then hold pose with gripper closed.
        mid_src = ref_src + """
_orig_control = control
_frozen = None

def reset(seed):
    global _frozen
    _frozen = None

def control(obs, t):
    global _frozen
    if t < 3.2:
        act = _orig_control(obs, t)
        _frozen = list(act)
        return act
    return list(_frozen)
"""
        mid = _write_controller(tmp_path / "so101_pp_mid.py", mid_src)
        return [low, mid, task.reference_path]

    raise AssertionError(f"unhandled task {task.name}")


@pytest.mark.parametrize("task_name", LEGACY_TASK_NAMES)
def test_monotonicity_across_quality_levels(task_name: str, tmp_path: Path) -> None:
    task = get_task(task_name)
    seeds = [0, 1]
    controllers = _build_monotonic_controllers(task, tmp_path)
    means: list[float] = []
    for idx, ctrl in enumerate(controllers):
        rep = evaluate(task, ctrl, seeds, tmp_path / f"level_{idx}", render=False)
        for r in rep.seeds:
            assert r.score is not None
            if r.passed:
                assert r.score == 1.0
            else:
                assert 0.0 <= r.score <= 0.99
        means.append(_mean_score([r.score for r in rep.seeds]))

    for earlier, later in zip(means, means[1:]):
        assert earlier <= later, f"{task_name} scores not non-decreasing: {means}"
    assert means[0] < means[-1], f"{task_name} endpoints not strictly separated: {means}"
    assert means[0] < means[1] < means[2], f"{task_name} expected strict separation across levels: {means}"


# ---------------------------------------------------------------------------
# 3. Anti-loophole tests (real episodes + targeted synthetic histories)
# ---------------------------------------------------------------------------


def test_arm_reach_sweep_through_does_not_outscore_stop_near(tmp_path: Path) -> None:
    task = get_task("arm_reach")
    ref_src = task.reference_path.read_text()

    # Controller A: aims at target until it brushes inside 0.025 m, then drives to the far opposite side.
    sweep_src = ref_src + """
_orig_control = control
_swept = False

def reset(seed):
    global _swept
    _swept = False

def control(obs, t):
    global _swept
    ee = obs["ee"]
    tgt = obs["target"]
    if not _swept and math.hypot(ee[0] - tgt[0], ee[1] - tgt[1]) < 0.025:
        _swept = True
    if _swept:
        far_obs = dict(obs)
        # Drive to a reachable point far away from the target.
        far_obs["target"] = [0.4, -0.5] if tgt[1] >= 0 else [0.4, 0.5]
        return _orig_control(far_obs, t)
    return _orig_control(obs, t)
"""
    # Controller B: smoothly approaches and stops 0.035 m short of the target (fails check, but settles close).
    near_src = ref_src + """
_orig_control = control
_start_ee = None

def reset(seed):
    global _start_ee
    _start_ee = None

def control(obs, t):
    global _start_ee
    if _start_ee is None:
        _start_ee = list(obs["ee"])
    tx, tz = obs["target"]
    sx, sz = _start_ee
    dx, dz = sx - tx, sz - tz
    d = max(math.hypot(dx, dz), 1e-6)
    near_obs = dict(obs)
    near_obs["target"] = [tx + 0.035 * dx / d, tz + 0.035 * dz / d]
    return _orig_control(near_obs, t)
"""
    sweep_ctrl = _write_controller(tmp_path / "sweep.py", sweep_src)
    near_ctrl = _write_controller(tmp_path / "near.py", near_src)

    seeds = [0, 1]
    sweep_rep = evaluate(task, sweep_ctrl, seeds, tmp_path / "sweep_out", render=False)
    near_rep = evaluate(task, near_ctrl, seeds, tmp_path / "near_out", render=False)

    for r_sweep, r_near in zip(sweep_rep.seeds, near_rep.seeds):
        assert not r_sweep.passed and not r_near.passed
        assert r_sweep.metrics["min_distance"] < 0.025  # confirmed it actually swept through the target
        assert r_sweep.score is not None and r_near.score is not None
        assert 0.0 <= r_sweep.score <= 0.99
        assert 0.0 <= r_near.score <= 0.99
        assert r_sweep.score < r_near.score

    # Synthetic check: flying through the target at high speed ON THE FINAL SAMPLE scores below stopping near it.
    assert task.progress is not None
    start = Sample(0.0, {"ee": [0.0, 0.0], "ee_vel": [0.0, 0.0], "target": [0.5, 0.0]})
    fly_final = [start, Sample(5.0, {"ee": [0.495, 0.0], "ee_vel": [1.2, 0.0], "target": [0.5, 0.0]})]
    stop_near = [start, Sample(5.0, {"ee": [0.46, 0.0], "ee_vel": [0.0, 0.0], "target": [0.5, 0.0]})]
    assert task.progress(fly_final) < task.progress(stop_near)


def test_pick_place_drop_scores_below_hold_through_carry(tmp_path: Path) -> None:
    task = get_task("pick_place")
    ref_src = task.reference_path.read_text()

    # Controller A: grasps, lifts, carries halfway across, then OPENS gripper to drop the box.
    drop_src = ref_src + """
_orig_control = control
_orig_reset = reset
_frozen = None

def reset(seed):
    global _frozen
    _frozen = None
    _orig_reset(seed)

def control(obs, t):
    global _frozen
    if t < 3.2:
        act = _orig_control(obs, t)
        _frozen = list(act)
        return act
    return [_frozen[0], _frozen[1], 0.0]  # open fingers -> drops box
"""
    # Controller B: runs the exact same trajectory until t=3.2 s, then keeps holding the box in mid-carry.
    hold_src = ref_src + """
_orig_control = control
_orig_reset = reset
_frozen = None

def reset(seed):
    global _frozen
    _frozen = None
    _orig_reset(seed)

def control(obs, t):
    global _frozen
    if t < 3.2:
        act = _orig_control(obs, t)
        _frozen = list(act)
        return act
    return list(_frozen)
"""
    drop_ctrl = _write_controller(tmp_path / "drop.py", drop_src)
    hold_ctrl = _write_controller(tmp_path / "hold.py", hold_src)

    seeds = [0, 1]
    drop_rep = evaluate(task, drop_ctrl, seeds, tmp_path / "drop_out", render=False)
    hold_rep = evaluate(task, hold_ctrl, seeds, tmp_path / "hold_out", render=False)

    for r_drop, r_hold in zip(drop_rep.seeds, hold_rep.seeds):
        assert not r_drop.passed and not r_hold.passed
        assert r_drop.score is not None and r_hold.score is not None
        assert 0.0 <= r_drop.score <= 0.99
        assert 0.0 <= r_hold.score <= 0.99
        assert r_drop.score < r_hold.score


def test_pick_place_and_so101_knocked_without_grasp_earns_no_place_credit() -> None:
    # pick_place: box mysteriously lands on the pad without ever being grasped or lifted -> stage 0 only (< 1/6).
    pp = get_task("pick_place")
    assert pp.progress is not None
    pp_knock = [
        Sample(0.0, {"gripper": [-0.1, 0.3], "gap": 0.13, "box": [-0.5, 0.03], "box_vel": [0.0, 0.0], "pad_x": 0.5}),
        Sample(5.0, {"gripper": [0.1, 0.3], "gap": 0.13, "box": [0.5, 0.03], "box_vel": [0.0, 0.0], "pad_x": 0.5}),
    ]
    assert pp.progress(pp_knock) < 1.0 / 6.0

    # so101_pick_place: cube pushed into goal zone without grasping/lifting -> stage 0 only (< 1/6).
    so = get_task("so101_pick_place")
    assert so.progress is not None
    so_push = [
        Sample(0.0, {"ee": [0.1, 0.0, 0.15], "cube": [0.2, -0.1, 0.0125], "cube_vel": [0.0, 0.0, 0.0], "cube_contacts": [0.0, 0.0, 0.0], "goal": [0.2, 0.1, 0.001]}),
        Sample(5.0, {"ee": [0.2, 0.0, 0.10], "cube": [0.2, 0.1, 0.0125], "cube_vel": [0.0, 0.0, 0.0], "cube_contacts": [0.0, 0.0, 0.0], "goal": [0.2, 0.1, 0.001]}),
    ]
    assert so.progress(so_push) < 1.0 / 6.0

    # so101_pick_place: dropped cube loses grasp/lift/carry credit compared to holding it in carry.
    so_drop = [
        Sample(0.0, {"ee": [0.1, 0.0, 0.15], "cube": [0.2, -0.1, 0.0125], "cube_vel": [0.0, 0.0, 0.0], "cube_contacts": [0.0, 0.0, 0.0], "goal": [0.2, 0.1, 0.001]}),
        Sample(2.0, {"ee": [0.2, -0.1, 0.05], "cube": [0.2, -0.1, 0.05], "cube_vel": [0.0, 0.0, 0.0], "cube_contacts": [4.0, 4.0, 0.0], "goal": [0.2, 0.1, 0.001]}),
        Sample(3.0, {"ee": [0.2, 0.0, 0.05], "cube": [0.2, 0.0, 0.05], "cube_vel": [0.0, 0.0, 0.0], "cube_contacts": [4.0, 4.0, 0.0], "goal": [0.2, 0.1, 0.001]}),
        Sample(5.0, {"ee": [0.2, 0.0, 0.05], "cube": [0.2, 0.0, 0.0125], "cube_vel": [0.0, 0.0, 0.0], "cube_contacts": [0.0, 0.0, 0.0], "goal": [0.2, 0.1, 0.001]}),
    ]
    so_hold = so_drop[:3]
    assert so.progress(so_drop) < so.progress(so_hold)


def test_balance_and_block_push_no_transient_loopholes() -> None:
    # cartpole_balance: failing at t=2.0 then recovering in synthetic history still scores 2.0/10.0.
    cp = get_task("cartpole_balance")
    assert cp.progress is not None
    cp_hist = [
        Sample(0.0, {"cart_x": 0.0, "pole_angle": 0.1}),
        Sample(2.0, {"cart_x": 0.0, "pole_angle": 0.40}),  # failure
        Sample(10.0, {"cart_x": 0.0, "pole_angle": 0.0}),
    ]
    assert cp.progress(cp_hist) == pytest.approx(0.2, abs=1e-6)

    # biped_balance: failing at t=2.0 then recovering in synthetic history still scores 2.0/8.0.
    bp = get_task("biped_balance")
    assert bp.progress is not None
    bp_hist = [
        Sample(0.0, {"body_contact": 0.0, "torso_height": 0.65, "torso_pitch": 0.0, "torso_pitch_rate": 0.0}),
        Sample(2.0, {"body_contact": 1.0, "torso_height": 0.65, "torso_pitch": 0.0, "torso_pitch_rate": 0.0}),
        Sample(8.0, {"body_contact": 0.0, "torso_height": 0.65, "torso_pitch": 0.0, "torso_pitch_rate": 0.0}),
    ]
    assert bp.progress(bp_hist) == pytest.approx(0.25, abs=1e-6)

    # block_push: brushing near the goal mid-episode and ending far away scores below ending closer.
    blk = get_task("block_push")
    assert blk.progress is not None
    s0 = Sample(0.0, {"pusher": [-0.3, 0.0], "block": [0.0, 0.0], "goal": [0.5, 0.0]})
    transient = [
        s0,
        Sample(2.0, {"pusher": [0.35, 0.0], "block": [0.44, 0.0], "goal": [0.5, 0.0]}),
        Sample(15.0, {"pusher": [-0.3, 0.0], "block": [-0.1, 0.0], "goal": [0.5, 0.0]}),
    ]
    settled = [
        s0,
        Sample(15.0, {"pusher": [0.22, 0.0], "block": [0.30, 0.0], "goal": [0.5, 0.0]}),
    ]
    assert blk.progress(transient) < blk.progress(settled)
