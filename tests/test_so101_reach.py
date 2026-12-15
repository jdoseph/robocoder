from pathlib import Path

import mujoco
import numpy as np
import pytest

from robocoder.episode import evaluate
from robocoder.heldout import DEFAULT_HELDOUT, VISIBLE_SEEDS
from robocoder.safety import task_safety_config
from robocoder.tasks import TASKS, get_task
from robocoder.tasks.so101_reach import task as so101
from robocoder.taskversion import task_hash

LEROBOT_ORDER = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
TASK = get_task("so101_reach")
HERE = Path(TASK.xml_path).parent


def run(tmp_path: Path, source: str, seeds=(0,)):
    path = tmp_path / "c.py"
    path.write_text(source)
    return evaluate(TASK, path, list(seeds), tmp_path / "out", render=False)


def test_registered_and_assets_present() -> None:
    assert "so101_reach" in TASKS and len(TASKS) >= 7
    assert TASK.action_dim == 6
    for name in ("scene.xml", "so101.xml", "LICENSE", "NOTICE", "README.md", "safety.toml", "reference_controller.py"):
        assert (HERE / name).is_file(), name
    assert len(list((HERE / "assets").glob("*.stl"))) == 18
    assert "526cc497b73413ecd990200b926be9357c6e6b26" in (HERE / "NOTICE").read_text()


def test_model_loads_and_joint_order_matches_lerobot() -> None:
    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    assert so101.JOINTS == LEROBOT_ORDER
    assert [model.joint(i).name for i in range(model.njnt)] == LEROBOT_ORDER
    assert [model.actuator(i).name for i in range(model.nu)] == LEROBOT_ORDER
    data = mujoco.MjData(model)
    TASK.reset(model, data, np.random.default_rng(0))
    obs = TASK.observe(model, data)
    assert list(obs["state"]) == [f"{n}.pos" for n in LEROBOT_ORDER]
    assert len(obs["q"]) == len(obs["q_rad"]) == len(obs["qd"]) == 6
    assert np.array(obs["ee_jac"]).reshape(3, 5).shape == (3, 5) and len(obs["ee_jac"]) == 15


def test_normalization_round_trips_and_endpoints() -> None:
    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    lo, hi = so101.joint_ranges(model)
    assert np.allclose(so101.to_normalized(lo, lo, hi), [-100, -100, -100, -100, -100, 0])
    assert np.allclose(so101.to_normalized(hi, lo, hi), 100)
    assert np.allclose(so101.to_normalized((lo + hi) / 2, lo, hi), [0, 0, 0, 0, 0, 50])
    rng = np.random.default_rng(1)
    for _ in range(20):
        rad = rng.uniform(lo, hi)
        assert np.allclose(so101.to_radians(so101.to_normalized(rad, lo, hi), lo, hi), rad)


def test_apply_converts_and_clips_to_actuator_range() -> None:
    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    data = mujoco.MjData(model)
    lo, hi = so101.joint_ranges(model)
    so101.apply(model, data, np.array([100, -100, 0, 0, 0, -50.0]))
    assert np.allclose(data.ctrl[:6], [hi[0], lo[1], (lo[2] + hi[2]) / 2, (lo[3] + hi[3]) / 2, (lo[4] + hi[4]) / 2, lo[5]])


def test_safety_declared_and_position_mode() -> None:
    cfg = task_safety_config(TASK)
    assert cfg is not None and cfg.control == "position"
    assert cfg.qd_max == pytest.approx(5.0) and len(cfg.q_min) == 6


def test_targets_reachable_and_vary_per_seed() -> None:
    goals = []
    for seed in range(10):
        model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
        data = mujoco.MjData(model)
        TASK.reset(model, data, np.random.default_rng(seed))
        goals.append(data.mocap_pos[0].copy())
        assert goals[-1][2] > 0.06 and np.linalg.norm(goals[-1][:2]) < 0.5
    assert len({tuple(np.round(g, 3)) for g in goals}) == 10


def test_reference_passes_visible_and_heldout_with_no_trips(tmp_path: Path) -> None:
    report = evaluate(TASK, TASK.reference_path, VISIBLE_SEEDS + DEFAULT_HELDOUT, tmp_path, render=False)
    assert report.passed, [s.message for s in report.seeds if not s.passed]
    assert all(s.safety["trip_reason"] is None and s.safety["total_steps"] > 0 for s in report.seeds)
    assert all(s.safety["clamped_steps"] == 0 for s in report.seeds)


def test_zero_controller_fails_on_task_not_safety(tmp_path: Path) -> None:
    s = run(tmp_path, "def control(obs, t):\n    return [0.0] * 6\n").seeds[0]
    assert not s.passed and s.failure_reason == "timeout"


def test_out_of_range_target_is_clamped(tmp_path: Path) -> None:
    s = run(tmp_path, "def control(obs, t):\n    return [1e6, -1e6, 0, 0, 0, -50]\n").seeds[0]
    assert s.safety["clamp_counts"].get("bounds", 0) > 0 and not s.passed


def test_jerky_controller_is_limited_or_tripped(tmp_path: Path) -> None:
    src = "def control(obs, t):\n    s = 100.0 if int(t * 50) // 5 % 2 == 0 else -100.0\n    return [s, -s, s, -s, s, 50]\n"
    s = run(tmp_path, src).seeds[0]
    assert not s.passed
    assert s.safety["clamp_counts"].get("relative_target", 0) > 0
    assert s.failure_reason in ("safety_sustained_clamp", "safety_vel_limit")


def test_nan_action_trips(tmp_path: Path) -> None:
    s = run(tmp_path, "def control(obs, t):\n    return [float('nan')] * 6\n").seeds[0]
    assert s.failure_reason == "safety_nonfinite"


def test_task_hash_covers_vendored_meshes() -> None:
    assert len(task_hash(TASK)) == 64


def _reset_info(seed: int):
    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    data = mujoco.MjData(model)
    TASK.reset(model, data, np.random.default_rng(seed))
    mujoco.mj_forward(model, data)
    return model, data, data.site(so101.EE_SITE).xpos.copy(), data.mocap_pos[0].copy()


KNOWN_BAD_START = [1562]  # start inside the 2 cm success radius
KNOWN_BAD_GOAL = [174, 3630]  # goal pose penetrates the floor


@pytest.mark.parametrize("seed", KNOWN_BAD_START + KNOWN_BAD_GOAL + list(range(300)))
def test_reset_enforces_min_start_distance(seed: int) -> None:
    _, _, ee, goal = _reset_info(seed)
    assert np.linalg.norm(ee - goal) >= so101.MIN_START_DISTANCE >= 0.08


@pytest.mark.parametrize("seed", KNOWN_BAD_GOAL + list(range(100)))
def test_goal_pose_is_contact_free(seed: int) -> None:
    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    data = mujoco.MjData(model)
    goal = so101.sample_goal(model, data, np.random.default_rng(seed))
    assert data.ncon == 0 and goal[2] > 0.06


def test_do_nothing_hold_controller_does_not_pass(tmp_path: Path) -> None:
    report = run(tmp_path, "def control(obs, t):\n    return obs['q']\n", seeds=KNOWN_BAD_START)
    assert not report.seeds[0].passed


def test_observe_is_consistent_with_current_qpos() -> None:
    model, data, _, _ = _reset_info(0)
    data.ctrl[:6] = data.qpos[:6] + 0.3
    for _ in range(40):
        mujoco.mj_step(model, data)  # leaves site_xpos one substep behind qpos
    obs = so101.observe(model, data)
    fresh = mujoco.MjData(model)
    fresh.qpos[:], fresh.qvel[:] = data.qpos, data.qvel
    mujoco.mj_forward(model, fresh)
    assert np.allclose(obs["ee"], fresh.site(so101.EE_SITE).xpos, atol=1e-9)
    jac = np.zeros((3, model.nv))
    mujoco.mj_jacSite(model, fresh, jac, None, model.site(so101.EE_SITE).id)
    assert np.allclose(obs["ee_vel"], jac @ fresh.qvel, atol=1e-9)


def test_task_hash_changes_with_mesh_and_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import robocoder.taskversion as tv

    import dataclasses
    import shutil

    # Work on a private copy: mutating the real asset races with other xdist workers loading the mesh
    # ("stl_decoder: ... wrong size", seen once on CI py3.12).
    copy = tmp_path / "so101_reach"
    shutil.copytree(HERE, copy, ignore=shutil.ignore_patterns("__pycache__"))
    task = dataclasses.replace(TASK, xml_path=copy / "scene.xml", reference_path=copy / "reference_controller.py")
    base = task_hash(task)
    assert base == task_hash(TASK)  # the copy hashes identically (hash uses relative names only)
    stl = copy / "assets" / "sts3215_03a_v1.stl"
    orig = stl.read_bytes()
    stl.write_bytes(orig + b"x")
    assert task_hash(task) != base
    stl.write_bytes(orig)
    assert task_hash(task) == base


def test_reference_passes_known_bad_seeds(tmp_path: Path) -> None:
    report = evaluate(TASK, TASK.reference_path, [72, 525, 556, 778, 985], tmp_path, render=False)
    assert report.passed, [(s.seed, s.message) for s in report.seeds if not s.passed]


def test_reference_passes_seed_sweep(tmp_path: Path) -> None:
    seeds = sorted(set(range(200)) | {72, 80, 525, 556, 778, 985, 1272, 1442, 1623, 1675, 1720, 1727, 1836, 1848})
    report = evaluate(TASK, TASK.reference_path, seeds, tmp_path, render=False)
    assert report.passed, [(s.seed, s.message) for s in report.seeds if not s.passed]
