import importlib.util
from dataclasses import replace
from pathlib import Path

import mujoco
import numpy as np
import pytest

from robocoder.episode import evaluate
from robocoder.heldout import DEFAULT_HELDOUT, VISIBLE_SEEDS
from robocoder.safety import task_safety_config
from robocoder.tasks import TASKS, get_task
from robocoder.tasks.so101_pick_place import task as pp
from robocoder.taskversion import task_hash

LEROBOT_ORDER = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
TASK = get_task("so101_pick_place")
HERE = Path(TASK.xml_path).parent
REF = TASK.reference_path


def run(tmp_path: Path, source: str, seeds=(0,)):
    path = tmp_path / "c.py"
    path.write_text(source)
    return evaluate(TASK, path, list(seeds), tmp_path / "out", render=False)


def ref_source(patch: str = "") -> str:
    return REF.read_text() + patch


def test_registered_and_shares_model_without_duplicating_meshes() -> None:
    assert "so101_pick_place" in TASKS
    assert not (HERE / "assets").exists() and not (HERE / "so101.xml").exists()
    for name in ("scene.xml", "NOTICE", "README.md", "safety.toml", "reference_controller.py"):
        assert (HERE / name).is_file(), name
    assert TASK.shared_dirs and Path(TASK.shared_dirs[0]).name == "so101_reach"


def test_model_loads_joint_order_and_obs() -> None:
    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    assert pp.JOINTS == LEROBOT_ORDER
    assert [model.joint(i).name for i in range(6)] == LEROBOT_ORDER and model.joint(6).name == "cube_free"
    assert [model.actuator(i).name for i in range(model.nu)] == LEROBOT_ORDER
    data = mujoco.MjData(model)
    TASK.reset(model, data, np.random.default_rng(0))
    obs = TASK.observe(model, data)
    assert list(obs["state"]) == [f"{n}.pos" for n in LEROBOT_ORDER]
    assert not any("jac" in k for k in obs)
    assert {"cube", "cube_quat", "cube_vel", "cube_contacts", "goal", "ee"} <= set(obs)
    assert obs["cube"][2] == pytest.approx(0.0125) and obs["cube_contacts"] == [0, 0, 0]


def test_cube_and_goal_vary_and_are_separated() -> None:
    cubes, goals = [], []
    for seed in range(20):
        model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
        data = mujoco.MjData(model)
        TASK.reset(model, data, np.random.default_rng(seed))
        o = TASK.observe(model, data)
        cubes.append(tuple(np.round(o["cube"], 3)))
        goals.append(tuple(np.round(o["goal"], 3)))
        assert np.hypot(*np.subtract(o["cube"][:2], o["goal"][:2])) > 0.1
    assert len(set(cubes)) == 20 and len(set(goals)) == 20


def test_safety_declared_and_position_mode() -> None:
    cfg = task_safety_config(TASK)
    assert cfg is not None and cfg.control == "position" and cfg.qd_max == pytest.approx(5.0)


def test_reference_kinematics_match_mujoco() -> None:
    spec = importlib.util.spec_from_file_location("ref", REF)
    ref = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ref)
    model = mujoco.MjModel.from_xml_path(str(TASK.xml_path))
    data = mujoco.MjData(model)
    rng = np.random.default_rng(0)
    for _ in range(5):
        q = rng.uniform(ref.LO, ref.HI)
        data.qpos[:6] = q
        mujoco.mj_forward(model, data)
        p, _ = ref.fk(q)
        assert np.allclose(p, data.site("gripperframe").xpos, atol=1e-6)


def test_reference_passes_visible_and_heldout_with_no_trips(tmp_path: Path) -> None:
    report = evaluate(TASK, REF, VISIBLE_SEEDS + DEFAULT_HELDOUT, tmp_path, render=False)
    assert report.passed, [(s.seed, s.message) for s in report.seeds if not s.passed]
    assert all(s.safety["trip_reason"] is None and s.safety["total_steps"] > 0 for s in report.seeds)
    assert all(s.metrics["lifted"] == 1.0 and s.metrics["grasped"] == 1.0 for s in report.seeds)


def test_zero_controller_fails_on_task_not_safety(tmp_path: Path) -> None:
    s = run(tmp_path, "def control(obs, t):\n    return [0.0] * 6\n").seeds[0]
    assert not s.passed and s.failure_reason == "timeout" and s.metrics["lifted"] == 0.0


def test_pushing_without_lifting_fails(tmp_path: Path) -> None:
    # Reference path, but the grasp phase never closes the gripper and the carry height is the table: the cube is
    # dragged/pushed and never lifted.
    src = ref_source("\nGRIPPER_CLOSED = GRIPPER_OPEN\nCARRY_Z = GRASP_Z\n")
    s = run(tmp_path, src).seeds[0]
    assert not s.passed and s.metrics["lifted"] == 0.0


def _sample(t, z, contacts, goal_d=0.0, vel=0.0):
    from robocoder.types import Sample
    obs = {"cube": [goal_d, 0.0, z], "goal": [0.0, 0.0, 0.0], "cube_vel": [vel, 0, 0], "cube_contacts": contacts}
    return Sample(t=t, obs=obs)


def test_not_lifted_needs_full_hold_in_zone() -> None:
    rest = lambda t: _sample(t, pp.CUBE_HALF, [0.0, 0.0, 0.0])
    far = _sample(0.0, pp.CUBE_HALF, [0.0, 0.0, 0.0], goal_d=0.2)
    short = pp.check([far, rest(14.98), rest(15.0)])
    assert short.reason == "timeout"
    long_ = pp.check([far] + [rest(14.5 + 0.02 * i) for i in range(26)])
    assert long_.reason == "not_lifted"


def test_lift_without_grasp_does_not_count() -> None:
    far = dict(goal_d=0.2)
    hist = [_sample(1.0, 0.05, [0.0, 0.0, 0.0], **far), _sample(2.0, 0.05, [1.0, 0.0, 0.0], **far)]
    assert pp.check(hist).metrics["lifted"] == 0.0
    assert pp.check(hist + [_sample(3.0, 0.05, [1.0, 1.0, 0.0], **far)]).metrics["lifted"] == 1.0
    assert pp.check([_sample(3.0, 0.05, [1.0, 1.0, 0.0])]).metrics["lifted"] == 0.0  # popped inside the zone


def test_drag_then_pop_fails(tmp_path: Path) -> None:
    # Slide the cube along the table into the goal, then only raise it once inside the zone (never lifted while carried).
    src = ref_source("\nCARRY_Z = 0.012\n_orig = control\ndef control(obs, t):\n"
                     "    global GRASP_Z\n    if _state.get('phase', 0) >= 5:\n        GRASP_Z = 0.041\n"
                     "    return _orig(obs, t)\n")
    s = run(tmp_path, src).seeds[0]
    assert not s.passed and s.metrics["lifted"] == 0.0, (s.failure_reason, s.metrics)


def test_shared_dirs_validated() -> None:
    with pytest.raises(ValueError):
        task_hash(replace(TASK, shared_dirs=(HERE / "nope",)))
    reach = Path(TASK.shared_dirs[0])
    with pytest.raises(ValueError):
        task_hash(replace(TASK, shared_dirs=(reach, reach)))


def test_carrying_without_release_fails(tmp_path: Path) -> None:
    src = ref_source("\nGRIPPER_OPEN_ORIG = GRIPPER_OPEN\n") + (
        "\n_orig = control\ndef control(obs, t):\n    a = _orig(obs, t)\n"
        "    if _state.get('phase', 0) >= 6:\n        a[5] = 5.0\n    return a\n"
    )
    s = run(tmp_path, src).seeds[0]
    assert not s.passed and s.failure_reason == "not_released" and s.metrics["lifted"] == 1.0


def test_jerky_controller_is_limited_or_tripped(tmp_path: Path) -> None:
    src = "def control(obs, t):\n    s = 100.0 if int(t * 50) // 5 % 2 == 0 else -100.0\n    return [s, -s, s, -s, s, 50]\n"
    s = run(tmp_path, src).seeds[0]
    assert not s.passed and s.safety["clamp_counts"].get("relative_target", 0) > 0
    assert s.failure_reason in ("safety_sustained_clamp", "safety_vel_limit")


def test_task_hash_covers_shared_model_and_meshes() -> None:
    h = task_hash(TASK)
    assert len(h) == 64
    assert task_hash(replace(TASK, shared_dirs=())) != h
