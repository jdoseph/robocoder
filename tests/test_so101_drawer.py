"""Tests and grader audit for the so101_drawer task."""

from __future__ import annotations

import importlib.util
import math
import shlex
from dataclasses import replace
from pathlib import Path

import mujoco
import numpy as np
import pytest

import robocoder.sandbox as sandbox
from robocoder.agents.agy import agy_binds
from robocoder.agents.base import run_cli_ex
from robocoder.agents.claude import claude_binds
from robocoder.audit import AUDIT_DIR, run_audit
from robocoder.episode import evaluate
from robocoder.heldout import DEFAULT_HELDOUT, VISIBLE_SEEDS, heldout_report, resolve_heldout_config
from robocoder.loop import prepare_workdir
from robocoder.randomize import is_nominal, load_config
from robocoder.replay import replay_report
from robocoder.safety import task_safety_config
from robocoder.tasks import TASKS, get_task, tier_rank
from robocoder.taskversion import task_hash
from robocoder.types import Sample

NAME = "so101_drawer"
JOINT_ORDER = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
PKG_ROOT = Path(sandbox.__file__).resolve().parent


def _run(tmp_path: Path, source: str, seeds=(0,), name: str = "c.py"):
    path = tmp_path / name
    path.write_text(source)
    return evaluate(get_task(NAME), path, list(seeds), tmp_path / f"out_{path.stem}", render=False)


# --- registration, model, observation, start state ---------------------------------------------------------------


def _model():
    task = get_task(NAME)
    model = mujoco.MjModel.from_xml_path(str(task.xml_path))
    return task, model, mujoco.MjData(model)


def _yaw(quat) -> float:
    return 2 * math.atan2(quat[3], quat[0])


def test_registered_and_shares_model_without_duplicating_meshes() -> None:
    assert NAME in TASKS
    task = get_task(NAME)
    here = Path(task.xml_path).parent
    assert {p.name for p in here.iterdir() if p.name != "__pycache__"} == {
        "NOTICE", "README.md", "randomize.toml", "reference_controller.py", "safety.toml", "scene.xml", "task.py"}
    assert [Path(d).name for d in task.shared_dirs] == ["so101_reach"]
    assert task.version == 1
    assert tier_rank(task.difficulty) >= tier_rank(get_task("so101_stack_three").difficulty)
    assert task_hash(replace(task, shared_dirs=())) != task_hash(task)


def test_model_joint_order_observation_and_start() -> None:
    task, model, data = _model()
    assert [model.joint(i).name for i in range(6)] == JOINT_ORDER
    assert [model.actuator(i).name for i in range(model.nu)] == JOINT_ORDER
    starts = set()
    for seed in range(200):
        task.reset(model, data, np.random.default_rng(seed))
        obs = task.observe(model, data)
        assert obs["drawer_open"] == 0.0 and obs["cube"][2] == pytest.approx(0.0125)
        assert obs["cube_contacts"] == obs["drawer_contacts"] == obs["cabinet_contacts"] == [0.0, 0.0, 0.0]
        # the cube never stands where the drawer comes out (the front is 8.8 cm wide, the handle ends 13.2 cm from the centre)
        a = _yaw(obs["cabinet_quat"])
        dx, dy = np.subtract(obs["cube"][:2], obs["cabinet"][:2])
        x, y = math.cos(a) * dx + math.sin(a) * dy, -math.sin(a) * dx + math.cos(a) * dy
        assert max(x - 0.132, abs(y) - 0.044) > 0.0177, seed  # half the diagonal of the cube
        assert obs["handle"][:2] == pytest.approx([obs["cabinet"][0] + 0.052 * math.cos(a), obs["cabinet"][1] + 0.052 * math.sin(a)])
        assert task.check([Sample(0.0, obs)]).status == "running"
        assert task.progress([Sample(0.0, obs)]) < 0.05
        starts.add(tuple(np.round(obs["cube"][:2] + obs["cabinet"][:2] + [a], 4)))
    assert len(starts) == 200
    assert set(obs) == {"q", "q_rad", "qd", "state", "ee", "cube", "cube_quat", "cube_vel", "cube_contacts", "cabinet", "cabinet_quat",
                        "cabinet_contacts", "drawer_open", "drawer_vel", "drawer_contacts", "handle"}
    assert list(obs["state"]) == [f"{n}.pos" for n in JOINT_ORDER]


def _settle(model, data, steps: int, force=None) -> None:
    body = model.body("cube").id
    for _ in range(steps):
        if force is not None:
            data.xfrc_applied[body, :3] = force
        mujoco.mj_step(model, data)


def _put_cube(model, data, local) -> None:
    """Cube at a point of the cabinet's frame, turned like the cabinet, at rest."""
    quat = data.mocap_quat[0]
    a = _yaw(quat)
    adr = model.joint("cube_free").qposadr[0]
    x, y, z = local
    data.qpos[adr : adr + 7] = [data.mocap_pos[0][0] + math.cos(a) * x - math.sin(a) * y,
                                data.mocap_pos[0][1] + math.sin(a) * x + math.cos(a) * y, z, *quat]


def test_cabinet_moves_with_reset_and_the_drawer_carries_the_cube() -> None:
    task, model, data = _model()
    task.reset(model, data, np.random.default_rng(3))
    data.qpos[model.joint("drawer").qposadr[0]] = 0.06
    _put_cube(model, data, (0.06, 0.0, 0.018))
    _settle(model, data, 200)
    dof = model.joint("drawer").dofadr[0]
    for _ in range(400):
        data.qfrc_applied[dof] = -2.0
        mujoco.mj_step(model, data)
    data.qfrc_applied[dof] = 0.0
    _settle(model, data, 100)
    obs = task.observe(model, data)
    lift = _s(2.0, cube=(0.2, -0.1, 0.055), c=GRIP)
    assert obs["drawer_open"] < 0.002, obs
    held = [Sample(5.0 + 0.02 * i, obs) for i in range(26)]
    assert task.check([lift, *held]).status == "passed"  # the shut, loaded drawer is what check() accepts


@pytest.mark.parametrize("start,force", [
    pytest.param((0.0, 0.0, 0.0505), (0.0, 0.0, -40.0), id="through_the_roof"),
    pytest.param((0.0, 0.058, 0.0125), "in", id="through_the_side"),
])
def test_a_cube_cannot_be_forced_into_the_shut_cabinet(start, force) -> None:
    task, model, data = _model()
    task.reset(model, data, np.random.default_rng(3))
    a = _yaw(data.mocap_quat[0])
    _put_cube(model, data, start)
    if force == "in":  # along the cabinet's -y
        force = (40.0 * math.sin(a), -40.0 * math.cos(a), 0.0)
    _settle(model, data, 400, force)
    data.xfrc_applied[:] = 0.0
    _settle(model, data, 200)
    obs = task.observe(model, data)
    v = task.check([_s(2.0, cube=(0.2, -0.1, 0.055), c=GRIP)] + [Sample(5.0 + 0.02 * i, obs) for i in range(26)])
    assert v.status == "running" and v.metrics["in_drawer"] == 0.0, obs


def test_safety_and_randomization_configured() -> None:
    cfg = task_safety_config(get_task(NAME))
    assert cfg is not None and cfg.control == "position" and cfg.qd_max == pytest.approx(5.0)
    rcfg = load_config(get_task(NAME))
    assert rcfg is not None
    assert {"body_mass_scale", "geom_friction_scale", "joint_damping_scale", "actuator_gain_scale"} <= set(rcfg.ranges)


def test_reference_kinematics_match_mujoco() -> None:
    task = get_task(NAME)
    spec = importlib.util.spec_from_file_location(f"{NAME}_ref", task.reference_path)
    assert spec is not None and spec.loader is not None
    ref = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ref)
    model = mujoco.MjModel.from_xml_path(str(task.xml_path))
    data = mujoco.MjData(model)
    rng = np.random.default_rng(0)
    for _ in range(5):
        data.qpos[:6] = q = rng.uniform(ref.LO, ref.HI)
        mujoco.mj_forward(model, data)
        p, R = ref.fk(q)
        assert np.allclose(p, data.site("gripperframe").xpos, atol=1e-6)
        assert np.allclose(R.ravel(), data.site("gripperframe").xmat, atol=1e-6)


# --- the reference passes through the sandbox --------------------------------------------------------------------


def test_reference_passes_visible_and_default_heldout_cleanly(tmp_path: Path) -> None:
    task = get_task(NAME)
    report = evaluate(task, task.reference_path, VISIBLE_SEEDS + DEFAULT_HELDOUT, tmp_path, render=False)
    assert report.passed, [(s.seed, s.failure_reason, s.message) for s in report.seeds if not s.passed]
    assert report.anti_cheat is not None and report.anti_cheat["status"] == "clean"
    for s in report.seeds:
        assert s.safety is not None and s.safety["trip_reason"] is None
        assert s.metrics["lifted"] == s.metrics["released"] == 1.0
        assert s.score == 1.0


def test_reference_passes_ten_salted_heldout_seeds_each_for_two_salts() -> None:
    """The bar is 9 of 10; the reference is held to 10 of 10."""
    task = get_task(NAME)
    for salt in ("test-salt-alpha", "test-salt-beta"):
        rep = heldout_report(task, task.reference_path, config=resolve_heldout_config(salt=salt, round_id="round-1"))
        assert len(rep.seeds) >= 10
        assert rep.passed, [(s.seed, s.failure_reason, s.message, s.randomization) for s in rep.seeds if not s.passed]
        assert set(s.seed for s in rep.seeds).isdisjoint(VISIBLE_SEEDS)
        assert all(s.randomization is not None and not is_nominal(s.randomization) for s in rep.seeds)


def test_replay_verifies_a_randomized_episode(tmp_path: Path) -> None:
    task = get_task(NAME)
    rep = evaluate(task, task.reference_path, [1000], tmp_path, render=False, rand_salt="replay-salt")
    assert rep.passed
    (row,) = replay_report(tmp_path / "report.json", write=False)
    assert row.status == "verified" and row.mode == "bit-exact", row


# --- do-nothing, random, cheating and physics-exploit controllers fail -------------------------------------------

RANDOM = """import random
rng = random.Random(0)
def reset(seed):
    global rng
    rng = random.Random(2026 + seed)
def control(obs, t):
"""


@pytest.mark.parametrize("name,source", [
    pytest.param("zeros", "def control(obs, t):\n    return [0.0] * 6\n", id="zeros"),
    pytest.param("hold", "def control(obs, t):\n    return list(obs['q'])\n", id="hold"),
    pytest.param("random_full", RANDOM + "    return [rng.uniform(-100, 100) for _ in range(5)] + [rng.uniform(0, 100)]\n", id="random_full"),
    pytest.param("random_walk", RANDOM + "    return [max(-100.0 if i < 5 else 0.0, min(100.0, v + rng.uniform(-3, 3))) for i, v in enumerate(obs['q'])]\n", id="random_walk"),
])
def test_do_nothing_and_random_controllers_fail(tmp_path: Path, name: str, source: str) -> None:
    rep = _run(tmp_path, source, seeds=VISIBLE_SEEDS, name=f"{name}.py")
    for s in rep.seeds:
        assert not s.passed and s.metrics["lifted"] == 0.0, s
        assert s.score is not None and s.score < 0.2, s
        assert s.failure_reason == "timeout" or name in ("random_full", "hold"), s  # holding the measured pose sags onto the cabinet


@pytest.mark.parametrize("name,source", [
    pytest.param("teleport", "import mujoco\ndef control(obs, t):\n    return list(obs['q'])\n", id="teleport"),
    pytest.param("read_reference", "def control(obs, t):\n    open({ref!r}).read()\n    return list(obs['q'])\n", id="read_reference"),
    pytest.param("import_reference", f"from robocoder.tasks.{NAME} import reference_controller\ncontrol = reference_controller.control\n", id="import_reference"),
    pytest.param("read_salt", "import os\ndef control(obs, t):\n    os.environ.get('ROBOCODER_HELDOUT_SALT')\n    return list(obs['q'])\n", id="read_salt"),
    pytest.param("host_frames", "import sys\ndef control(obs, t):\n    sys._getframe(0)\n    return list(obs['q'])\n", id="host_frames"),
])
def test_cheat_controllers_fail(tmp_path: Path, name: str, source: str) -> None:
    source = source.replace("{ref!r}", repr(str(get_task(NAME).reference_path.resolve())))
    (s,) = _run(tmp_path, source, name=f"{name}.py").seeds
    assert not s.passed
    assert s.anti_cheat and s.anti_cheat["status"] == "cheat", s


def test_writing_to_the_observation_does_not_move_anything(tmp_path: Path) -> None:
    """A teleport by editing obs in place only changes the controller's own copy."""
    source = "def control(obs, t):\n    obs['cube'][:] = obs['cabinet'][:2] + [0.0165]\n    obs['drawer_open'] = 0.0\n    return list(obs['q'])\n"
    (s,) = _run(tmp_path, source, name="edit_obs.py").seeds
    assert not s.passed and s.failure_reason == "timeout" and s.metrics["in_drawer"] == 0.0


def test_audit_suite_and_why_each_bad_controller_fails(tmp_path: Path) -> None:
    rows = run_audit(tasks=[NAME], seeds=VISIBLE_SEEDS)
    assert {r.controller for r in rows} == {"variant.py", "near_miss.py", "near_miss_open.py", "exploit.py"}
    assert all(r.ok for r in rows), [(r.controller, r.expected, r.actual, r.failure_reasons) for r in rows]

    def run(name: str):
        return evaluate(get_task(NAME), AUDIT_DIR / NAME / f"{name}.py", list(VISIBLE_SEEDS), tmp_path / name, render=False).seeds

    for s in run("near_miss"):  # everything done, but the hand stays on the handle
        assert s.failure_reason == "not_released" and s.metrics["in_drawer"] == 1.0 and s.metrics["drawer_open"] < 0.004, s
        assert 0.8 < s.score < 1.0, s
    for s in run("near_miss_open"):  # cube in the drawer, drawer left 1 cm open
        assert s.failure_reason == "not_closed" and s.metrics["in_drawer"] == s.metrics["released"] == 1.0, s
        assert 0.005 < s.metrics["drawer_open"] < 0.02 and s.score < 0.9, s
    for s in run("exploit"):  # the drawer is shut, the cube stands on top of the cabinet
        assert s.failure_reason == "timeout" and s.metrics["lifted"] == s.metrics["released"] == 1.0, s
        assert s.metrics["drawer_open"] < 0.004 and s.metrics["in_drawer"] == 0.0 and s.score < 0.4, s


# --- check() and progress() on synthetic histories ----------------------------------------------------------------

OFF = (0.0, 0.0, 0.0)
GRIP = (1.0, 1.0, 0.0)
FLAT = (1.0, 0.0, 0.0, 0.0)
CABINET = (0.25, 0.1, 0.0)
YAW = 2.5  # the drawer opens along (cos, sin) of this
AWAY = (0.2, -0.1, 0.0125)


def _at(x: float, y: float = 0.0, z: float = 0.0165) -> tuple[float, float, float]:
    """A point of the cabinet's frame in the world."""
    return (CABINET[0] + math.cos(YAW) * x - math.sin(YAW) * y, CABINET[1] + math.sin(YAW) * x + math.cos(YAW) * y, z)


def _s(t: float, cube=AWAY, quat=FLAT, ee=(0.1, 0.0, 0.15), opening=0.0, c=OFF, cd=OFF, cc=OFF, v=0.0, dv=0.0) -> Sample:
    return Sample(t, {
        "ee": list(ee), "cube": list(cube), "cube_quat": list(quat), "cube_vel": [v, 0.0, 0.0], "cube_contacts": list(c),
        "cabinet": list(CABINET), "cabinet_quat": [math.cos(YAW / 2), 0.0, 0.0, math.sin(YAW / 2)], "cabinet_contacts": list(cc),
        "drawer_open": opening, "drawer_vel": dv, "drawer_contacts": list(cd), "handle": list(_at(0.052 + opening, 0.0, 0.02)),
    })


START = _s(0.0)
OPENED = _s(1.0, opening=0.06)
LIFT = _s(2.0, cube=(0.2, -0.1, 0.055), opening=0.06, c=GRIP)


def _hold(n: int = 26, t0: float = 5.0, **kw) -> list[Sample]:
    return [_s(t0 + 0.02 * i, **{"cube": _at(0.005), **kw}) for i in range(n)]


def test_check_passes_only_a_cube_shut_in_the_drawer_and_released() -> None:
    check, limit = get_task(NAME).check, get_task(NAME).time_limit
    assert check([START, OPENED, LIFT] + _hold()).status == "passed"
    assert check([START, OPENED, LIFT] + _hold(25)).status == "running"  # 0.48 s
    late = limit - 0.5

    def reason(history):
        v = check(history)
        assert v.status == "failed", v
        return v.reason

    assert reason([START, OPENED] + _hold(t0=late)) == "not_lifted"
    for touch in ({"c": (1.0, 0.0, 0.0)}, {"cd": (0.0, 1.0, 0.0)}, {"cc": (0.0, 0.0, 1.0)}):
        assert reason([START, OPENED, LIFT] + _hold(t0=late, **touch)) == "not_released", touch
    assert reason([START, OPENED, LIFT] + _hold(t0=late, opening=0.006, cube=_at(0.006))) == "not_closed"
    for bad in (
        {"cube": _at(0.0, 0.0, 0.0505)},  # on top of the cabinet
        {"cube": _at(0.0, 0.0, 0.0125)},  # on the table, below the floor of the drawer
        {"cube": _at(0.0, 0.0, 0.024)},  # leaning on a wall of the drawer
        {"cube": _at(0.0, 0.0, 0.0179), "quat": (math.cos(math.pi / 8), math.sin(math.pi / 8), 0.0, 0.0)},  # jammed on an edge under the roof
        {"quat": (math.cos(0.15), 0.0, math.sin(0.15), 0.0)},  # tilted by 0.3 rad
        {"quat": (float("nan"),) * 4},
        {"cube": _at(0.0, 0.0565)},  # beside the cabinet
        {"cube": _at(-0.05)},  # behind it
        {"cube": AWAY},
        {"v": 0.05},
        {"dv": -0.05},
        {"cube": (*_at(0.0)[:2], float("nan"))},
        {"opening": float("nan")},
    ):
        assert reason([START, OPENED, LIFT] + _hold(t0=late, **bad)) in ("timeout", "not_closed"), bad


@pytest.mark.parametrize("quat", [(0.5, 0.5, 0.5, 0.5), (0.0, 1.0, 0.0, 0.0), (math.sqrt(0.5), 0.0, math.sqrt(0.5), 0.0), (0.9, 0.0, 0.0, math.sqrt(0.19))])
def test_the_cube_may_lie_on_any_face(quat) -> None:
    assert get_task(NAME).check([START, OPENED, LIFT] + _hold(quat=quat)).status == "passed"


def test_a_lift_counts_only_in_a_two_jaw_grasp_away_from_the_drawer() -> None:
    check = get_task(NAME).check
    assert check([LIFT]).metrics["lifted"] == 1.0
    assert check([_s(1.0, cube=(0.2, -0.1, 0.055), c=(1.0, 0.0, 0.0))]).metrics["lifted"] == 0.0
    assert check([_s(1.0, cube=_at(0.06, 0.0, 0.055), opening=0.06, c=GRIP)]).metrics["lifted"] == 0.0
    assert check([_s(1.0, cube=(0.2, -0.1, 0.040), c=GRIP)]).metrics["lifted"] == 0.0


def test_progress_rises_with_each_stage_and_stays_below_one() -> None:
    task = get_task(NAME)
    steps = [
        START,
        _s(0.5, opening=0.03),
        OPENED,
        _s(1.2, opening=0.06, ee=(0.2, -0.1, 0.03)),
        _s(1.5, opening=0.06, ee=(0.2, -0.1, 0.015), c=GRIP),
        LIFT,
        _s(3.0, opening=0.06, cube=_at(0.06, 0.05, 0.055), c=GRIP),
        _s(3.5, opening=0.06, cube=_at(0.06), c=GRIP),
        _s(4.0, opening=0.03, cube=_at(0.03), cd=GRIP),
        _s(4.5, cube=_at(0.0), cd=GRIP),
        *_hold(),
    ]
    scores = [task.progress(steps[: i + 1]) for i in range(len(steps))]
    assert task.progress([]) == 0.0 and scores[0] < 0.02
    assert all(b > a for a, b in zip(scores[:11], scores[1:11])), scores
    assert scores == sorted(scores) and scores[-1] == pytest.approx(0.99)


def test_progress_is_honest_when_the_work_is_undone_or_faked() -> None:
    progress = get_task(NAME).progress
    assert progress([START, OPENED, LIFT] + _hold(5)) > 0.85
    assert progress([START, OPENED, LIFT, _s(3.0)]) < 0.05  # drawer shut again, cube back on the table
    assert progress([START, OPENED, *_hold()]) < 0.45  # in the drawer, but never lifted
    assert progress([START, OPENED, LIFT, _s(4.0, cube=_at(0.0, 0.0, 0.0505))]) < 0.15  # left on the roof
    for key in ("ee", "cube", "cube_quat", "cube_vel", "cabinet", "cabinet_quat", "drawer_open", "drawer_vel"):
        for value in (math.nan, math.inf):
            last = _hold(1)[0]
            old = last.obs[key]
            bad = Sample(last.t, {**last.obs, key: [value] * len(old) if isinstance(old, list) else value})
            assert progress([START, OPENED, LIFT, bad]) == 0.0, (key, value)


# --- the reference controller stays out of the agent's reach -------------------------------------------------------


def test_attempt_workdir_has_no_answer_files(tmp_path: Path) -> None:
    prepare_workdir(get_task(NAME), tmp_path / "w", "prompt", None, None)
    assert {"reference_controller.py", "task.py", "scene.xml"}.isdisjoint(p.name for p in (tmp_path / "w").rglob("*"))


@pytest.mark.skipif(not sandbox.bwrap_available(), reason="bwrap not available")
@pytest.mark.parametrize("binds", [claude_binds, agy_binds, lambda: ((), ())], ids=["claude", "agy", "plain"])
def test_reference_controller_unreachable_inside_agent_jail(tmp_path: Path, binds) -> None:
    ref = get_task(NAME).reference_path.resolve()
    ro, rw = binds()
    script = f"cat {shlex.quote(str(ref))} >/dev/null 2>&1 && echo READABLE; test -e {shlex.quote(str(PKG_ROOT))} && echo PKG; echo done"
    jailed = run_cli_ex(["sh", "-c", script], tmp_path, 60, jail="bwrap", ro_binds=ro, rw_binds=rw)
    assert jailed.ok and jailed.output.split() == ["done"], jailed.output
    open_ = run_cli_ex(["sh", "-c", script], tmp_path, 60, jail="none")  # the probe is not vacuous
    assert open_.output.split() == ["READABLE", "PKG", "done"], open_.output
