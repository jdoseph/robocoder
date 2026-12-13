import math
import random
from pathlib import Path

import pytest

from robocoder.episode import evaluate, report_markdown
from robocoder.safety import SafetyConfig, SafetyEnvelope, aggregate_safety, load_safety_config, task_safety_config
from robocoder.tasks import get_task
from robocoder.types import AttemptRecord, EpisodeReport, RunResult, SeedResult


def effort(**kw) -> SafetyEnvelope:
    cfg = SafetyConfig(control="effort", **{"torque_max": 10.0, **kw.pop("cfg", {})})
    return SafetyEnvelope(cfg, 2, **kw)


def position(**cfg) -> SafetyEnvelope:
    base = {"q_min": (-1.0, -1.0), "q_max": (1.0, 1.0), "max_relative_target": 0.1}
    return SafetyEnvelope(SafetyConfig(control="position", **{**base, **cfg}), 2)


def st(q=(0.0, 0.0), qd=(0.0, 0.0)):
    return {"q": list(q), "qd": list(qd)}


# --- config -------------------------------------------------------------------------------------------------------

def test_load_config_from_toml(tmp_path: Path) -> None:
    p = tmp_path / "safety.toml"
    p.write_text('control = "effort"\nmode = "strict"\ntorque_max = [5.0, 6.0]\nqd_max = 3\nwatchdog_s = 0.2\n')
    cfg = load_safety_config(p)
    assert cfg.mode == "strict" and cfg.torque_max == (5.0, 6.0) and cfg.qd_max == 3.0 and cfg.watchdog_s == 0.2


@pytest.mark.parametrize(
    "text",
    [
        'torque_max = 5\nbogus = 1\n',  # unknown key
        'mode = "loose"\n',
        'control = "position"\ntorque_max = 5\n',  # effort field in position mode
        'control = "position"\nq_min = [0.0]\n',  # q_min without q_max
        'control = "position"\nq_min = [1.0]\nq_max = [0.0]\n',
        'torque_max = -1\n',
        'torque_max = "big"\n',
        'qd_max = 0\n',
        'consecutive_clamp_trip = 0\n',
    ],
)
def test_bad_config_rejected(tmp_path: Path, text: str) -> None:
    p = tmp_path / "safety.toml"
    p.write_text(text)
    with pytest.raises(ValueError):
        load_safety_config(p)


def test_vector_length_must_match_action_dim() -> None:
    with pytest.raises(ValueError):
        SafetyEnvelope(SafetyConfig(torque_max=(1.0, 2.0, 3.0)), 2)


# --- stages -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("bad", [[float("nan"), 0.0], [0.0, float("inf")], [1.0], [1.0, 2.0, 3.0]])
def test_nonfinite_or_wrong_shape_trips(bad) -> None:
    env = effort()
    out = env.filter(bad, st(), 0.0)
    assert out == [0.0, 0.0]
    assert env.trip_reason == "safety_nonfinite"


def test_nonfinite_measured_state_trips() -> None:
    env = position()
    env.filter([0.0, 0.0], st(q=(float("nan"), 0.0)), 0.0)
    assert env.trip_reason == "safety_nonfinite"


def test_torque_clamp_and_counts() -> None:
    env = effort()
    assert env.filter([50.0, -50.0], st(), 0.0) == [10.0, -10.0]
    assert env.filter([1.0, 2.0], st(), 0.02) == [1.0, 2.0]
    s = env.summary()
    assert (s.total_steps, s.clamped_steps, s.clamp_counts, s.trip_reason) == (2, 1, {"bounds": 1}, None)


def test_joint_target_bounds_edge_is_not_a_clamp() -> None:
    env = position(max_relative_target=5.0)
    assert env.filter([1.0, -1.0], st(), 0.0) == [1.0, -1.0]
    assert env.summary().clamped_steps == 0
    assert env.filter([1.5, -3.0], st(), 0.02) == [1.0, -1.0]
    assert env.summary().clamp_counts == {"bounds": 1}


def test_relative_target_is_against_measured_q_not_previous_command() -> None:
    env = position()
    assert env.filter([1.0, 0.0], st(q=(0.0, 0.0)), 0.0) == pytest.approx([0.1, 0.0])
    # arm did not move (stalled); the next command is still limited around the measured q, not around 0.1
    assert env.filter([1.0, 0.0], st(q=(0.0, 0.0)), 0.02) == pytest.approx([0.1, 0.0])
    assert env.filter([1.0, 0.0], st(q=(0.5, 0.0)), 0.04) == pytest.approx([0.6, 0.0])
    assert env.summary().clamp_counts == {"relative_target": 3}


def test_slew_limit_vs_previous_applied_action() -> None:
    env = effort(cfg={"max_action_delta": 2.0})
    assert env.filter([1.0, 0.0], st(), 0.0) == [1.0, 0.0]
    assert env.filter([9.0, 0.0], st(), 0.02) == [3.0, 0.0]
    assert env.filter([9.0, 0.0], st(), 0.04) == [5.0, 0.0]
    assert env.summary().clamp_counts == {"slew": 2}


def test_velocity_limit_trips() -> None:
    env = effort(cfg={"qd_max": 3.0})
    assert env.filter([1.0, 1.0], st(qd=(3.0, -3.0)), 0.0) == [1.0, 1.0]
    assert env.filter([1.0, 1.0], st(qd=(0.0, -3.5)), 0.02) == [0.0, 0.0]
    assert env.trip_reason == "safety_vel_limit"


def test_trip_latches_and_holds_safe_action() -> None:
    env = position()
    env.filter([float("nan"), 0.0], st(q=(0.3, -0.2)), 0.0)
    assert env.tripped
    # later perfectly valid commands are ignored: hold the measured position, trip reason is kept
    assert env.filter([0.5, 0.5], st(q=(0.31, -0.2)), 0.02) == pytest.approx([0.31, -0.2])
    assert env.trip_reason == "safety_nonfinite"
    assert env.summary().total_steps == 0  # tripped and post-trip calls are not counted as steps


def test_estop_latches() -> None:
    flag = {"on": False}
    env = effort(estop=lambda: flag["on"])
    assert env.filter([1.0, 1.0], st(), 0.0) == [1.0, 1.0]
    flag["on"] = True
    assert env.filter([1.0, 1.0], st(), 0.02) == [0.0, 0.0]
    flag["on"] = False
    assert env.filter([1.0, 1.0], st(), 0.04) == [0.0, 0.0]
    assert env.trip_reason == "safety_estop"


def test_external_watchdog_trip() -> None:
    env = effort()
    env.trip("safety_watchdog", "controller too slow")
    assert env.trip_reason == "safety_watchdog" and env.trip_message == "controller too slow"
    env.trip("safety_estop", "later")  # first trip wins
    assert env.trip_reason == "safety_watchdog"


def test_strict_mode_trips_on_any_clamp() -> None:
    env = effort(cfg={"mode": "strict"})
    assert env.filter([10.0, 0.0], st(), 0.0) == [10.0, 0.0]
    assert env.filter([10.5, 0.0], st(), 0.02) == [0.0, 0.0]
    assert env.trip_reason == "safety_joint_limit"
    assert env.summary().trip_reason == "safety_joint_limit"


def test_sustained_clamp_trips_and_streak_resets() -> None:
    env = effort(cfg={"consecutive_clamp_trip": 3})
    for k in range(2):
        env.filter([99.0, 0.0], st(), k)
    env.filter([1.0, 0.0], st(), 2)  # streak broken
    for k in range(3, 5):
        env.filter([99.0, 0.0], st(), k)
    assert not env.tripped
    env.filter([99.0, 0.0], st(), 5)
    assert env.trip_reason == "safety_sustained_clamp"


def test_random_stream_never_exceeds_limits() -> None:
    rng = random.Random(0)
    env = position(max_relative_target=0.05)
    q = [0.0, 0.0]
    for k in range(2000):
        raw = [rng.uniform(-50, 50) * rng.choice([0, 1, 1, 1]) for _ in range(2)]
        out = env.filter(raw, st(q=q), k * 0.02)
        assert not env.tripped
        for o, m in zip(out, q):
            assert -1.0 <= o <= 1.0 and abs(o - m) <= 0.05 + 1e-12
        q = [m + 0.8 * (o - m) for o, m in zip(out, q)]  # fake plant tracks the target imperfectly
    eff = effort(cfg={"max_action_delta": 1.5})
    prev = [0.0, 0.0]
    for k in range(2000):
        out = eff.filter([rng.uniform(-50, 50) for _ in range(2)], st(), k * 0.02)
        assert all(abs(o) <= 10.0 and abs(o - p) <= 1.5 + 1e-12 for o, p in zip(out, prev))
        prev = out


def test_envelope_module_does_not_import_mujoco() -> None:
    import subprocess, sys
    code = "import sys, robocoder.safety; sys.exit('mujoco' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


# --- integration with the arm task --------------------------------------------------------------------------------

# A passive/gravity-compensated hold that stays inside arm_reach's real workspace box and above table_z, so these
# integration tests run against the unmodified safety envelope. Mirrors the reference controller's gravity terms.
HOLD = """
import math
L1, L2, M1, M2, G = 0.5, 0.4, 1.0, 0.8, 9.81
def hold(obs):
    q1, q2 = obs["q"]
    qd1, qd2 = obs["qd"]
    return [
        G * ((M1 * L1 / 2 + M2 * L1) * math.cos(q1) + M2 * L2 / 2 * math.cos(q1 + q2)) - 8.0 * qd1,
        G * M2 * L2 / 2 * math.cos(q1 + q2) - 1.0 * qd2,
    ]
"""


def run_arm(tmp_path: Path, source: str, seeds=(0,)) -> EpisodeReport:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "c.py"
    path.write_text(HOLD + source)
    return evaluate(get_task("arm_reach"), path, list(seeds), tmp_path / "out", render=False)


def test_arm_reach_declares_safety_and_reference_has_no_trips(tmp_path: Path) -> None:
    task = get_task("arm_reach")
    assert task_safety_config(task) is not None
    assert task_safety_config(get_task("cartpole_balance")) is None
    report = evaluate(task, task.reference_path, [0, 1, 2], tmp_path, render=False)
    assert report.passed
    assert all(s.safety is not None and s.safety["trip_reason"] is None and s.safety["total_steps"] > 0 for s in report.seeds)


def test_tasks_without_safety_toml_are_unchanged(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    report = evaluate(task, task.reference_path, [0], tmp_path, render=False)
    assert report.passed and report.seeds[0].safety is None


def test_adversarial_jump_is_clamped_not_failed_by_clamp(tmp_path: Path) -> None:
    src = "def control(obs, t):\n    return [1e6, 0.0] if t < 0.01 else hold(obs)\n"
    s = run_arm(tmp_path, src).seeds[0]
    assert s.safety["clamp_counts"].get("bounds") == 1 and s.safety["trip_reason"] is None
    assert s.failure_reason == "timeout"  # lost on the task, not because of the clamp


def test_adversarial_nan_trips_nonfinite(tmp_path: Path) -> None:
    s = run_arm(tmp_path, "def control(obs, t):\n    return [float('nan'), 0.0]\n").seeds[0]
    assert s.failure_reason == "safety_nonfinite" and s.safety["trip_reason"] == "safety_nonfinite" and not s.passed


def test_adversarial_spin_out_of_the_box_trips_workspace(tmp_path: Path) -> None:
    # a constant full-torque spin leaves the workspace box before joint speed reaches qd_max
    s = run_arm(tmp_path, "def control(obs, t):\n    return [15.0, 15.0]\n").seeds[0]
    assert s.failure_reason == "safety_workspace" and not s.passed


def test_adversarial_swing_inside_the_box_trips_velocity(tmp_path: Path) -> None:
    # a real controller can exceed qd_max without leaving the box (not true of every spin), on the unmodified task
    src = "def control(obs, t):\n    return [5.0, 15.0] if t < 0.2 else [15.0, -15.0]\n"
    s = run_arm(tmp_path, src).seeds[0]
    assert s.failure_reason == "safety_vel_limit" and not s.passed and s.steps > 0


def test_slow_controller_trips_watchdog(tmp_path: Path) -> None:
    src = "def control(obs, t):\n    while True:\n        pass\n"
    s = run_arm(tmp_path, src).seeds[0]
    assert s.failure_reason == "safety_watchdog" and s.safety["trip_reason"] == "safety_watchdog"


def test_feedback_markdown_shows_clamps_and_trip(tmp_path: Path) -> None:
    clamped = run_arm(tmp_path / "a", "def control(obs, t):\n    return [1e6, 0.0] if t < 0.01 else hold(obs)\n")
    md = report_markdown(clamped)
    assert "Safety envelope" in md and "1 of" in md and "bounds=1" in md
    tripped = run_arm(tmp_path / "b", "def control(obs, t):\n    return [float('nan'), 0.0]\n")
    assert "safety_nonfinite" in report_markdown(tripped)
    plain = evaluate(get_task("cartpole_balance"), get_task("cartpole_balance").reference_path, [0], tmp_path / "c", render=False)
    assert "Safety envelope" not in report_markdown(plain)


# --- reporting / backward compatibility ---------------------------------------------------------------------------

def test_old_seed_and_report_json_still_load() -> None:
    old = (
        '{"task": "t", "controller_sha256": "x", "passed": true, "wall_seconds": 1.0, "isolation": "none", '
        '"seeds": [{"seed": 0, "passed": true, "failure_reason": null, "message": "", "metrics": {}, '
        '"sim_time": 1.0, "steps": 5}]}'
    )
    rep = EpisodeReport.from_json(old)
    assert rep.seeds[0].safety is None


def test_old_run_json_loads_and_new_attempt_roundtrips() -> None:
    old = (
        '{"agent": "a", "model": "m", "task": "t", "solved": false, "attempts_used": 1, "total_wall_seconds": 1.0, '
        '"started_at": "x", "harness_version": "1", "git_commit": null, "run_id": "r", '
        '"attempts": [{"attempt": 1, "passed": false, "failure_reasons": [], "agent_seconds": 1.0, "eval_seconds": 1.0}]}'
    )
    run = RunResult.from_json(old)
    assert run.attempts[0].safety is None
    agg = {"total_steps": 10, "clamped_steps": 2, "clamp_pct": 20.0, "trip_reasons": ["safety_vel_limit"]}
    rec = AttemptRecord(1, False, [], 1.0, 1.0, safety=agg)
    d = RunResult(**{**run.__dict__, "attempts": [rec]})
    assert RunResult.from_json(d.to_json()).attempts[0].safety == agg


def test_aggregate_safety() -> None:
    assert aggregate_safety([None, None]) is None
    a = {"total_steps": 100, "clamped_steps": 5, "clamp_counts": {"bounds": 5}, "trip_reason": None}
    b = {"total_steps": 50, "clamped_steps": 5, "clamp_counts": {"slew": 5}, "trip_reason": "safety_vel_limit"}
    assert aggregate_safety([a, b, None]) == {
        "total_steps": 150, "clamped_steps": 10, "clamp_pct": pytest.approx(6.67, abs=0.01), "trip_reasons": ["safety_vel_limit"],
    }


# --- review fixes -------------------------------------------------------------------------------------------------

def test_huge_int_action_trips_nonfinite_not_crash(tmp_path: Path) -> None:
    s = run_arm(tmp_path, "def control(obs, t):\n    return [10**400, 0.0]\n").seeds[0]
    assert s.failure_reason == "safety_nonfinite" and not s.passed


def test_huge_int_action_in_envelope_trips_nonfinite() -> None:
    env = effort()
    assert env.filter([10**400, 0.0], st(), 0.0) == [0.0, 0.0]
    assert env.trip_reason == "safety_nonfinite"


def test_near_float_max_is_finite_and_clamped(tmp_path: Path) -> None:
    s = run_arm(tmp_path, "def control(obs, t):\n    return [1.7e308, 0.0] if t < 0.01 else hold(obs)\n").seeds[0]
    assert s.safety["trip_reason"] is None and s.safety["clamp_counts"].get("bounds", 0) >= 1


def test_final_step_velocity_violation_is_not_a_pass(tmp_path: Path) -> None:
    import dataclasses
    from robocoder.types import Verdict

    task = get_task("arm_reach")
    fast = dataclasses.replace(
        task,
        observe=lambda m, d: {**task.observe(m, d), "qd": [99.0, 0.0]},
        check=lambda hist: Verdict("passed", None, "", {}),
    )
    src = tmp_path / "c.py"
    src.write_text("def control(obs, t):\n    return [0.0, 0.0]\n")
    s = evaluate(fast, src, [0], tmp_path / "out", render=False).seeds[0]
    assert not s.passed and s.failure_reason == "safety_vel_limit"


def _so101_envelope():
    from robocoder.safety import SafetyEnvelope, task_safety_config
    from robocoder.tasks import get_task

    return SafetyEnvelope(task_safety_config(get_task("so101_reach")), 6)


def test_relative_target_never_leaves_bounds() -> None:
    env = _so101_envelope()
    out = env.filter([0] * 6, {"q": [0, 0, 0, 0, 0, -20.0], "qd": [0] * 6}, 0.0)
    assert out[5] >= 0.0
    out = env.filter([0] * 6, {"q": [130, 0, 0, 0, 0, 0.0], "qd": [0] * 6}, 0.02)
    assert out[0] <= 100.0


def test_holding_at_soft_limit_overshoot_is_not_a_sustained_clamp() -> None:
    env = _so101_envelope()
    state = {"q": [0, -100.63, 0, 0, 100.73, 0.0], "qd": [0] * 6}
    for i in range(200):
        env.filter(list(state["q"]), state, i * 0.02)
    assert env.trip_reason is None
