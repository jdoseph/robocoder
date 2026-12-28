"""#137: a stall of the host must not decide a verdict. A seed that hits a time limit is run again before it counts."""
import os
import signal
from pathlib import Path

import pytest

import robocoder.episode as ep
from robocoder.sandbox import ControllerFailure, ControllerProcess, process_tree_cpu
from robocoder.tasks import get_task

ARM = get_task("arm_reach")
HANG = "import threading\ndef control(obs, t):\n    threading.Event().wait()\n"


def _stall(monkeypatch, runs, at_step=5):
    """Really freeze the controller tree (SIGSTOP) at `at_step` of the given runs, past the 2 s wall backstop."""
    seen = []

    class Stalled(ControllerProcess):
        def __enter__(self):
            seen.append(self)
            self.n, self.k = len(seen), 0
            return super().__enter__()

        def step(self, obs, t):
            if self.n in runs and self.k == at_step:
                for pid in process_tree_cpu(self._proc.pid):
                    os.kill(pid, signal.SIGSTOP)
            self.k += 1
            return super().step(obs, t)

    monkeypatch.setattr(ep, "ControllerProcess", Stalled)
    return seen


def test_one_host_stall_does_not_change_the_verdict_or_the_hashes(tmp_path, monkeypatch):
    clean = ep.evaluate(ARM, ARM.reference_path, [0], tmp_path / "a", render=False).seeds[0]
    seen = _stall(monkeypatch, {1})
    s = ep.evaluate(ARM, ARM.reference_path, [0], tmp_path / "b", render=False).seeds[0]
    assert clean.passed and s.passed, s.message
    assert (s.trajectory_sha256, s.action_log_sha256) == (clean.trajectory_sha256, clean.action_log_sha256)
    assert len(seen) == 2 and "time limit" in s.message  # the discarded run is on record


def test_a_controller_that_hangs_still_fails(tmp_path, monkeypatch):
    seen = _stall(monkeypatch, set())
    path = tmp_path / "controller.py"
    path.write_text(HANG)
    s = ep.evaluate(ARM, path, [0], tmp_path / "o", render=False).seeds[0]
    assert not s.passed and s.failure_reason == "safety_watchdog"
    assert len(seen) == 2  # the same stop twice confirms it


def test_a_slow_controller_still_fails_the_same_cpu_limit(tmp_path):
    path = tmp_path / "controller.py"
    path.write_text("def control(obs, t):\n    while True:\n        pass\n")
    s = ep.evaluate(get_task("cartpole_balance"), path, [0], tmp_path / "o", render=False).seeds[0]
    assert not s.passed and s.failure_reason == "step_timeout" and "within 0.5 s" in s.message


def test_stops_at_different_steps_end_after_three_runs(tmp_path, monkeypatch):
    calls = []

    class Late(ControllerProcess):
        def __enter__(self):
            calls.append(0)
            return super().__enter__()

        def step(self, obs, t):
            calls[-1] += 1
            if calls[-1] > 3 * len(calls):
                raise ControllerFailure("wall_timeout", "cut off")
            return super().step(obs, t)

    monkeypatch.setattr(ep, "ControllerProcess", Late)
    s = ep.evaluate(ARM, ARM.reference_path, [0], tmp_path / "o", render=False).seeds[0]
    assert not s.passed and s.failure_reason == "wall_timeout" and len(calls) == 3


def test_an_estop_after_a_time_limit_prevents_the_confirming_run(tmp_path, monkeypatch):
    runs = []

    class Cut(ControllerProcess):
        def step(self, obs, t):
            runs.append(self)
            raise ControllerFailure("step_timeout", "cut off")

    monkeypatch.setattr(ep, "ControllerProcess", Cut)
    task = get_task("cartpole_balance")
    s = ep.evaluate(task, task.reference_path, [0, 1], tmp_path / "o", render=False, estop=lambda: bool(runs))
    assert len(runs) == 1 and [x.failure_reason for x in s.seeds] == ["step_timeout"]


def test_waiting_is_bounded_by_the_confirming_wall_limit(tmp_path, monkeypatch):
    """A controller that waits without using CPU gets CONFIRM_WALL_SCALE times the wall limit and not more."""
    monkeypatch.setattr(ep, "wall_limit_for", lambda task: 1.0)
    path = tmp_path / "controller.py"
    path.write_text("import threading\ndef control(obs, t):\n    threading.Event().wait(0.4)\n    return [0.0, 0.0]\n")
    s = ep.evaluate(ARM, path, [0], tmp_path / "o", render=False).seeds[0]
    assert not s.passed and s.failure_reason == "wall_timeout" and "4 s wall-clock" in s.message


def test_other_failures_are_not_run_again(tmp_path, monkeypatch):
    seen = _stall(monkeypatch, set())
    path = tmp_path / "controller.py"
    path.write_text("def control(obs, t):\n    return [1 / 0]\n")
    assert not ep.evaluate(ARM, path, [0], tmp_path / "o", render=False).passed
    assert len(seen) == 1


def test_wall_scale_gives_wall_time_but_not_cpu_time(tmp_path):
    path = tmp_path / "controller.py"
    path.write_text("def control(obs, t):\n    while True:\n        pass\n")
    with pytest.raises(ControllerFailure) as info, ControllerProcess(path, 1, 20.0, step_timeout=0.2, wall_scale=4.0) as proc:
        assert proc.wall_limit == 80.0
        assert f" {20.0} " in " ".join(Path(f"/proc/{proc._proc.pid}/cmdline").read_text().split("\0"))  # the CPU rlimit input
        proc.step({}, 0.0)
    assert info.value.reason == "step_timeout" and "0.2 s" in info.value.message
