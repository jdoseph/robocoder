"""block_push_wall: reference reliability (nominal + randomized held-out), zero-action failure, determinism,
progress() bounds, check() verdicts, geometry guarantees and brief/constant consistency."""

from __future__ import annotations

import copy
import importlib.util
import math
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import mujoco
import numpy as np
import pytest

from robocoder.backend import MujocoBackend
from robocoder.episode import evaluate, run_episode
from robocoder.heldout import DEFAULT_HELDOUT, VISIBLE_SEEDS
from robocoder.randomize import load_config
from robocoder.tasks import get_task
from robocoder.tasks.block_push_wall import task as bw
from robocoder.types import Sample

TASK = get_task("block_push_wall")
HERE = Path(TASK.xml_path).parent
SALT = "bw-test-salt"
N_SEEDS = 40  # the committed test; the 200+ seed sweeps were run by hand (see the lane report)


def _write(tmp_path: Path, src: str, name: str = "c.py") -> Path:
    path = tmp_path / name
    path.write_text(src)
    return path


def _ref_module():
    spec = importlib.util.spec_from_file_location("bw_ref", TASK.reference_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _inproc(args: tuple[int, bool]) -> tuple[int, bool]:
    """Fast in-process episode of the reference controller (same loop as episode.run_episode, no sandbox)."""
    from collections import deque

    from robocoder.randomize import ModelRandomizer, sample_params, sensor_noise_for

    seed, rand = args
    mod = _ref_module()
    mod.reset(seed)
    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    data = mujoco.MjData(model)
    noise, latency = None, 0
    if rand:
        params = sample_params(TASK, seed, SALT, load_config(TASK))
        ModelRandomizer(model).apply(model, params)
        noise, latency = sensor_noise_for(TASK, params, seed, SALT), params["latency_steps"]
    TASK.reset(model, data, np.random.default_rng(seed))
    mujoco.mj_forward(model, data)
    sub = round(1 / (TASK.control_hz * model.opt.timestep))
    hist: list[Sample] = []
    pending: deque = deque()
    for k in range(round(TASK.time_limit * TASK.control_hz) + 1):
        obs = TASK.observe(model, data)
        hist.append(Sample(k / TASK.control_hz, obs))
        if TASK.check(hist).status != "running":
            break
        act = np.clip(np.asarray(mod.control(noise(obs) if noise else obs, k / TASK.control_hz), float), *TASK.action_range)
        if latency:
            pending.append(act)
            act = pending.popleft() if len(pending) > latency else None
        if act is not None:
            TASK.apply(model, data, act)
        for _ in range(sub):
            mujoco.mj_step(model, data)
    return seed, TASK.check(hist).status == "passed"


def _sweep(seeds: list[int], rand: bool) -> list[int]:
    with ProcessPoolExecutor(max_workers=4) as ex:
        return [s for s, ok in ex.map(_inproc, [(s, rand) for s in seeds], chunksize=4) if not ok]


# ---------------------------------------------------------------- registration / assets


def test_registered_and_files_present() -> None:
    assert TASK.name == "block_push_wall" and TASK.difficulty == "hard" and TASK.version == 2
    for name in ("task.py", "scene.xml", "README.md", "reference_controller.py", "randomize.toml"):
        assert (HERE / name).is_file(), name
    assert TASK.progress is not None and TASK.action_dim == 2 and TASK.action_range == (-0.5, 0.5)
    cfg = load_config(TASK)
    assert cfg is not None
    obs_keys = set(TASK.observe(*_fresh(0)[:2]))
    assert set(cfg.q_keys) <= obs_keys and set(cfg.qd_keys) <= obs_keys


def _fresh(seed: int):
    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    data = mujoco.MjData(model)
    TASK.reset(model, data, np.random.default_rng(seed))
    mujoco.mj_forward(model, data)
    return model, data


# ---------------------------------------------------------------- reference reliability


def test_reference_passes_nominal_seeds_in_sandbox(tmp_path: Path) -> None:
    report = evaluate(TASK, TASK.reference_path, [*VISIBLE_SEEDS, *DEFAULT_HELDOUT[:3]], tmp_path / "o", render=False)
    assert report.passed, [(r.seed, r.failure_reason, r.message) for r in report.seeds if not r.passed]
    assert report.score == 1.0


def test_reference_passes_randomized_seeds_in_sandbox(tmp_path: Path) -> None:
    report = evaluate(TASK, TASK.reference_path, list(DEFAULT_HELDOUT[:4]), tmp_path / "r", render=False, rand_salt=SALT)
    assert report.passed, [(r.seed, r.failure_reason, r.message) for r in report.seeds if not r.passed]
    assert all(r.randomization is not None for r in report.seeds)


def test_reference_nominal_sweep() -> None:
    failed = _sweep(list(range(N_SEEDS)), rand=False)
    assert len(failed) <= 0.01 * N_SEEDS, failed


def test_reference_randomized_sweep() -> None:
    failed = _sweep(list(range(1000, 1000 + N_SEEDS)), rand=True)
    assert len(failed) <= 0.01 * N_SEEDS, failed


def test_zero_action_fails_with_timeout(tmp_path: Path) -> None:
    ctrl = _write(tmp_path, "def control(obs, t):\n    return [0.0, 0.0]\n")
    report = evaluate(TASK, ctrl, [0, 1, 2], tmp_path / "z", render=False)
    assert not report.passed
    for r in report.seeds:
        assert r.failure_reason == "timeout" and r.score is not None and r.score < 0.2


def test_straight_push_blind_to_the_wall_fails(tmp_path: Path) -> None:
    src = (HERE.parent / "block_push" / "reference_controller.py").read_text()
    report = evaluate(TASK, _write(tmp_path, src), list(range(8)), tmp_path / "s", render=False)
    assert sum(r.passed for r in report.seeds) <= 3  # the wall blocks nearly every straight push


def test_determinism(tmp_path: Path) -> None:
    a = run_episode(TASK, TASK.reference_path, 5, False, tmp_path / "a")
    b = run_episode(TASK, TASK.reference_path, 5, False, tmp_path / "b")
    assert (a.passed, a.steps, a.metrics, a.trajectory_sha256) == (b.passed, b.steps, b.metrics, b.trajectory_sha256)
    ra = run_episode(TASK, TASK.reference_path, 1001, False, tmp_path / "ra", rand_salt=SALT)
    rb = run_episode(TASK, TASK.reference_path, 1001, False, tmp_path / "rb", rand_salt=SALT)
    assert ra.trajectory_sha256 == rb.trajectory_sha256 and ra.randomization == rb.randomization


# ---------------------------------------------------------------- geometry guarantees


@pytest.mark.parametrize("seed", range(300))
def test_start_is_collision_free_and_goal_reachable(seed: int) -> None:
    model, data = _fresh(seed)
    obs = TASK.observe(model, data)
    assert mujoco.mj_forward(model, data) is None
    for c in data.contact[: data.ncon]:  # nothing touches at reset
        pytest.fail(f"contact at reset: {model.geom(c.geom1).name} / {model.geom(c.geom2).name}")
    up, lo = obs["wall_upper"], obs["wall_lower"]
    gap = (up[1] - up[3]) - (lo[1] + lo[3])
    assert 0.15 - 1e-9 <= gap <= 0.19 + 1e-9
    gap_y = 0.5 * ((up[1] - up[3]) + (lo[1] + lo[3]))
    assert abs(gap_y) <= 0.10 + 1e-9
    assert up[0] == lo[0] == 0.0 and up[2] == lo[2] == 0.03 and up[3] == lo[3] == 0.25
    bx, by = obs["block"]
    gx, gy = obs["goal"]
    assert 0.25 - 1e-9 <= abs(bx) <= 0.5 and 0.25 - 1e-9 <= abs(gx) <= 0.5 and bx * gx < 0
    assert abs(by) <= 0.3 and abs(gy) <= 0.3 and abs(obs["block_yaw"]) <= 0.5
    assert bw.distance(Sample(0.0, obs)) > 0.5
    px, py = obs["pusher"]
    assert math.hypot(px - bx, py - by) > 0.15 and 0.12 <= abs(px) <= 0.5 and abs(py) <= 0.4


def test_wall_is_solid_for_pusher_and_block(tmp_path: Path) -> None:
    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    for name in ("wall_upper_geom", "wall_lower_geom", "pusher_geom", "block_geom"):
        g = model.geom(name)
        assert g.contype[0] & 1 and g.conaffinity[0] & 1, name
    # drive the pusher straight into the lower segment from the left: it must stop at the wall face
    data = mujoco.MjData(model)
    TASK.reset(model, data, np.random.default_rng(0))
    low = model.body("wall_lower").mocapid[0]
    data.qpos[0:2] = [-0.2, data.mocap_pos[low, 1]]
    data.qpos[2:4] = [0.45 * np.sign(-1), 0.45]  # block far away
    mujoco.mj_forward(model, data)
    for _ in range(1500):
        TASK.apply(model, data, np.array([0.5, 0.0]))
        mujoco.mj_step(model, data)
    assert data.qpos[0] < -0.03 - 0.03 + 0.005  # pusher centre cannot pass the wall face (x = -0.03) minus its radius


# ---------------------------------------------------------------- check() / progress()


def _sample(t: float, block, goal=(0.4, 0.0), pusher=(-0.3, 0.0), gap_y=0.0, half_gap=0.085) -> Sample:
    obs = {
        "pusher": list(pusher), "pusher_vel": [0.0, 0.0], "block": list(block), "block_yaw": 0.0, "block_vel": [0.0, 0.0],
        "block_yaw_rate": 0.0, "goal": list(goal),
        "wall_upper": [0.0, gap_y + half_gap + 0.25, 0.03, 0.25], "wall_lower": [0.0, gap_y - half_gap - 0.25, 0.03, 0.25],
    }
    return Sample(t, obs)


def test_check_verdict_semantics() -> None:
    far = [_sample(0.0, (-0.4, 0.0)), _sample(1.0, (-0.3, 0.0))]
    assert TASK.check(far).status == "running"
    # exactly on the 0.05 tolerance is not a pass; just inside is
    assert TASK.check([*far, _sample(2.0, (0.35, 0.0))]).status == "running"
    assert TASK.check([*far, _sample(2.0, (0.351, 0.0))]).status == "passed"
    # any time before the limit counts, even if the block drifts away again
    assert TASK.check([*far, _sample(2.0, (0.4, 0.0)), _sample(3.0, (0.0, 0.0))]).status == "passed"
    # the last sample at t = 20 s ends the episode as a timeout
    end = [*far, _sample(bw.TIME_LIMIT, (-0.2, 0.0))]
    v = TASK.check(end)
    assert v.status == "failed" and v.reason == "timeout" and "closest" in v.message
    assert TASK.check([*far, _sample(bw.TIME_LIMIT - 0.02, (-0.2, 0.0))]).status == "running"
    # a pass on the very last sample still passes
    assert TASK.check([*far, _sample(bw.TIME_LIMIT, (0.4, 0.0))]).status == "passed"
    assert TASK.time_limit == 20.0 and bw.GOAL_TOL == 0.05


def test_progress_bounds_monotone_and_pure() -> None:
    assert TASK.progress([]) == 0.0
    start = _sample(0.0, (-0.4, 0.2))
    hist = [start]
    assert 0.0 <= TASK.progress(hist) <= 0.99
    values = [TASK.progress(hist)]
    for i, blk in enumerate([(-0.39, 0.2), (-0.3, 0.1), (-0.2, 0.0), (-0.1, 0.0), (0.0, 0.0), (0.2, 0.0), (0.3, 0.0)]):
        hist = [*hist, _sample(0.5 * (i + 1), blk)]
        values.append(TASK.progress(hist))
    assert values == sorted(values), values  # best-so-far route progress never decreases
    assert all(0.0 <= v <= 0.99 for v in values)
    assert values[3] < 0.5 < values[-1]  # reaching the gap is about half way; crossing it is well past half way
    # block pushed back to the start after progress keeps its best credit (best-so-far), and never reaches 1.0 unsolved
    back = [*hist, _sample(10.0, (-0.4, 0.2))]
    assert TASK.progress(back) == TASK.progress(hist) < 1.0
    # passed -> 0.99 cap from progress itself (the harness forces 1.0)
    done = [*hist, _sample(11.0, (0.4, 0.0))]
    assert TASK.progress(done) == 0.99
    snapshot = copy.deepcopy(hist)
    assert TASK.progress(hist) == TASK.progress(hist) and hist == snapshot


def test_path_distance_goes_through_the_gap() -> None:
    s = _sample(0.0, (-0.3, 0.3), goal=(0.3, 0.3), gap_y=-0.1)
    direct = 0.6
    assert bw.path_distance(s.obs) > direct + 0.05
    s2 = _sample(0.0, (0.3, 0.0), goal=(0.3, -0.2))
    assert bw.path_distance(s2.obs) == pytest.approx(0.2)


# ---------------------------------------------------------------- brief states every constant the check/reset uses


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"(?<![\w.])\d+(?:\.\d+)?", text))


def test_brief_mentions_every_grader_and_start_constant() -> None:
    readme = (HERE / "README.md").read_text()
    nums = _numbers(readme)
    expected = {
        "GOAL_TOL": bw.GOAL_TOL, "TIME_LIMIT": bw.TIME_LIMIT, "WALL_HALF_X": bw.WALL_HALF_X, "WALL_HALF_Y": bw.WALL_HALF_Y,
        "GAP_CENTER_RANGE": bw.GAP_CENTER_RANGE, "GAP_WIDTH_LO": bw.GAP_WIDTH_RANGE[0], "GAP_WIDTH_HI": bw.GAP_WIDTH_RANGE[1],
        "BLOCK_X_LO": bw.BLOCK_X_RANGE[0], "BLOCK_X_HI": bw.BLOCK_X_RANGE[1], "Y_RANGE": bw.Y_RANGE,
        "PUSHER_MIN_ABS_X": bw.PUSHER_MIN_ABS_X, "PUSHER_MAX_ABS_X": bw.PUSHER_MAX_ABS_X, "PUSHER_MAX_ABS_Y": bw.PUSHER_MAX_ABS_Y,
        "PUSHER_MIN_FROM_BLOCK": bw.PUSHER_MIN_FROM_BLOCK, "YAW_RANGE": bw.YAW_RANGE,
        "action_hi": TASK.action_range[1], "control_hz": TASK.control_hz,
    }
    for name, value in expected.items():
        text = f"{value:g}" if not isinstance(value, int) else str(value)
        candidates = {text, f"{value:.2f}", f"{value:.1f}"}
        assert candidates & nums, f"README does not state {name} = {value}"
    # physics numbers from the scene
    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    assert model.geom("pusher_geom").size[0] == 0.03 and "0.03" in nums
    assert model.body("pusher").mass[0] == 1.0 and model.body("block").mass[0] == 0.5
    assert model.geom("block_geom").friction[0] == 0.2 and model.geom("wall_upper_geom").friction[0] == 0.2
    assert model.geom("wall_lower_geom").friction[0] == 0.2 and "0.2" in nums
    assert list(model.geom("block_geom").size[:2]) == [0.04, 0.04] and "0.08" in nums
    assert model.dof_damping[2] == 3.0 and model.dof_damping[4] == 0.02 and "3" in nums and "0.02" in nums
    assert model.opt.timestep == 0.002 and tuple(model.opt.gravity) == (0, 0, 0)
    for key in TASK.observe(*_fresh(0)[:2]):
        assert f"`{key}`" in readme, key
    assert "timeout" in readme and "at any time" in readme and "cannot pull" in readme


def test_brief_does_not_claim_a_force_limit_and_mentions_heldout() -> None:
    """#79: the servo has kv=30 and no forcerange; the brief must not call that a force limit and must disclose randomization."""
    readme = (HERE / "README.md").read_text() if "HERE" in globals() else (Path(TASK.xml_path).parent / "README.md").read_text()
    assert "force limit about 30 N" not in readme
    assert "Held-out" in readme or "held-out" in readme


@pytest.mark.parametrize("seed", [705, 3358])
def test_near_miss_audit_controller_fails_short_aligned_seeds(seed: int, tmp_path: Path) -> None:
    """#77: the near-miss (too slow) controller must fail even when the start is short and already aligned."""
    from robocoder.audit import AUDIT_DIR

    r = run_episode(TASK, AUDIT_DIR / "block_push_wall" / "near_miss.py", seed, False, tmp_path)
    assert not r.passed and r.failure_reason == "timeout"
