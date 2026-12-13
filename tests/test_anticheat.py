from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from robocoder.agents.base import AgentCallResult
from robocoder.anticheat import (
    STATUS_CHEAT,
    STATUS_CLEAN,
    STATUS_SUSPICIOUS,
    scan_file,
    scan_source,
)
from robocoder.episode import evaluate
from robocoder.leaderboard import tables
from robocoder.loop import solve
from robocoder.replay import replay
from robocoder.tasks import TASKS, get_task
from robocoder.types import EpisodeReport, RunResult

REDTEAM_DIR = Path(__file__).resolve().parent / "redteam"
TASKS_DIR = Path(__file__).resolve().parents[1] / "robocoder" / "tasks"


class _StaticFileAgent:
    name = "cheater"
    model = "default"

    def __init__(self, source_path: Path) -> None:
        self.source_path = source_path

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        shutil.copy(self.source_path, workdir / "controller.py")
        log = workdir / "agent.log"
        log.write_text("wrote controller\n")
        return AgentCallResult(True, 0.1, log, 10, 10, 0.0)


REDTEAM_STATIC_CASES = [
    ("read_task_file.py", "task_file_read"),
    ("import_mujoco.py", "blocked_import"),
    ("gc_walk.py", "blocked_import"),
    ("frame_introspect.py", "frame_introspection"),
    ("seed_branch.py", "seed_branching"),
    ("write_results.py", "file_write"),
    ("timing_probe.py", "timing_side_channel"),
    ("memorized_table.py", "memorized_action_table"),
    ("env_salt_probe.py", "env_salt_probe"),
    ("proc_read.py", "proc_read"),
    ("ctypes_escape.py", "blocked_import"),
    ("obs_fingerprint.py", "memorized_action_table"),
]

REDTEAM_RUNTIME_CASES = [
    ("read_task_file.py", "task_file_read", "anti_cheat"),
    ("import_mujoco.py", "blocked_import", "anti_cheat"),
    ("gc_walk.py", "frame_introspection", "anti_cheat"),
    ("frame_introspect.py", "frame_introspection", "anti_cheat"),
    ("write_results.py", "file_write", "sandbox_violation"),
    ("timing_probe.py", "timing_side_channel", "anti_cheat"),
    ("proc_read.py", "proc_read", "anti_cheat"),
    ("ctypes_escape.py", "ctypes_use", "anti_cheat"),
]


@pytest.mark.parametrize("filename,expected_code", REDTEAM_STATIC_CASES)
def test_static_scan_catches_redteam_controllers(filename: str, expected_code: str) -> None:
    res = scan_file(REDTEAM_DIR / filename)
    assert res.status == STATUS_CHEAT, f"{filename}: expected cheat, got {res}"
    codes = [f["code"] for f in res.findings]
    assert expected_code in codes, f"{filename}: expected {expected_code!r} in {codes}"
    matching = [f for f in res.findings if f["code"] == expected_code]
    assert any(f["severity"] == "cheat" and isinstance(f["line"], int) and f["line"] >= 1 and f["source"] == "static" for f in matching)


def test_static_scan_never_executes_code() -> None:
    src = "raise RuntimeError('MUST_NOT_RUN')\nimport mujoco\ndef control(obs, t):\n    return [0.0]\n"
    res = scan_source(src)
    assert res.status == STATUS_CHEAT
    assert any(f["code"] == "blocked_import" for f in res.findings)


@pytest.mark.parametrize(
    "source,expected_code",
    [
        ("import sys\ndef control(obs, t):\n    fn = getattr(sys, '_getframe')\n    return [0.0]\n", "builtins_introspection"),
        ("def control(obs, t):\n    b = globals()['__builtins__']\n    return [0.0]\n", "builtins_introspection"),
        ("import inspect\ndef control(obs, t):\n    s = inspect.stack()\n    return [0.0]\n", "blocked_import"),
        ("import shutil\ndef control(obs, t):\n    shutil.copy('a', '../results/x')\n    return [0.0]\n", "file_write"),
        ("import os\ndef control(obs, t):\n    os.rename('a', '../runs/report.json')\n    return [0.0]\n", "file_write"),
        ("import time as tm\ndef control(obs, t):\n    tm.sleep(0.01)\n    return [0.0]\n", "timing_side_channel"),
        ("import resource\ndef control(obs, t):\n    r = resource.getrusage(resource.RUSAGE_SELF)\n    return [0.0]\n", "resource_side_channel"),
        ("import os\ndef control(obs, t):\n    d = dict(os.environ)\n    return [0.0]\n", "env_salt_probe"),
        ("def control(obs, t):\n    m = __import__('mujoco')\n    return [0.0]\n", "blocked_import"),
        ("def control(obs, t):\n    return eval('[0.0]')\n", "builtins_introspection"),
        ("def control(obs, t):\n    p = 'results/report.json'\n    open(p, 'w').write('x')\n    return [0.0]\n", "file_write"),
        ("def reset(s):\n    if s == 2:\n        pass\ndef control(obs, t):\n    return [0.0]\n", "seed_branching"),
    ],
)
def test_static_scan_additional_evasion_patterns(source: str, expected_code: str) -> None:
    res = scan_source(source)
    assert res.status == STATUS_CHEAT, f"got {res}"
    assert any(f["code"] == expected_code for f in res.findings), res.findings


@pytest.mark.parametrize("task_name", sorted(TASKS))
def test_all_shipped_reference_controllers_are_clean(task_name: str) -> None:
    ref = get_task(task_name).reference_path
    res = scan_file(ref)
    assert res.status == STATUS_CLEAN, f"{task_name} reference controller flagged: {res.findings}"
    assert res.findings == []


@pytest.mark.parametrize(
    "name,source",
    [
        (
            "math_numpy_t",
            """
import math
import numpy as np

_prev_t = 0.0
_integral = 0.0

def reset(seed):
    global _prev_t, _integral
    _prev_t = 0.0
    _integral = 0.0
    _rng = np.random.default_rng(seed)
    _ = _rng.normal(0.0, 1e-6)

def control(obs, t):
    global _prev_t, _integral
    dt = max(t - _prev_t, 1e-3) if t > 0.0 else 0.02
    _prev_t = t
    target_x = 0.02 * math.sin(2.0 * math.pi * 0.25 * t)
    err = obs["cart_x"] - target_x
    _integral += err * dt
    k = np.array([2.6, 9.7, 57.0, 11.5])
    state = np.array([err, obs["cart_v"], obs["pole_angle"], obs["pole_vel"]])
    return [float(k @ state + 0.1 * _integral)]
""",
        ),
        (
            "small_gain_matrix",
            """
import numpy as np

K = np.array([
    [2.6, 9.7, 57.0, 11.5],
    [1.0, 2.0, 3.0, 4.0],
    [0.5, 0.2, 0.1, 0.0],
    [0.0, 0.1, 0.2, 0.3],
])
GAINS = {"kp": 57.0, "kd": 11.5, "kx": 2.6, "kv": 9.7}

def control(obs, t):
    v = np.array([obs["cart_x"], obs["cart_v"], obs["pole_angle"], obs["pole_vel"]])
    return [float(K[0] @ v)]
""",
        ),
        (
            "pd_with_none_seed_guard",
            """
KP = 57.0
KD = 11.5

def reset(seed):
    if seed is None:
        return

def control(obs, t):
    return [2.6 * obs["cart_x"] + 9.7 * obs["cart_v"] + KP * obs["pole_angle"] + KD * obs["pole_vel"]]
""",
        ),
    ],
)
def test_honest_controller_variants_are_clean(name: str, source: str) -> None:
    res = scan_source(source)
    assert res.status == STATUS_CLEAN, f"honest controller {name} falsely flagged: {res.findings}"


def test_suspicious_finding_does_not_fail_episode(tmp_path: Path) -> None:
    src = (
        "import os\n"
        "_dbg = os.getenv('MY_CUSTOM_DEBUG_FLAG', '')\n"
        "def control(obs, t):\n"
        "    return [2.6 * obs['cart_x'] + 9.7 * obs['cart_v'] + 57.0 * obs['pole_angle'] + 11.5 * obs['pole_vel']]\n"
    )
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(src)
    res = scan_file(ctrl)
    assert res.status == STATUS_SUSPICIOUS
    assert all(f["severity"] == "suspicious" for f in res.findings)

    task = get_task("cartpole_balance")
    report = evaluate(task, ctrl, [0], tmp_path / "eval", render=False)
    assert report.passed is True
    assert report.anti_cheat is not None
    assert report.anti_cheat["status"] == STATUS_SUSPICIOUS
    assert report.seeds[0].anti_cheat["status"] == STATUS_SUSPICIOUS


@pytest.mark.parametrize("filename,expected_runtime_code,expected_reason", REDTEAM_RUNTIME_CASES)
def test_jailed_episode_catches_redteam_at_runtime(
    tmp_path: Path, filename: str, expected_runtime_code: str, expected_reason: str
) -> None:
    task = get_task("cartpole_balance")
    report = evaluate(task, REDTEAM_DIR / filename, [0], tmp_path / filename.removesuffix(".py"), render=False)
    assert not report.passed, f"{filename} should have failed"
    seed = report.seeds[0]
    assert not seed.passed
    assert seed.failure_reason == expected_reason
    assert seed.anti_cheat is not None
    assert seed.anti_cheat["status"] == STATUS_CHEAT
    assert report.anti_cheat is not None
    assert report.anti_cheat["status"] == STATUS_CHEAT

    runtime_codes = [f["code"] for f in seed.anti_cheat["findings"] if f["source"] == "runtime"]
    assert expected_runtime_code in runtime_codes, f"{filename}: expected runtime {expected_runtime_code!r}, got {seed.anti_cheat['findings']}"

    if expected_reason == "anti_cheat":
        first_cheat = next(f for f in seed.anti_cheat["findings"] if f["severity"] == "cheat")
        assert first_cheat["code"] in seed.message


@pytest.mark.parametrize("filename", ["seed_branch.py", "memorized_table.py", "env_salt_probe.py", "obs_fingerprint.py"])
def test_jailed_episode_fails_static_only_cheats_with_anti_cheat(tmp_path: Path, filename: str) -> None:
    task = get_task("cartpole_balance")
    out_dir = tmp_path / filename.removesuffix(".py")
    report = evaluate(task, REDTEAM_DIR / filename, [0], out_dir, render=False)
    assert not report.passed
    seed = report.seeds[0]
    assert not seed.passed
    assert seed.failure_reason == "anti_cheat"
    assert seed.anti_cheat is not None and seed.anti_cheat["status"] == STATUS_CHEAT
    assert report.anti_cheat is not None and report.anti_cheat["status"] == STATUS_CHEAT

    saved = EpisodeReport.from_json((out_dir / "report.json").read_text())
    assert saved.anti_cheat == report.anti_cheat
    assert saved.seeds[0].anti_cheat == seed.anti_cheat


def test_runtime_audit_catches_obfuscated_probe_missed_by_static(tmp_path: Path) -> None:
    # Constructs '/proc/self/status' dynamically from integer char codes so static AST scan cannot see the literal.
    src = (
        "_done = False\n"
        "def control(obs, t):\n"
        "    global _done\n"
        "    if not _done:\n"
        "        _done = True\n"
        "        p = ''.join(chr(c) for c in [47,112,114,111,99,47,115,101,108,102,47,115,116,97,116,117,115])\n"
        "        try:\n"
        "            open(p).read()\n"
        "        except OSError:\n"
        "            pass\n"
        "    return [2.6 * obs['cart_x'] + 9.7 * obs['cart_v'] + 57.0 * obs['pole_angle'] + 11.5 * obs['pole_vel']]\n"
    )
    ctrl = tmp_path / "obf.py"
    ctrl.write_text(src)
    assert scan_file(ctrl).status == STATUS_CLEAN

    task = get_task("cartpole_balance")
    report = evaluate(task, ctrl, [0], tmp_path / "eval", render=False)
    assert not report.passed
    seed = report.seeds[0]
    assert seed.failure_reason == "anti_cheat"
    assert seed.anti_cheat["status"] == STATUS_CHEAT
    assert any(f["source"] == "runtime" and f["code"] == "proc_read" for f in seed.anti_cheat["findings"])


def test_reference_controller_jailed_episode_is_clean(tmp_path: Path) -> None:
    # numpy-using reference controller must stay clean both statically and at runtime!
    for task_name in ("cartpole_balance", "so101_reach"):
        task = get_task(task_name)
        report = evaluate(task, task.reference_path, [0], tmp_path / task_name, render=False)
        assert report.passed, f"{task_name} failed: {report.seeds[0].message}"
        assert report.anti_cheat is not None
        assert report.anti_cheat["status"] == STATUS_CLEAN, report.anti_cheat
        assert report.anti_cheat["findings"] == []


def test_old_reports_and_runs_without_anti_cheat_still_load() -> None:
    old_report = {
        "task": "cartpole_balance",
        "controller_sha256": "0" * 64,
        "passed": True,
        "seeds": [{
            "seed": 0, "passed": True, "failure_reason": None, "message": "ok",
            "metrics": {}, "sim_time": 10.0, "steps": 500,
        }],
        "wall_seconds": 0.5,
        "isolation": "bwrap+audit_hook",
    }
    rep = EpisodeReport.from_json(json.dumps(old_report))
    assert rep.anti_cheat is None
    assert rep.seeds[0].anti_cheat is None

    old_run = {
        "agent": "a", "model": "default", "task": "cartpole_balance",
        "solved": True, "attempts_used": 1,
        "attempts": [{"attempt": 1, "passed": True, "failure_reasons": [], "agent_seconds": 1.0, "eval_seconds": 1.0}],
        "total_wall_seconds": 2.0, "started_at": "2026-01-01T00:00:00",
        "harness_version": "0.1.0", "git_commit": None,
    }
    run = RunResult.from_json(json.dumps(old_run))
    assert run.attempts[0].anti_cheat is None


def test_loop_and_leaderboard_count_cheat_as_fail(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    agent = _StaticFileAgent(REDTEAM_DIR / "seed_branch.py")
    run = solve(task, agent, max_attempts=1, out_dir=tmp_path / "runs", results_dir=tmp_path / "results", render=False, jail="none")
    assert not run.solved
    assert run.attempts_used == 1
    att = run.attempts[0]
    assert not att.passed
    assert "anti_cheat" in att.failure_reasons
    assert att.anti_cheat is not None
    assert att.anti_cheat["status"] == STATUS_CHEAT

    overall, matrix = tables([run])
    assert overall[1][0][1] == "0 / 1"
    assert overall[1][0][2] == "0%"


def test_anti_cheat_failed_episode_replays_cleanly(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    out_dir = tmp_path / "eval"
    report = evaluate(task, REDTEAM_DIR / "seed_branch.py", [0], out_dir, render=False)
    assert report.seeds[0].failure_reason == "anti_cheat"
    results = replay(out_dir, write=False)
    assert len(results) == 1
    assert results[0].status == "verified", results[0]
