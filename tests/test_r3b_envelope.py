import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from robocoder.backend import FakeBackend, MujocoBackend, SigintEstop
from robocoder.episode import run_episode
from robocoder.kinematics import ShadowKinematics
from robocoder.safety import SafetyConfig, SafetyEnvelope, load_safety_config, task_safety_config
from robocoder.tasks import get_task

ARM = get_task("arm_reach")
Q0 = (0.3, 0.8)  # a pose well inside arm_reach's workspace box


def st(q=(0.0, 0.0)):
    return {"q": list(q), "qd": [0.0] * len(q)}


def fk_line(q):  # x = q0, z = q1
    return {"ee": (q[0], 0.0, q[1])}


def pos_cfg(**kw):
    base = {
        "control": "position", "q_min": (-5.0, -5.0), "q_max": (5.0, 5.0), "max_relative_target": 5.0,
        "fk_sites": ["ee"], "ee_box_min": [-1.0, -1.0, -1.0], "ee_box_max": [1.0, 1.0, 1.0], "table_z": -0.5,
    }
    return SafetyConfig(**{**base, **kw})


# --- config / purity ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        'fk_sites = ["ee"]\nee_box_min = [0, 0, 0]\n',  # unpaired
        'fk_sites = ["ee"]\nee_box_min = [0, 0, 0]\nee_box_max = [1, 1]\n',  # wrong length
        'fk_sites = ["ee"]\nee_box_min = [0, 0, 0]\nee_box_max = [1, 0, 1]\n',  # min !< max
        'fk_sites = ["ee"]\nee_box_min = [0, 0, 0]\nee_box_max = [1, 1, nan]\n',
        'fk_sites = ["ee"]\ntable_z = "low"\n',
        'fk_sites = ["ee"]\ntable_z = [0.0, 1.0]\n',
        'table_z = 0.0\n',  # bounds without sites
        'fk_sites = ["ee"]\n',  # sites without bounds
        'fk_sites = []\ntable_z = 0.0\n',
        'fk_sites = ["ee"]\ntable_z = 0.0\ncheck_target_fk = true\n',  # effort control
        'fk_sites = ["ee"]\ntable_z = 0.0\ncheck_target_fk = "yes"\n',
    ],
)
def test_bad_workspace_config_rejected(tmp_path: Path, text: str) -> None:
    p = tmp_path / "safety.toml"
    p.write_text(text)
    with pytest.raises(ValueError):
        load_safety_config(p)


def test_envelope_needs_fk_callable() -> None:
    with pytest.raises(ValueError):
        SafetyEnvelope(pos_cfg(), 2)


def test_safety_module_does_not_import_mujoco() -> None:
    code = "import sys, robocoder.safety; sys.exit(1 if 'mujoco' in sys.modules else 0)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


def test_arm_reach_declares_workspace() -> None:
    cfg = task_safety_config(ARM)
    assert cfg.uses_fk and cfg.fk_sites == ("ee",) and cfg.table_z is not None


# --- kinematics ---------------------------------------------------------------------------------------------------

def test_shadow_fk_matches_task_ee() -> None:

    fk = ShadowKinematics(ARM.xml_path, ["ee"])
    be = MujocoBackend(ARM)
    be.reset(3)
    for _ in range(10):
        be.apply([5.0, -3.0])
        be.step()
    live = be.data.site("ee").xpos.copy()
    shadow = fk(be.data.qpos.tolist())["ee"]
    assert np.allclose(live, shadow, atol=1e-9)
    assert fk.data is not be.data  # a private copy: the live sim is untouched


FREE_XML = """<mujoco><worldbody>
  <body name="box" pos="5 5 5"><freejoint name="box_free"/><geom size=".1"/></body>
  <body name="slider"><joint name="gx" type="slide" axis="1 0 0"/><geom size=".1"/>
    <body name="hand" pos="0 0 1"><joint name="h" type="hinge" axis="0 1 0"/><geom size=".1"/>
      <site name="tip" pos="1 0 0"/></body></body>
</worldbody></mujoco>"""


def test_fk_joints_handles_freejoint(tmp_path: Path) -> None:
    xml = tmp_path / "free.xml"
    xml.write_text(FREE_XML)
    fk = ShadowKinematics(xml, ["tip"], ["gx", "h"])  # qpos is [box 7 values, gx, h]: names, not qpos[:2]
    assert np.allclose(fk([0.5, 0.0])["tip"], (1.5, 0.0, 1.0))
    assert np.allclose(fk([0.0, 0.0])["tip"], (1.0, 0.0, 1.0))  # box pose never leaks into the arm
    with pytest.raises(ValueError):
        ShadowKinematics(xml, ["tip"])([0.5, 0.0])  # no fk_joints with nq != len(q): refused, not guessed
    with pytest.raises(ValueError):
        ShadowKinematics(xml, ["tip"], ["box_free"])  # multi-dof joints cannot be driven by one number


def test_fk_bad_names() -> None:
    with pytest.raises(ValueError):
        ShadowKinematics(ARM.xml_path, ["nope"])
    with pytest.raises(ValueError):
        ShadowKinematics(ARM.xml_path, ["ee"], ["nope"])
    with pytest.raises(ValueError):
        ShadowKinematics(ARM.xml_path, [])


# --- envelope checks ----------------------------------------------------------------------------------------------

def test_measured_floor_and_workspace_trip() -> None:
    env = SafetyEnvelope(pos_cfg(), 2, fk=fk_line)
    assert env.filter([0.0, 0.0], st((0.0, 0.0)), 0.0) == [0.0, 0.0]
    env.filter([0.0, 0.0], st((0.0, -0.6)), 0.02)
    assert env.trip_reason == "safety_floor"
    env = SafetyEnvelope(pos_cfg(table_z=None), 2, fk=fk_line)
    env.filter([0.0, 0.0], st((1.5, 0.0)), 0.0)
    assert env.trip_reason == "safety_workspace"


def test_floor_checked_on_initial_measured_state() -> None:
    env = SafetyEnvelope(pos_cfg(), 2, fk=fk_line)
    env.filter([0.0, 0.0], st((0.0, -0.9)), 0.0)
    assert env.trip_reason == "safety_floor" and env.summary().total_steps == 0


def test_target_lookahead_trips_before_motion() -> None:
    env = SafetyEnvelope(pos_cfg(check_target_fk=True), 2, fk=fk_line)
    out = env.filter([0.0, -0.8], st((0.0, 0.0)), 0.0)  # measured pose is fine, the commanded target is not
    assert env.trip_reason == "safety_floor" and "target" in env.trip_message
    assert out == [0.0, 0.0]  # hold measured q, not the bad target


def test_target_is_checked_after_clamping() -> None:
    cfg = pos_cfg(check_target_fk=True, max_relative_target=0.1)
    env = SafetyEnvelope(cfg, 2, fk=fk_line)
    out = env.filter([0.0, -0.8], st((0.0, 0.0)), 0.0)  # clamped to -0.1: safe
    assert not env.tripped and out == pytest.approx([0.0, -0.1])


def test_without_lookahead_target_not_checked() -> None:
    env = SafetyEnvelope(pos_cfg(), 2, fk=fk_line)
    env.filter([0.0, -0.8], st((0.0, 0.0)), 0.0)
    assert not env.tripped


def test_final_step_violation_not_accepted_as_pass() -> None:
    env = SafetyEnvelope(pos_cfg(), 2, fk=fk_line)
    assert env.check_state(st((0.0, -0.9)), 1.0) is False
    assert env.trip_reason == "safety_floor"


@pytest.mark.parametrize("fk", [lambda q: 1 / 0 * q, lambda q: {"ee": (float("nan"), 0, 0)}, lambda q: {}, lambda q: {"ee": (1, 2)}])
def test_broken_fk_trips_nonfinite(fk) -> None:
    env = SafetyEnvelope(pos_cfg(), 2, fk=fk)
    env.filter([0.0, 0.0], st(), 0.0)
    assert env.trip_reason == "safety_nonfinite"


def test_missing_q_trips() -> None:
    env = SafetyEnvelope(pos_cfg(), 2, fk=fk_line)
    env.filter([0.0, 0.0], {"qd": [0, 0]}, 0.0)
    assert env.trip_reason == "safety_nonfinite"


# --- episodes: reference passes, demos trip -----------------------------------------------------------------------

@pytest.mark.parametrize("seed", range(5))
def test_reference_has_zero_trips(tmp_path: Path, seed: int) -> None:
    r = run_episode(ARM, ARM.reference_path, seed, False, tmp_path)
    assert r.passed and r.safety["trip_reason"] is None


# 15 N·m down: the arm swings through the table plane. 15 N·m up: it goes over and leaves the box behind the base.
@pytest.mark.parametrize("torque,code", [(-15.0, "safety_floor"), (15.0, "safety_workspace")])
def test_bad_controllers_trip(tmp_path: Path, torque: float, code: str) -> None:
    r = run_episode(ARM, write(tmp_path, f"def control(obs, t):\n    return [{torque}, 0.0]\n"), 0, False, tmp_path / "o")
    assert not r.passed and r.failure_reason == code


# --- torque off on every exit path --------------------------------------------------------------------------------

def write(tmp_path: Path, src: str) -> Path:
    p = tmp_path / "c.py"
    p.write_text(src)
    return p


def test_torque_off_on_normal_exit(tmp_path: Path) -> None:
    be = FakeBackend(2, q0=Q0)
    r = run_episode(ARM, write(tmp_path, "def control(obs, t):\n    return [0.0, 0.0]\n"), 0, False, tmp_path, backend=be)
    assert r.failure_reason == "timeout"
    assert be.torque_off_calls >= 1 and be.events[-1] == "torque_off"


def test_torque_off_immediately_on_trip(tmp_path: Path) -> None:
    be = FakeBackend(2, q0=Q0)
    r = run_episode(ARM, write(tmp_path, "def control(obs, t):\n    return [float('nan'), 0.0]\n"), 0, False, tmp_path, backend=be)
    assert r.failure_reason == "safety_nonfinite"
    assert "apply" not in be.events and "torque_off" in be.events
    assert be.events.index("torque_off") == be.events.index("observe") + 1  # right after the trip, nothing in between


def test_torque_off_on_controller_crash(tmp_path: Path) -> None:
    be = FakeBackend(2, q0=Q0)
    r = run_episode(ARM, write(tmp_path, "def control(obs, t):\n    raise RuntimeError('x')\n"), 0, False, tmp_path, backend=be)
    assert r.failure_reason == "controller_exception" and be.torque_off_calls >= 1


def test_torque_off_on_jail_kill(tmp_path: Path) -> None:
    be = FakeBackend(2, q0=Q0)
    src = "import os, signal\ndef control(obs, t):\n    os.kill(os.getpid(), signal.SIGKILL)\n"
    r = run_episode(ARM, write(tmp_path, src), 0, False, tmp_path, backend=be)
    assert not r.passed and r.failure_reason and be.torque_off_calls >= 1


def test_torque_off_on_watchdog_timeout(tmp_path: Path) -> None:
    be = FakeBackend(2, q0=Q0)
    src = "import time\ndef control(obs, t):\n    time.sleep(5)\n    return [0.0, 0.0]\n"
    r = run_episode(ARM, write(tmp_path, src), 0, False, tmp_path, backend=be)
    assert r.failure_reason == "safety_watchdog" and be.torque_off_calls >= 1


def test_torque_off_on_startup_failure(tmp_path: Path) -> None:
    class Boom(FakeBackend):
        def observe(self):
            raise OSError("encoder read failed")

    be = Boom(2, q0=Q0)
    with pytest.raises(OSError):
        run_episode(ARM, write(tmp_path, "def control(obs, t):\n    return [0.0, 0.0]\n"), 0, False, tmp_path, backend=be)
    assert be.torque_off_calls >= 1


def test_torque_off_on_wall_clock_timeout(tmp_path: Path, monkeypatch) -> None:
    import robocoder.episode as ep

    monkeypatch.setattr(ep, "WALL_LIMIT_S", 0.3)
    be = FakeBackend(2, q0=Q0, on_step=lambda b: __import__("time").sleep(0.05))
    r = run_episode(ARM, write(tmp_path, "def control(obs, t):\n    return [0.0, 0.0]\n"), 0, False, tmp_path, backend=be)
    assert r.failure_reason == "wall_timeout" and be.torque_off_calls >= 1


def test_torque_off_is_idempotent_and_recorded() -> None:
    be = FakeBackend(2, q0=Q0)
    be.torque_off()
    be.torque_off()
    assert be.torque_off_calls == 2 and be.torque_is_off
    mb = MujocoBackend(ARM)
    mb.reset(0)
    mb.apply([5.0, 5.0])
    mb.torque_off()
    mb.torque_off()
    assert not mb.data.ctrl.any()


# --- SIGINT -------------------------------------------------------------------------------------------------------

def test_sigint_estop_trips_and_restores_handler(tmp_path: Path) -> None:
    before = signal.getsignal(signal.SIGINT)
    be = FakeBackend(2, q0=Q0, on_step=lambda b: os.kill(os.getpid(), signal.SIGINT) if b.steps == 3 else None)
    r = run_episode(ARM, write(tmp_path, "def control(obs, t):\n    return [0.0, 0.0]\n"), 0, False, tmp_path, backend=be)
    assert r.failure_reason == "safety_estop" and r.steps == 3
    assert be.torque_off_calls >= 1
    assert signal.getsignal(signal.SIGINT) is before


def test_second_sigint_raises_and_still_cuts_torque(tmp_path: Path) -> None:
    def hit(b):
        if b.steps >= 2:
            os.kill(os.getpid(), signal.SIGINT)

    be = FakeBackend(2, q0=Q0, on_step=hit)
    src = write(tmp_path, "def control(obs, t):\n    return [0.0, 0.0]\n")
    # the first SIGINT latches; the envelope trips on the next filter and the loop exits before a second arrives
    r = run_episode(ARM, src, 0, False, tmp_path, backend=be)
    assert r.failure_reason == "safety_estop"
    with SigintEstop() as s:
        os.kill(os.getpid(), signal.SIGINT)
        assert s()
        with pytest.raises(KeyboardInterrupt):
            os.kill(os.getpid(), signal.SIGINT)


def _fire_sigint_when_armed(delay: float) -> threading.Timer:
    """SIGINT `delay` s after SigintEstop has replaced the default handler (never before: that would raise)."""

    def fire() -> None:
        while signal.getsignal(signal.SIGINT) is signal.default_int_handler:
            time.sleep(0.005)
        time.sleep(delay)
        os.kill(os.getpid(), signal.SIGINT)

    timer = threading.Timer(0, fire)
    timer.daemon = True
    timer.start()
    return timer


def test_sigint_during_controller_startup_stops_promptly(tmp_path: Path) -> None:
    import time

    be = FakeBackend(2, q0=Q0)
    src = write(tmp_path, "import time\ntime.sleep(30)\ndef control(obs, t):\n    return [0.0, 0.0]\n")
    timer = _fire_sigint_when_armed(0.1)
    start = time.monotonic()
    try:
        r = run_episode(ARM, src, 0, False, tmp_path, backend=be)
    finally:
        timer.cancel()
    assert time.monotonic() - start < 2.0
    assert r.failure_reason == "safety_estop"
    assert be.torque_off_calls >= 1


def test_sigint_during_blocked_step_stops_promptly(tmp_path: Path) -> None:
    import time

    src = write(
        tmp_path,
        "import time\ndef control(obs, t):\n    if t >= 0.04:\n        time.sleep(30)\n    return [0.0, 0.0]\n",
    )
    sent: list[float] = []

    def fire() -> None:
        sent.append(time.monotonic())
        os.kill(os.getpid(), signal.SIGINT)

    # the controller blocks from t=0.04 (step 2); SIGINT lands 0.1 s later, mid-step
    timers: list[threading.Timer] = []

    def on_step(b: FakeBackend) -> None:
        if b.steps == 2:
            timers.append(threading.Timer(0.1, fire))
            timers[-1].start()

    be = FakeBackend(2, q0=Q0, on_step=on_step)
    # a long watchdog so only the e-stop (not the step timeout) can end the blocked step quickly
    from dataclasses import replace

    real = task_safety_config(ARM)
    import robocoder.episode as episode

    orig = episode.task_safety_config
    episode.task_safety_config = lambda t: replace(real, watchdog_s=10.0)
    try:
        r = run_episode(ARM, src, 0, False, tmp_path, backend=be)
    finally:
        episode.task_safety_config = orig
        for t in timers:
            t.cancel()
    done = time.monotonic()
    assert sent and done - sent[0] < 1.0
    assert r.failure_reason == "safety_estop"
    assert be.torque_off_calls >= 1


def test_sigint_estop_off_main_thread_is_inert() -> None:
    before = signal.getsignal(signal.SIGINT)
    seen = {}

    def work():
        with SigintEstop() as s:
            seen["flag"] = s()
            seen["handler"] = signal.getsignal(signal.SIGINT)

    th = threading.Thread(target=work)
    th.start()
    th.join()
    assert seen["flag"] is False and seen["handler"] is before


def test_reference_zero_trips_30_seeds(tmp_path: Path) -> None:
    from robocoder.episode import evaluate

    report = evaluate(ARM, ARM.reference_path, list(range(30)), tmp_path, render=False)
    assert report.passed and all(r.safety["trip_reason"] is None for r in report.seeds)


# --- review fixes (r3b-agy-review findings 1-4) -------------------------------------------------------------------

def test_torque_off_on_config_error(tmp_path: Path, monkeypatch) -> None:
    def boom(task):
        raise ValueError("bad safety.toml")

    monkeypatch.setattr("robocoder.episode.task_safety_config", boom)
    be = FakeBackend(2, q0=Q0)
    with pytest.raises(ValueError):
        run_episode(ARM, write(tmp_path, "def control(obs, t):\n    return [0.0, 0.0]\n"), 0, False, tmp_path, backend=be)
    assert be.torque_off_calls >= 1


def test_torque_off_on_fk_construction_error(tmp_path: Path, monkeypatch) -> None:
    def boom(*a, **k):
        raise ValueError("kinematics: no site")

    monkeypatch.setattr("robocoder.episode.ShadowKinematics", boom)
    be = FakeBackend(2, q0=Q0)
    with pytest.raises(ValueError):
        run_episode(ARM, write(tmp_path, "def control(obs, t):\n    return [0.0, 0.0]\n"), 0, False, tmp_path, backend=be)
    assert be.torque_off_calls >= 1


def test_fk_omitting_a_declared_site_fails_closed() -> None:
    env = SafetyEnvelope(pos_cfg(fk_sites=["ee", "elbow"]), 2, fk=lambda q: {"ee": (0.0, 0.0, 0.0)})
    env.filter([0.0, 0.0], st(), 0.0)
    assert env.trip_reason == "safety_nonfinite"


def test_check_state_honours_latched_estop() -> None:
    flag = {"on": False}
    env = SafetyEnvelope(pos_cfg(), 2, lambda: flag["on"], fk_line)
    flag["on"] = True
    assert env.check_state(st(), 1.0) is False
    assert env.trip_reason == "safety_estop"


def _terminal_task(status: str, reason):
    import dataclasses

    from robocoder.types import Verdict

    return dataclasses.replace(
        ARM, check=lambda h: Verdict(status, reason, "x", {}) if len(h) >= 3 else Verdict("running", None, "", {})
    )


def test_sigint_on_final_passing_step_is_not_a_pass(tmp_path: Path) -> None:
    be = FakeBackend(2, q0=Q0, on_step=lambda b: os.kill(os.getpid(), signal.SIGINT) if b.steps == 2 else None)
    src = write(tmp_path, "def control(obs, t):\n    return [0.0, 0.0]\n")
    r = run_episode(_terminal_task("passed", None), src, 0, False, tmp_path, backend=be)
    assert not r.passed and r.failure_reason == "safety_estop"


def test_final_step_trip_wins_over_timeout(tmp_path: Path) -> None:
    be = FakeBackend(2, q0=Q0, on_step=lambda b: setattr(b, "q", [-1.57, 0.0]) if b.steps == 2 else None)
    src = write(tmp_path, "def control(obs, t):\n    return [0.0, 0.0]\n")
    r = run_episode(_terminal_task("failed", "timeout"), src, 0, False, tmp_path, backend=be)
    assert r.failure_reason == "safety_floor"


def test_sigint_during_blocked_step_is_estop_not_watchdog(tmp_path: Path) -> None:
    src = write(tmp_path, "import time\ndef control(obs, t):\n    time.sleep(2.0)\n    return [0.0, 0.0]\n")
    timer = threading.Timer(0.1, lambda: os.kill(os.getpid(), signal.SIGINT))
    timer.start()
    try:
        r = run_episode(ARM, src, 0, False, tmp_path, backend=FakeBackend(2, q0=Q0))
    finally:
        timer.cancel()
    assert r.failure_reason == "safety_estop"


def test_external_estop_aborts_blocked_step_as_estop_not_watchdog(tmp_path: Path) -> None:
    import time

    src = write(tmp_path, "import time\ndef control(obs, t):\n    time.sleep(30)\n    return [0.0, 0.0]\n")
    start = time.monotonic()
    r = run_episode(ARM, src, 0, False, tmp_path, estop=lambda: True, backend=FakeBackend(2, q0=Q0))
    assert r.failure_reason == "safety_estop" and time.monotonic() - start < 2.0


def test_external_estop_aborts_controller_startup(tmp_path: Path) -> None:
    import time

    src = write(tmp_path, "import time\ntime.sleep(30)\ndef control(obs, t):\n    return [0.0, 0.0]\n")
    start = time.monotonic()
    r = run_episode(ARM, src, 0, False, tmp_path, estop=lambda: True, backend=FakeBackend(2, q0=Q0))
    assert r.failure_reason == "safety_estop" and time.monotonic() - start < 2.0


def test_safety_watchdog_passes_tight_wall_backstop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import robocoder.episode as episode
    from dataclasses import replace

    seen: dict = {}
    real_cp = episode.ControllerProcess

    class Spy(real_cp):
        def __init__(self, *a, **kw):
            seen.update(kw)
            super().__init__(*a, **kw)

    monkeypatch.setattr(episode, "ControllerProcess", Spy)
    real = task_safety_config(ARM)
    monkeypatch.setattr(episode, "task_safety_config", lambda t: replace(real, watchdog_s=0.3))
    run_episode(ARM, write(tmp_path, "def control(obs, t):\n    return [0.0, 0.0]\n"), 0, False, tmp_path, backend=FakeBackend(2, q0=Q0))
    assert seen["step_timeout"] == 0.3
    assert seen["step_wall_backstop"] == pytest.approx(1.2)
