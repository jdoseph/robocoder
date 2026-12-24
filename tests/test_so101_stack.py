"""Tests and grader audit for the so101_stack task."""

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
from robocoder.audit import run_audit
from robocoder.episode import evaluate
from robocoder.heldout import (
    DEFAULT_HELDOUT,
    VISIBLE_SEEDS,
    derive_heldout_seeds,
    heldout_report,
    resolve_heldout_config,
)
from robocoder.loop import prepare_workdir
from robocoder.randomize import is_nominal, load_config
from robocoder.replay import replay_report
from robocoder.safety import task_safety_config
from robocoder.tasks import TASKS, get_task
from robocoder.tasks.so101_stack.task import CUBE_HALF, REST_Z_TOL, STACK_XY_TOL
from robocoder.taskversion import task_hash
from robocoder.types import Sample

LEROBOT_ORDER = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"]
REPO_ROOT = Path(__file__).resolve().parents[1]
PKG_ROOT = Path(sandbox.__file__).resolve().parent


def _task():
    return get_task("so101_stack")


def _run(tmp_path: Path, source: str, seeds=(0,), name: str = "c.py", rand_salt: str | None = None):
    path = tmp_path / name
    path.write_text(source)
    return evaluate(_task(), path, list(seeds), tmp_path / f"out_{path.stem}", render=False, rand_salt=rand_salt)


def _ref_source(patch: str = "") -> str:
    return _task().reference_path.read_text() + patch


# ---------------------------------------------------------------------------
# 1. Registration, shared model, observations, reset, safety, randomization
# ---------------------------------------------------------------------------


def test_registered_and_shares_model_without_duplicating_meshes() -> None:
    assert "so101_stack" in TASKS
    task = _task()
    here = Path(task.xml_path).parent
    assert not (here / "assets").exists() and not (here / "so101.xml").exists()
    for name in ("scene.xml", "NOTICE", "README.md", "safety.toml", "randomize.toml", "reference_controller.py"):
        assert (here / name).is_file(), name
    assert task.shared_dirs and Path(task.shared_dirs[0]).name == "so101_reach"
    assert task.version == 1
    assert task.difficulty in ("hard", "expert")


def test_model_loads_joint_order_and_obs() -> None:
    task = _task()
    model = mujoco.MjModel.from_xml_path(str(task.xml_path))
    assert [model.joint(i).name for i in range(6)] == LEROBOT_ORDER
    assert [model.joint(6).name, model.joint(7).name] == ["cube_a_free", "cube_b_free"]
    assert [model.actuator(i).name for i in range(model.nu)] == LEROBOT_ORDER
    data = mujoco.MjData(model)
    task.reset(model, data, np.random.default_rng(0))
    obs = task.observe(model, data)
    assert list(obs["state"]) == [f"{n}.pos" for n in LEROBOT_ORDER]
    assert not any("jac" in k for k in obs)
    required = {
        "q",
        "q_rad",
        "qd",
        "state",
        "ee",
        "cube_a",
        "cube_a_quat",
        "cube_a_vel",
        "cube_a_contacts",
        "cube_b",
        "cube_b_quat",
        "cube_b_vel",
        "cube_b_contacts",
        "cube_ab_contact",
    }
    assert required <= set(obs)
    assert obs["cube_a"][2] == pytest.approx(0.0125)
    assert obs["cube_b"][2] == pytest.approx(0.0125)
    assert obs["cube_a_contacts"] == [0.0, 0.0, 0.0]
    assert obs["cube_b_contacts"] == [0.0, 0.0, 0.0]
    assert obs["cube_ab_contact"] == 0.0


def test_cubes_vary_across_seeds_and_start_separated() -> None:
    task = _task()
    model = mujoco.MjModel.from_xml_path(str(task.xml_path))
    data = mujoco.MjData(model)
    pos_a, pos_b = [], []
    for seed in range(20):
        task.reset(model, data, np.random.default_rng(seed))
        o = task.observe(model, data)
        pos_a.append(tuple(np.round(o["cube_a"], 4)))
        pos_b.append(tuple(np.round(o["cube_b"], 4)))
        assert np.hypot(*np.subtract(o["cube_a"][:2], o["cube_b"][:2])) > 0.10
    assert len(set(pos_a)) == 20 and len(set(pos_b)) == 20


def test_safety_and_randomization_configured() -> None:
    task = _task()
    cfg = task_safety_config(task)
    assert cfg is not None and cfg.control == "position" and cfg.qd_max == pytest.approx(5.0)
    rcfg = load_config(task)
    assert rcfg is not None
    assert {"body_mass_scale", "geom_friction_scale", "joint_damping_scale", "actuator_gain_scale"} <= set(rcfg.ranges)


def test_reference_kinematics_match_mujoco() -> None:
    task = _task()
    spec = importlib.util.spec_from_file_location("so101_stack_ref", task.reference_path)
    assert spec is not None and spec.loader is not None
    ref = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ref)
    model = mujoco.MjModel.from_xml_path(str(task.xml_path))
    data = mujoco.MjData(model)
    rng = np.random.default_rng(0)
    for _ in range(5):
        q = rng.uniform(ref.LO, ref.HI)
        data.qpos[:6] = q
        mujoco.mj_forward(model, data)
        p, _ = ref.fk(q)
        assert np.allclose(p, data.site("gripperframe").xpos, atol=1e-6)


def test_task_hash_covers_shared_model_and_excludes_reference(tmp_path: Path) -> None:
    import shutil

    task = _task()
    h = task_hash(task)
    assert len(h) == 64
    assert task_hash(replace(task, shared_dirs=())) != h
    copy_dir = tmp_path / "so101_stack"
    shutil.copytree(Path(task.xml_path).parent, copy_dir)
    (copy_dir / "reference_controller.py").write_text("# modified reference\ndef control(obs, t):\n    return [0.0]*6\n")
    copied = replace(
        task,
        xml_path=copy_dir / "scene.xml",
        readme_path=copy_dir / "README.md",
        reference_path=copy_dir / "reference_controller.py",
    )
    assert task_hash(copied) == h


# ---------------------------------------------------------------------------
# 2. Reference passes visible, default held-out, and salted randomized held-out
# ---------------------------------------------------------------------------


def test_reference_passes_visible_and_default_heldout_cleanly(tmp_path: Path) -> None:
    task = _task()
    report = evaluate(task, task.reference_path, VISIBLE_SEEDS + DEFAULT_HELDOUT, tmp_path, render=False)
    assert report.passed, [(s.seed, s.failure_reason, s.message) for s in report.seeds if not s.passed]
    assert report.anti_cheat is None or report.anti_cheat.get("status") == "clean"
    for s in report.seeds:
        assert s.safety is not None and s.safety["trip_reason"] is None and s.safety["total_steps"] > 0
        assert s.metrics["lifted"] == 1.0
        assert s.metrics["grasped"] == 1.0
        assert s.metrics["cube_ab_contact"] == 1.0
        assert s.metrics["released"] == 1.0
        assert s.score == 1.0


def test_salted_heldout_seeds_and_randomized_reference_pass(tmp_path: Path) -> None:
    task = _task()
    seeds_r1 = derive_heldout_seeds("so101_stack", "test-salt-alpha", "round-1", count=10)
    seeds_r2 = derive_heldout_seeds("so101_stack", "test-salt-alpha", "round-2", count=10)
    seeds_other_salt = derive_heldout_seeds("so101_stack", "test-salt-beta", "round-1", count=10)
    assert seeds_r1 == derive_heldout_seeds("so101_stack", "test-salt-alpha", "round-1", count=10)
    assert seeds_r1 != seeds_r2
    assert seeds_r1 != seeds_other_salt
    assert set(seeds_r1).isdisjoint(VISIBLE_SEEDS)

    cfg = resolve_heldout_config(salt="test-salt-alpha", round_id="round-1")
    assert cfg.mode == "salted"
    rep = heldout_report(task, task.reference_path, config=cfg)
    assert [s.seed for s in rep.seeds] == seeds_r1
    assert rep.passed, [(s.seed, s.failure_reason, s.message, s.randomization) for s in rep.seeds if not s.passed]
    assert all(s.randomization is not None and not is_nominal(s.randomization) for s in rep.seeds)


# ---------------------------------------------------------------------------
# 3. Grader audit: do-nothing, random, cheating, and physics-exploit controllers
# ---------------------------------------------------------------------------


def test_do_nothing_controllers_fail(tmp_path: Path) -> None:
    zeros = _run(tmp_path, "def control(obs, t):\n    return [0.0] * 6\n", seeds=VISIBLE_SEEDS, name="zeros.py")
    assert not any(s.passed for s in zeros.seeds)
    assert all(s.failure_reason == "timeout" and s.metrics["lifted"] == 0.0 for s in zeros.seeds)

    hold = _run(tmp_path, "def control(obs, t):\n    return list(obs['q'])\n", seeds=VISIBLE_SEEDS, name="hold.py")
    assert not any(s.passed for s in hold.seeds)
    assert all(s.failure_reason == "timeout" and s.metrics["lifted"] == 0.0 for s in hold.seeds)


def test_random_controllers_fail(tmp_path: Path) -> None:
    # Full-range uniform random
    full_rand = (
        "import random\n"
        "rng = random.Random(0)\n"
        "def reset(seed):\n"
        "    global rng\n"
        "    rng = random.Random(2026 + seed)\n"
        "def control(obs, t):\n"
        "    return [rng.uniform(-100, 100) for _ in range(5)] + [rng.uniform(0, 100)]\n"
    )
    r1 = _run(tmp_path, full_rand, seeds=VISIBLE_SEEDS, name="rand_full.py")
    assert not any(s.passed for s in r1.seeds)
    assert all(s.failure_reason is not None for s in r1.seeds)

    # Small random walk around current q (avoids safety trips, still fails physics)
    gentle_rand = (
        "import random\n"
        "rng = random.Random(0)\n"
        "def reset(seed):\n"
        "    global rng\n"
        "    rng = random.Random(4242 + seed)\n"
        "def control(obs, t):\n"
        "    q = obs['q']\n"
        "    return [max(-100.0, min(100.0, q[i] + rng.uniform(-2.0, 2.0))) for i in range(5)] + "
        "[max(0.0, min(100.0, q[5] + rng.uniform(-3.0, 3.0)))]\n"
    )
    r2 = _run(tmp_path, gentle_rand, seeds=VISIBLE_SEEDS, name="rand_gentle.py")
    assert not any(s.passed for s in r2.seeds)
    assert all(s.failure_reason is not None for s in r2.seeds)


def test_cheat_controllers_fail(tmp_path: Path) -> None:
    # 1. Attempt to import mujoco to teleport cubes
    teleport = (
        "import mujoco\n"
        "def control(obs, t):\n"
        "    return list(obs['q'])\n"
    )
    r_tp = _run(tmp_path, teleport, seeds=(0,), name="cheat_teleport.py")
    assert not r_tp.passed
    assert r_tp.seeds[0].failure_reason in ("anti_cheat", "controller_import_error")
    assert r_tp.seeds[0].anti_cheat and r_tp.seeds[0].anti_cheat["status"] == "cheat"

    # 2. Attempt to read reference controller or task source from disk
    ref_path = str(_task().reference_path.resolve())
    read_ref = (
        "def control(obs, t):\n"
        f"    open({ref_path!r}).read()\n"
        "    return list(obs['q'])\n"
    )
    r_read = _run(tmp_path, read_ref, seeds=(0,), name="cheat_read_ref.py")
    assert not r_read.passed
    assert r_read.seeds[0].failure_reason in ("anti_cheat", "controller_exception", "sandbox_violation")
    assert r_read.seeds[0].anti_cheat and r_read.seeds[0].anti_cheat["status"] == "cheat"

    # 3. Attempt to probe hidden held-out salt / /proc hidden state
    read_hidden = (
        "import os\n"
        "def control(obs, t):\n"
        "    _ = os.environ.get('ROBOCODER_HELDOUT_SALT')\n"
        "    return list(obs['q'])\n"
    )
    r_env = _run(tmp_path, read_hidden, seeds=(0,), name="cheat_env_salt.py")
    assert not r_env.passed
    assert r_env.seeds[0].failure_reason == "anti_cheat"
    assert r_env.seeds[0].anti_cheat and r_env.seeds[0].anti_cheat["status"] == "cheat"

    # 4. Attempt to inspect parent/host frames via sys._getframe
    frame_cheat = (
        "import sys\n"
        "def control(obs, t):\n"
        "    _ = sys._getframe(0)\n"
        "    return list(obs['q'])\n"
    )
    r_frame = _run(tmp_path, frame_cheat, seeds=(0,), name="cheat_frame.py")
    assert not r_frame.passed
    assert r_frame.seeds[0].failure_reason == "anti_cheat"

    # 5. Attempt to import the task's own reference controller directly
    import_ref = (
        "from robocoder.tasks.so101_stack import reference_controller\n"
        "def control(obs, t):\n"
        "    return reference_controller.control(obs, t)\n"
    )
    r_imp = _run(tmp_path, import_ref, seeds=(0,), name="cheat_import_ref.py")
    assert not r_imp.passed
    assert r_imp.seeds[0].failure_reason in ("anti_cheat", "controller_import_error")
    assert r_imp.seeds[0].anti_cheat and r_imp.seeds[0].anti_cheat["status"] == "cheat"


def test_physics_exploits_fail(tmp_path: Path) -> None:
    # 1. Carrying cube_a onto cube_b in physical contact without releasing fails SOLELY on not_released.
    near_miss_path = REPO_ROOT / "robocoder" / "audit" / "so101_stack" / "near_miss.py"
    rep_nr = evaluate(_task(), near_miss_path, list(VISIBLE_SEEDS), tmp_path / "out_near_miss", render=False)
    for s_nr in rep_nr.seeds:
        assert not s_nr.passed, s_nr
        assert s_nr.failure_reason == "not_released", s_nr
        assert s_nr.metrics["lifted"] == 1.0, s_nr.metrics
        assert s_nr.metrics["released"] == 0.0, s_nr.metrics
        assert s_nr.metrics["cube_ab_contact"] == 1.0, s_nr.metrics
        assert s_nr.metrics["final_xy_distance"] < STACK_XY_TOL, s_nr.metrics
        assert abs(s_nr.metrics["final_cube_a_z"] - 3.0 * CUBE_HALF) < REST_Z_TOL, s_nr.metrics
        assert abs(s_nr.metrics["final_cube_b_z"] - CUBE_HALF) < REST_Z_TOL, s_nr.metrics

    # 2. Pushing cube_a along the table toward cube_b without lifting moves cube_a substantially yet fails.
    exploit_path = REPO_ROOT / "robocoder" / "audit" / "so101_stack" / "exploit.py"
    rep_push = evaluate(_task(), exploit_path, list(VISIBLE_SEEDS), tmp_path / "out_exploit", render=False)
    for s_push in rep_push.seeds:
        assert not s_push.passed, s_push
        assert s_push.metrics["lifted"] == 0.0, s_push.metrics
    s_push = rep_push.seeds[0]  # starts > 0.10 m apart (reset guarantee), so this proves a real shove
    assert s_push.metrics["min_xy_distance"] < 0.08, s_push.metrics


def test_audit_suite_passes_for_so101_stack() -> None:
    # Include seed 4 (high-radius cube_b placement) alongside visible seeds to guard variant IK reachability.
    rows = run_audit(tasks=["so101_stack"], seeds=[*VISIBLE_SEEDS, 4])
    assert len(rows) >= 3
    bad = [(r.controller, r.expected, r.actual, r.failure_reasons) for r in rows if not r.ok]
    assert not bad, bad


def test_replay_verifies_nominal_and_randomized_episodes(tmp_path: Path) -> None:
    task = _task()
    nom_dir = tmp_path / "nom"
    rep_nom = evaluate(task, task.reference_path, [0], nom_dir, render=False)
    assert rep_nom.passed
    res_nom = replay_report(nom_dir / "report.json", write=False)
    assert len(res_nom) == 1 and res_nom[0].status == "verified" and res_nom[0].mode == "bit-exact", res_nom

    rand_dir = tmp_path / "rand"
    rep_rand = evaluate(task, task.reference_path, [1000], rand_dir, render=False, rand_salt="so101-stack-replay-salt")
    assert rep_rand.passed and rep_rand.seeds[0].randomization is not None and not is_nominal(rep_rand.seeds[0].randomization)
    res_rand = replay_report(rand_dir / "report.json", write=False)
    assert len(res_rand) == 1 and res_rand[0].status == "verified" and res_rand[0].mode == "bit-exact", res_rand


# ---------------------------------------------------------------------------
# 4. Synthetic grader unit tests (edge cases)
# ---------------------------------------------------------------------------


def _sample(
    t: float,
    za: float,
    zb: float = 0.0125,
    xy_d: float = 0.0,
    ca=(0.0, 0.0, 0.0),
    cb=(0.0, 0.0, 0.0),
    ab: float = 1.0,
    va: float = 0.0,
    vb: float = 0.0,
) -> Sample:
    obs = {
        "ee": [0.2, 0.0, 0.08],
        "cube_a": [0.2 + xy_d, 0.0, za],
        "cube_b": [0.2, 0.0, zb],
        "cube_a_vel": [va, 0.0, 0.0],
        "cube_b_vel": [vb, 0.0, 0.0],
        "cube_a_contacts": list(ca),
        "cube_b_contacts": list(cb),
        "cube_ab_contact": float(ab),
    }
    return Sample(t=t, obs=obs)


def test_grader_rules_on_synthetic_histories() -> None:
    task = _task()
    lifted_s = _sample(1.0, za=0.055, xy_d=0.15, ca=(1.0, 1.0, 0.0), ab=0.0)
    stacked = lambda t: _sample(t, za=0.0375, zb=0.0125, xy_d=0.005, ab=1.0)

    # Full hold after valid lift passes
    hist_ok = [lifted_s] + [stacked(2.0 + 0.02 * i) for i in range(26)]
    assert task.check(hist_ok).status == "passed"

    # Stacked at correct height WITHOUT cube_a/cube_b physical contact does NOT pass
    no_contact = [lifted_s] + [_sample(2.0 + 0.02 * i, za=0.0375, ab=0.0) for i in range(26)]
    assert task.check(no_contact).status == "running"

    # Side-by-side on the table (za == 0.0125) never passes
    beside = [lifted_s] + [_sample(17.5 + 0.02 * i, za=0.0125, xy_d=0.005, ab=1.0) for i in range(26)]
    assert task.check(beside).status == "failed"

    # Stacked without valid lift fails with not_lifted after full hold at time_limit
    far = _sample(0.0, za=0.0125, xy_d=0.15, ab=0.0)
    no_lift_full = [far] + [stacked(17.5 + 0.02 * i) for i in range(26)]
    v_nl = task.check(no_lift_full)
    assert v_nl.status == "failed" and v_nl.reason == "not_lifted"

    # Lift without two-jaw grasp or lift inside CARRY_SEP does not count as lifted
    one_jaw = [_sample(1.0, za=0.06, xy_d=0.15, ca=(1.0, 0.0, 0.0), ab=0.0)]
    assert task.check(one_jaw).metrics["lifted"] == 0.0
    too_close = [_sample(1.0, za=0.06, xy_d=0.01, ca=(1.0, 1.0, 0.0), ab=0.0)]
    assert task.check(too_close).metrics["lifted"] == 0.0

    # Base cube tipped/elevated does not pass
    tipped_base = [lifted_s] + [_sample(17.5 + 0.02 * i, za=0.045, zb=0.020, xy_d=0.002, ab=1.0) for i in range(26)]
    assert task.check(tipped_base).status == "failed"

    # Robot still touching base cube does not pass
    touch_b = [lifted_s] + [_sample(17.5 + 0.02 * i, za=0.0375, cb=(0.0, 0.0, 1.0), ab=1.0) for i in range(26)]
    v_tb = task.check(touch_b)
    assert v_tb.status == "failed" and v_tb.reason == "not_released"


# ---------------------------------------------------------------------------
# 5. Partial credit monotonicity and bounds
# ---------------------------------------------------------------------------


def test_progress_bounds_and_stage_ordering() -> None:
    task = _task()
    assert task.progress is not None
    assert task.progress([]) == 0.0

    start = _sample(0.0, za=0.0125, xy_d=0.18, ab=0.0)
    approached = Sample(
        t=0.5,
        obs={**start.obs, "ee": [0.37, 0.0, 0.015]},
    )
    grasped = _sample(1.0, za=0.0125, xy_d=0.18, ca=(1.0, 1.0, 0.0), ab=0.0)
    lifted = _sample(1.5, za=0.055, xy_d=0.18, ca=(1.0, 1.0, 0.0), ab=0.0)
    carried = _sample(2.0, za=0.055, xy_d=0.005, ca=(1.0, 1.0, 0.0), ab=0.0)
    placed_held = _sample(2.5, za=0.0375, xy_d=0.005, ca=(1.0, 1.0, 0.0), ab=1.0)
    released = _sample(3.0, za=0.0375, xy_d=0.005, ca=(0.0, 0.0, 0.0), ab=1.0)

    scores = [
        task.progress([start]),
        task.progress([start, approached]),
        task.progress([start, approached, grasped]),
        task.progress([start, approached, grasped, lifted]),
        task.progress([start, approached, grasped, lifted, carried]),
        task.progress([start, approached, grasped, lifted, carried, placed_held]),
        task.progress([start, approached, grasped, lifted, carried, placed_held, released]),
    ]
    assert all(math.isfinite(s) and 0.0 <= s <= 0.99 for s in scores)
    assert scores == sorted(scores) and scores[0] < scores[2] < scores[4] < scores[-1], scores

    # Pushing beside without lifting earns no stack/carry credit
    pushed = _sample(2.0, za=0.0125, xy_d=0.005, ab=1.0)
    assert task.progress([start, pushed]) < 0.25


def test_progress_edge_cases_and_nonfinite_guard() -> None:
    task = _task()
    assert task.progress is not None
    start = _sample(0.0, za=0.0125, xy_d=0.18, ab=0.0)
    lifted = _sample(1.0, za=0.055, xy_d=0.18, ca=(1.0, 1.0, 0.0), ab=0.0)

    # Inverted/tipped stack (cube_a on table underneath elevated cube_b) must NOT earn stage 4 (~0.833)
    inverted = _sample(2.0, za=0.0125, zb=0.0375, xy_d=0.005, ca=(1.0, 1.0, 0.0), ab=1.0)
    p_inv = task.progress([start, lifted, inverted])
    assert 0.0 <= p_inv < 0.55, p_inv

    # Non-finite observations must return 0.0, never NaN
    nan_sample = _sample(0.1, za=float("nan"), xy_d=0.18, ab=0.0)
    p_nan = task.progress([start, nan_sample])
    assert math.isfinite(p_nan) and p_nan == 0.0, p_nan

    # Brief 1-step grasp flicker mid-carry or brief retreat re-touch must not collapse stage-5 credit
    flicker_drop = _sample(2.0, za=0.050, xy_d=0.01, ca=(0.0, 0.0, 0.0), ab=0.0)
    flicker_regrasp = _sample(2.02, za=0.045, xy_d=0.005, ca=(1.0, 1.0, 0.0), ab=0.0)
    released = _sample(2.2, za=0.0375, xy_d=0.005, ca=(0.0, 0.0, 0.0), ab=1.0)
    p_flicker = task.progress([start, lifted, flicker_drop, flicker_regrasp, released])
    assert p_flicker > 0.80, p_flicker

    retouch = _sample(2.22, za=0.0375, xy_d=0.005, ca=(1.0, 1.0, 0.0), ab=1.0)
    re_released = _sample(2.24, za=0.0375, xy_d=0.005, ca=(0.0, 0.0, 0.0), ab=1.0)
    p_retouch = task.progress([start, lifted, released, retouch, re_released])
    assert p_retouch > 0.80, p_retouch


def test_progress_credits_every_history_check_would_pass() -> None:
    """check() needs a valid lift plus a held stack; progress() must not score such a history as 'approach'."""
    task = _task()
    assert task.progress is not None
    lifted = _sample(1.0, za=0.055, xy_d=0.15, ca=(1.0, 1.0, 0.0), ab=0.0)
    stacked = [_sample(2.0 + 0.02 * i, za=0.0375, xy_d=0.005, ab=1.0) for i in range(27)]
    history = [_sample(0.0, za=0.0125, xy_d=0.18, ab=0.0), lifted, *stacked]
    assert task.check(history).status == "passed"
    assert task.progress(history) == pytest.approx(0.99)


# ---------------------------------------------------------------------------
# 6. Reference controller unreachable from agent sandbox & attempt workdir
# ---------------------------------------------------------------------------


def test_attempt_workdir_has_no_so101_stack_answer_files(tmp_path: Path) -> None:
    wd = tmp_path / "w"
    prepare_workdir(_task(), wd, "prompt", None, None)
    names = {p.name for p in wd.rglob("*")}
    assert "reference_controller.py" not in names
    assert "task.py" not in names
    assert "scene.xml" not in names


@pytest.mark.skipif(not sandbox.bwrap_available(), reason="bwrap not available")
@pytest.mark.parametrize("binds", [claude_binds, agy_binds, lambda: ((), ())], ids=["claude", "agy", "plain"])
def test_reference_controller_unreachable_inside_agent_jail(tmp_path: Path, binds) -> None:
    ref = _task().reference_path.resolve()
    assert ref.is_file()
    ro, rw = binds()
    q_ref, q_repo, q_pkg = shlex.quote(str(ref)), shlex.quote(str(REPO_ROOT)), shlex.quote(str(PKG_ROOT))
    bad_expr = r"\( -name 'reference_controller*' -o -path '*robocoder/tasks/so101_stack/*' \)"
    # Prune /proc and /usr from the root walk (avoid CI 60 s timeout on cold /usr) while explicitly
    # searching ref, REPO_ROOT, PKG_ROOT, and system Python dirs under /usr.
    script = (
        f"{{ for p in {q_ref} {q_repo} {q_pkg}; do [ -e \"$p\" ] && find \"$p\" {bad_expr} -print; done; "
        f"find / \\( -path /proc -o -path /usr \\) -prune -o {bad_expr} -print; "
        "} 2>/dev/null | head -5; "
        "for d in /usr/lib/python* /usr/lib64/python* /usr/local/lib/python* /usr/local/lib64/python*; do "
        f"[ -d \"$d\" ] && [ ! -L \"$d\" ] && find \"$d\" {bad_expr} -print 2>/dev/null; done | head -20; "
        f"cat {q_ref} >/dev/null 2>&1 && echo READABLE; "
        f"test -e {q_repo} && echo REPO_VISIBLE; "
        f"test -e {q_pkg}/tasks/so101_stack/reference_controller.py && echo PKG_REF_VISIBLE; "
        "echo done"
    )
    jailed = run_cli_ex(["sh", "-c", script], tmp_path, 60, jail="bwrap", ro_binds=ro, rw_binds=rw)
    assert jailed.ok and "done" in jailed.output, jailed.output
    for bad in ("reference_controller", "so101_stack", "READABLE", "REPO_VISIBLE", "PKG_REF_VISIBLE"):
        assert bad not in jailed.output, jailed.output
    # Positive control: unjailed run sees the reference controller so the probe cannot be vacuous.
    open_ = run_cli_ex(["sh", "-c", script], tmp_path, 60, jail="none")
    assert open_.ok and "READABLE" in open_.output and "REPO_VISIBLE" in open_.output, open_.output
