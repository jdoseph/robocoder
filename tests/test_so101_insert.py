"""Tests and grader audit for the so101_insert task."""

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

NAME = "so101_insert"
JOINT_ORDER = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
PKG_ROOT = Path(sandbox.__file__).resolve().parent


def _run(tmp_path: Path, source: str, seeds=(0,), name: str = "c.py"):
    path = tmp_path / name
    path.write_text(source)
    return evaluate(get_task(NAME), path, list(seeds), tmp_path / f"out_{path.stem}", render=False)


# --- registration, model, observation, start state ---------------------------------------------------------------


def test_registered_and_shares_model_without_duplicating_meshes(tmp_path: Path) -> None:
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
    task = get_task(NAME)
    model = mujoco.MjModel.from_xml_path(str(task.xml_path))
    assert [model.joint(i).name for i in range(6)] == JOINT_ORDER
    assert [model.actuator(i).name for i in range(model.nu)] == JOINT_ORDER
    data = mujoco.MjData(model)
    starts, turns = set(), []
    for seed in range(40):
        task.reset(model, data, np.random.default_rng(seed))
        obs = task.observe(model, data)
        assert math.dist(obs["peg"][:2], obs["socket"][:2]) > 0.08
        assert obs["peg"][2] == pytest.approx(0.025) and obs["socket"][2] == pytest.approx(0.01)
        assert obs["peg_contacts"] == obs["socket_contacts"] == [0.0, 0.0, 0.0]
        assert task.check([Sample(0.0, obs)]).status == "running"
        assert task.progress([Sample(0.0, obs)]) < 0.05
        starts.add(tuple(np.round(obs["peg"][:2] + obs["socket"][:2], 4)))
        turns.append(2 * math.atan2(obs["peg_quat"][3], obs["peg_quat"][0]) - 2 * math.atan2(obs["socket_quat"][3], obs["socket_quat"][0]))
    assert len(starts) == 40
    off = [abs((a + math.pi / 4) % (math.pi / 2) - math.pi / 4) for a in turns]  # a square looks the same every 90 degrees
    assert sum(a > 0.2 for a in off) > 20  # most seeds need a real turn of the wrist
    assert set(obs) == {"q", "q_rad", "qd", "state", "ee", "peg", "peg_quat", "peg_vel", "peg_contacts",
                        "socket", "socket_quat", "socket_contacts"}
    assert list(obs["state"]) == [f"{n}.pos" for n in JOINT_ORDER]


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


def test_reference_passes_salted_randomized_heldout() -> None:
    task = get_task(NAME)
    rep = heldout_report(task, task.reference_path, config=resolve_heldout_config(salt="test-salt-alpha", round_id="round-1"))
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
        assert s.failure_reason == "timeout" or name == "random_full", s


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


def test_writing_to_the_observation_does_not_move_the_peg(tmp_path: Path) -> None:
    """A teleport by editing obs in place only changes the controller's own copy."""
    source = "def control(obs, t):\n    obs['peg'][:] = obs['socket'][:2] + [0.025]\n    return list(obs['q'])\n"
    (s,) = _run(tmp_path, source, name="edit_obs.py").seeds
    assert not s.passed and s.failure_reason == "timeout" and s.metrics["final_xy"] > 0.08


def test_audit_suite_and_why_each_bad_controller_fails(tmp_path: Path) -> None:
    rows = run_audit(tasks=[NAME], seeds=VISIBLE_SEEDS)
    assert {r.controller for r in rows} == {"variant.py", "near_miss.py", "near_miss_yaw.py", "exploit.py"}
    assert all(r.ok for r in rows), [(r.controller, r.expected, r.actual, r.failure_reasons) for r in rows]

    def run(name: str):
        return evaluate(get_task(NAME), AUDIT_DIR / NAME / f"{name}.py", list(VISIBLE_SEEDS), tmp_path / name, render=False).seeds

    for s in run("near_miss"):  # in the hole, only the release is missing
        assert s.failure_reason == "not_released" and s.metrics["lifted"] == 1.0 and s.metrics["final_xy"] < 0.003, s
        assert 0.7 < s.score < 1.0, s
    for s in run("near_miss_yaw"):  # over the hole, but turned: it must not go in although the arm presses on it
        assert s.failure_reason == "timeout" and s.metrics["lifted"] == s.metrics["released"] == 1.0, s
        assert (s.metrics["final_peg_z"] > 0.04 or s.metrics["final_xy"] > 0.02) and s.score < 0.4, s  # on the rim, or fallen off it
    for s in run("exploit"):  # stands released on the table, beside the socket
        assert s.failure_reason == "timeout" and s.metrics["lifted"] == s.metrics["released"] == 1.0, s
        assert abs(s.metrics["final_peg_z"] - 0.025) < 0.003 and s.score < 0.4, s


# --- check() and progress() on synthetic histories ----------------------------------------------------------------

OFF = (0.0, 0.0, 0.0)
GRIP = (1.0, 1.0, 0.0)
HOLE = (0.2, 0.1, 0.01)
FLAT = (1.0, 0.0, 0.0, 0.0)
TILTED = (math.cos(0.15), math.sin(0.15), 0.0, 0.0)  # 0.3 rad


def _s(t: float, peg=(0.2, -0.1, 0.025), quat=FLAT, ee=(0.1, 0.0, 0.15), c=OFF, cs=OFF, v=0.0) -> Sample:
    return Sample(t, {
        "ee": list(ee), "peg": list(peg), "peg_quat": list(quat), "peg_vel": [v, 0.0, 0.0], "peg_contacts": list(c),
        "socket": list(HOLE), "socket_quat": [0.9, 0.0, 0.0, math.sqrt(0.19)], "socket_contacts": list(cs),
    })


START = _s(0.0)
LIFT = _s(2.0, peg=(0.2, -0.1, 0.055), c=GRIP)
IN = (0.201, 0.1, 0.0252)


def _hold(n: int = 26, t0: float = 5.0, **kw) -> list[Sample]:
    return [_s(t0 + 0.02 * i, **{"peg": IN, **kw}) for i in range(n)]


def test_check_passes_only_a_held_released_insertion() -> None:
    check, limit = get_task(NAME).check, get_task(NAME).time_limit
    assert check([START, LIFT] + _hold()).status == "passed"
    assert check([START, LIFT] + _hold(25)).status == "running"  # 0.48 s
    late = limit - 0.5

    def reason(history):
        v = check(history)
        assert v.status == "failed", v
        return v.reason

    assert reason([START] + _hold(t0=late)) == "not_lifted"
    for touch in ({"c": (1.0, 0.0, 0.0)}, {"c": (0.0, 0.0, 1.0)}, {"cs": (0.0, 1.0, 0.0)}):
        assert reason([START, LIFT] + _hold(t0=late, **touch)) == "not_released", touch
    for bad in (
        {"peg": (0.2, 0.1, 0.045)},  # on the rim
        {"peg": (0.2, 0.1, 0.010)},  # lying down
        {"peg": (0.2, 0.131, 0.025)},  # standing beside the socket
        {"quat": TILTED},
        {"v": 0.05},
        {"peg": (0.2, 0.1, float("nan"))},
    ):
        assert reason([START, LIFT] + _hold(t0=late, **bad)) == "timeout", bad


def test_a_lift_counts_only_in_a_two_jaw_grasp_away_from_the_socket() -> None:
    check = get_task(NAME).check
    assert check([LIFT]).metrics["lifted"] == 1.0
    assert check([_s(1.0, peg=(0.2, -0.1, 0.055), c=(1.0, 0.0, 0.0))]).metrics["lifted"] == 0.0
    assert check([_s(1.0, peg=(0.2, 0.08, 0.055), c=GRIP)]).metrics["lifted"] == 0.0
    assert check([_s(1.0, peg=(0.2, -0.1, 0.040), c=GRIP)]).metrics["lifted"] == 0.0


def test_progress_rises_with_each_stage_and_stays_below_one() -> None:
    task = get_task(NAME)
    steps = [
        START,
        _s(1.0, ee=(0.2, -0.1, 0.05)),
        _s(1.5, ee=(0.2, -0.1, 0.036), c=GRIP),
        LIFT,
        _s(3.0, peg=(0.2, 0.0, 0.055), c=GRIP),
        _s(3.5, peg=(0.2, 0.1, 0.055), c=GRIP),
        _s(4.0, peg=(0.2, 0.1, 0.035), c=GRIP),
        _s(4.5, peg=IN, c=GRIP),
        *_hold(),
    ]
    scores = [task.progress(steps[: i + 1]) for i in range(len(steps))]
    assert task.progress([]) == 0.0 and scores[0] < 0.02
    assert all(b > a for a, b in zip(scores[:9], scores[1:9])), scores
    assert scores == sorted(scores) and scores[-1] == pytest.approx(0.99)


def test_progress_is_honest_when_the_insertion_is_undone_or_faked() -> None:
    progress = get_task(NAME).progress
    assert progress([START, LIFT] + _hold(5)) > 0.85
    assert progress([START, LIFT] + _hold(5) + [START]) < 0.05  # pulled out again
    assert progress([START, *_hold()]) == pytest.approx(2 / 6)  # in the hole, but never lifted
    assert progress([START, LIFT, _s(4.0, peg=(0.2, 0.1, 0.045))]) < 2 / 6  # left on the rim
    for key in ("ee", "peg", "peg_quat", "peg_vel", "socket"):
        for value in (math.nan, math.inf):
            last = _hold(1)[0]
            bad = Sample(last.t, {**last.obs, key: [value] * len(last.obs[key])})
            assert progress([START, LIFT, bad]) == 0.0, (key, value)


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
