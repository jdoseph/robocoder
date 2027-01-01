from pathlib import Path

import pytest

from robocoder.sandbox import ControllerFailure, ControllerProcess, isolation_mode, process_tree_cpu


def run_controller(tmp_path: Path, source: str, action_dim: int = 1, steps: int = 3) -> ControllerFailure | list[float]:
    path = tmp_path / "controller.py"
    path.write_text(source)
    try:
        with ControllerProcess(path, action_dim, wall_limit=20.0) as proc:
            proc.reset(0)
            action: list[float] = []
            for k in range(steps):
                action = proc.step({"x": 1.0, "v": [1.0, 2.0]}, k * 0.02)
            return action
    except ControllerFailure as failure:
        return failure


def failure_reason(tmp_path: Path, source: str, **kwargs: int) -> str:
    result = run_controller(tmp_path, source, **kwargs)
    assert isinstance(result, ControllerFailure), f"expected a failure, got action {result}"
    return result.reason


def test_valid_controller_returns_action(tmp_path: Path) -> None:
    source = "import math\nimport numpy as np\ndef control(obs, t):\n    return [obs['x'] + float(np.sum(obs['v']))]\n"
    assert run_controller(tmp_path, source) == [4.0]


def test_reset_hook_and_module_state(tmp_path: Path) -> None:
    source = "n = 0\ndef reset(seed):\n    global n\n    n = 10 + seed\ndef control(obs, t):\n    global n\n    n += 1\n    return [n]\n"
    assert run_controller(tmp_path, source, steps=3) == [13.0]


def test_numpy_array_action_is_accepted(tmp_path: Path) -> None:
    assert run_controller(tmp_path, "import numpy as np\ndef control(obs, t):\n    return np.array([0.5, 1.5])\n", 2) == [0.5, 1.5]


def test_infinite_loop_is_step_timeout(tmp_path: Path) -> None:
    assert failure_reason(tmp_path, "def control(obs, t):\n    while True:\n        pass\n") == "step_timeout"


def test_memory_hog_is_memory_limit(tmp_path: Path) -> None:
    source = "def control(obs, t):\n    return [len(bytearray(2 * 1024**3))]\n"
    assert failure_reason(tmp_path, source) == "memory_limit"


def test_mujoco_import_is_blocked(tmp_path: Path) -> None:
    result = run_controller(tmp_path, "import mujoco\ndef control(obs, t):\n    return [0]\n")
    assert isinstance(result, ControllerFailure)
    assert result.reason == "controller_import_error"
    assert "not allowed" in result.message


def test_robocoder_import_is_blocked(tmp_path: Path) -> None:
    assert failure_reason(tmp_path, "import robocoder.types\ndef control(obs, t):\n    return [0]\n") == "controller_import_error"


@pytest.mark.parametrize(
    "body",
    [
        "import socket\n    socket.socket().connect(('127.0.0.1', 9))",
        "import os\n    os.system('true')",
        "import subprocess\n    subprocess.Popen(['true'])",
        "import os\n    os.fork()",
    ],
)
def test_forbidden_operations_are_sandbox_violations(tmp_path: Path, body: str) -> None:
    assert failure_reason(tmp_path, f"def control(obs, t):\n    {body}\n    return [0]\n") == "sandbox_violation"


def test_swallowed_violation_is_still_reported(tmp_path: Path) -> None:
    source = "import os\ndef control(obs, t):\n    try:\n        os.system('true')\n    except BaseException:\n        pass\n    return [0]\n"
    assert failure_reason(tmp_path, source) == "sandbox_violation"


def test_print_does_not_break_protocol(tmp_path: Path) -> None:
    source = "import sys\ndef control(obs, t):\n    print('hello')\n    sys.stdout.write('{\"ok\": false}\\n')\n    return [2.0]\n"
    assert run_controller(tmp_path, source) == [2.0]


@pytest.mark.parametrize(
    "returned",
    ["[0.0, 1.0]", "[]", "[float('nan')]", "[float('inf')]", "['a']", "None", "[True]", "{'a': 1}"],
)
def test_bad_actions(tmp_path: Path, returned: str) -> None:
    assert failure_reason(tmp_path, f"def control(obs, t):\n    return {returned}\n") == "bad_action"


def test_syntax_error_is_import_error(tmp_path: Path) -> None:
    assert failure_reason(tmp_path, "def control(obs, t)\n    return [0]\n") == "controller_import_error"


def test_missing_control_function_is_import_error(tmp_path: Path) -> None:
    assert failure_reason(tmp_path, "x = 1\n") == "controller_import_error"


def test_exception_reports_traceback_tail(tmp_path: Path) -> None:
    result = run_controller(tmp_path, "def control(obs, t):\n    return [1 / 0]\n")
    assert isinstance(result, ControllerFailure)
    assert result.reason == "controller_exception"
    assert "ZeroDivisionError" in result.message
    assert "ZeroDivisionError" in result.traceback_tail
    assert "controller.py" in result.traceback_tail


def test_isolation_mode_is_reported() -> None:
    assert isolation_mode() in {"bwrap+audit_hook", "unshare+audit_hook", "audit_hook"}


def test_relative_controller_path_resolves(tmp_path, monkeypatch):
    from robocoder.episode import evaluate
    from robocoder.tasks import get_task

    task = get_task("arm_reach")
    ref = Path(__file__).resolve().parents[1] / "robocoder" / "tasks" / "arm_reach" / "reference_controller.py"
    (tmp_path / "controller.py").write_text(ref.read_text())
    monkeypatch.chdir(tmp_path)
    report = evaluate(task, Path("controller.py"), seeds=[0], out_dir=tmp_path / "out", render=False)
    assert report.passed


def test_starved_controller_is_not_a_step_timeout(tmp_path: Path) -> None:
    # SIGSTOP the whole tree for 0.4 s (>> step_timeout): it used ~no CPU, so it was starved, not slow.
    import os
    import signal
    import threading

    path = tmp_path / "controller.py"
    path.write_text("def control(obs, t):\n    return [0.5]\n")
    with ControllerProcess(path, 1, wall_limit=20.0, step_timeout=0.1) as proc:
        proc.reset(0)
        pids = list(process_tree_cpu(proc._proc.pid))
        for pid in pids:
            os.kill(pid, signal.SIGSTOP)
        threading.Timer(0.4, lambda: [os.kill(pid, signal.SIGCONT) for pid in pids]).start()
        assert proc.step({}, 0.0) == [0.5]


def test_starved_step_in_long_episode_is_not_a_step_timeout(tmp_path: Path) -> None:
    # Regression: the per-request CPU baseline must include the python child (bwrap forks it), otherwise the
    # controller's CUMULATIVE CPU is charged to the starved step.
    import os
    import signal
    import threading

    path = tmp_path / "controller.py"
    path.write_text(
        "import time\n"
        "def control(obs, t):\n"
        "    if obs.get('burn'):\n"
        "        x = time.process_time()\n"
        "        while time.process_time() - x < 0.04:\n"
        "            pass\n"
        "    return [0.0]\n"
    )
    # Determinism: the default wall backstop (max(10*step_timeout, 2 s)) is a wall-clock budget the SIGCONT timer
    # races on a loaded box, and the episode wall_limit races the 40 warm-up steps. This test is about CPU
    # accounting, so take both wall budgets out of play; only the 0.3 s CPU limit and the 0.3 s step deadline remain.
    with ControllerProcess(path, 1, wall_limit=600.0, step_timeout=0.3, step_wall_backstop=300.0) as proc:
        proc.reset(0)
        for k in range(40):  # ~1.6 s cumulative CPU over many fast steps
            proc.step({"burn": True}, k * 0.01)
        pids = list(process_tree_cpu(proc._proc.pid))
        for pid in pids:
            os.kill(pid, signal.SIGSTOP)
        threading.Timer(0.8, lambda: [os.kill(pid, signal.SIGCONT) for pid in pids]).start()
        assert proc.step({"burn": False}, 1.0) == [0.0]


def test_cpu_burning_controller_times_out_promptly(tmp_path: Path) -> None:
    import time

    path = tmp_path / "controller.py"
    path.write_text("def control(obs, t):\n    while True:\n        pass\n")
    start = time.monotonic()
    with pytest.raises(ControllerFailure) as info, ControllerProcess(path, 1, wall_limit=20.0, step_timeout=0.2) as proc:
        proc.reset(0)
        proc.step({}, 0.0)
    assert info.value.reason == "step_timeout"
    assert time.monotonic() - start < 2.5


def test_sleeping_controller_times_out_at_the_wall_backstop(tmp_path: Path) -> None:
    import time

    path = tmp_path / "controller.py"
    path.write_text("import time\ndef control(obs, t):\n    time.sleep(30)\n    return [0.0]\n")
    with pytest.raises(ControllerFailure) as info, ControllerProcess(
        path, 1, wall_limit=20.0, step_timeout=0.1, step_wall_backstop=0.8
    ) as proc:
        proc.reset(0)
        start = time.monotonic()
        proc.step({}, 0.0)
    assert info.value.reason == "step_timeout"
    assert "backstop" in info.value.message
    assert 0.7 < time.monotonic() - start < 3


def _sleeper(tmp_path: Path, import_sleep: float = 0.0) -> Path:
    path = tmp_path / "controller.py"
    path.write_text(f"import time\ntime.sleep({import_sleep})\ndef control(obs, t):\n    time.sleep(30)\n    return [0.0]\n")
    return path


def test_backstop_smaller_than_step_limit_is_honoured(tmp_path: Path) -> None:
    import time

    path = _sleeper(tmp_path)
    with pytest.raises(ControllerFailure) as info, ControllerProcess(
        path, 1, wall_limit=20.0, step_timeout=3.0, step_wall_backstop=0.4
    ) as proc:
        proc.reset(0)
        start = time.monotonic()
        proc.step({}, 0.0)
    assert info.value.reason == "step_timeout"
    assert time.monotonic() - start < 1.5


def test_unreadable_proc_backstop_expiry_names_the_backstop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ControllerProcess, "_cpu_used", lambda self, base: None)
    path = _sleeper(tmp_path)
    with pytest.raises(ControllerFailure) as info, ControllerProcess(
        path, 1, wall_limit=20.0, step_timeout=3.0, step_wall_backstop=0.2
    ) as proc:
        proc.reset(0)
        proc.step({}, 0.0)
    assert info.value.reason == "step_timeout"
    assert "wall backstop" in info.value.message
    assert "0.2 s" in info.value.message
    assert "did not respond within 3 s" not in info.value.message


def test_startup_is_not_limited_by_the_step_backstop(tmp_path: Path) -> None:
    path = _sleeper(tmp_path, import_sleep=1.0)
    with ControllerProcess(path, 1, wall_limit=20.0, step_timeout=0.1, step_wall_backstop=0.3) as proc:
        proc.reset(0)


def test_startup_that_never_replies_fails_at_start_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    import robocoder.sandbox as sb

    monkeypatch.setattr(sb, "START_TIMEOUT", 1.0)
    path = _sleeper(tmp_path, import_sleep=30.0)
    start = time.monotonic()
    with pytest.raises(ControllerFailure) as info, ControllerProcess(path, 1, wall_limit=20.0, step_timeout=0.1, step_wall_backstop=5.0):
        pass
    assert info.value.reason == "step_timeout"
    assert 0.8 < time.monotonic() - start < 4


def test_abort_wins_over_starved_cpu_check_and_no_duplicate_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    path = _sleeper(tmp_path)
    calls: list[float] = []
    t0 = [0.0]

    def fake_used(self, base):  # first call: starved (0 CPU); later calls would claim the limit was exceeded
        calls.append(time.monotonic())
        return 0.0 if len(calls) == 1 else 999.0

    monkeypatch.setattr(ControllerProcess, "_cpu_used", fake_used)
    with pytest.raises(ControllerFailure) as info, ControllerProcess(
        path, 1, wall_limit=20.0, step_timeout=0.2, step_wall_backstop=3.0, abort=lambda: bool(calls) and time.monotonic() > calls[0] + 0.03
    ) as proc:
        proc.reset(0)
        proc.step({}, 0.0)
    assert info.value.reason == "aborted"
    assert len(calls) == 1


def test_cpu_used_compares_tree_totals(monkeypatch: pytest.MonkeyPatch) -> None:
    import robocoder.sandbox as sb

    proc = ControllerProcess.__new__(ControllerProcess)

    class P:
        pid = 1

    proc._proc = P()
    proc._cpu_pids = []
    # child 2 (0.5 s) was reaped during the step: its CPU moved into pid 1's cutime
    monkeypatch.setattr(sb, "process_tree_cpu", lambda root: {1: 1.6})
    assert proc._cpu_used({1: 1.0, 2: 0.5}) == pytest.approx(0.1)
    monkeypatch.setattr(sb, "process_tree_cpu", lambda root: {1: 1.0, 3: 0.2})  # new pid counts fully
    assert proc._cpu_used({1: 1.0}) == pytest.approx(0.2)


def test_set_limits_clamps_to_stricter_outer_hard_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """When an outer container/ulimit enforces a tighter hard limit, set_limits clamps instead of raising ValueError."""
    import importlib.util
    import resource

    host_path = Path(__file__).resolve().parents[1] / "robocoder" / "controller_host.py"
    spec = importlib.util.spec_from_file_location("_test_controller_host_limits", host_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    hard_limits = {
        resource.RLIMIT_AS: (512 * 2**20, 512 * 2**20),
        resource.RLIMIT_CPU: (10, 10),
        resource.RLIMIT_NOFILE: (32, 32),
        resource.RLIMIT_FSIZE: (2**20, 2**20),
    }
    applied: dict[int, tuple[int, int]] = {}

    def fake_getrlimit(res: int) -> tuple[int, int]:
        return hard_limits[res]

    def fake_setrlimit(res: int, lim: tuple[int, int]) -> None:
        _, h = hard_limits[res]
        if lim[0] > h or lim[1] > h:
            raise ValueError("not allowed to raise maximum limit")
        applied[res] = lim

    monkeypatch.setattr(mod.resource, "getrlimit", fake_getrlimit)
    monkeypatch.setattr(mod.resource, "setrlimit", fake_setrlimit)
    mod.set_limits(30.0)
    assert applied == {
        resource.RLIMIT_AS: (512 * 2**20, 512 * 2**20),
        resource.RLIMIT_CPU: (10, 10),
        resource.RLIMIT_NOFILE: (32, 32),
        resource.RLIMIT_FSIZE: (2**20, 2**20),
    }


def test_cap_memory_darwin_baseline_enforces_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """On macOS arm64 where RLIMIT_AS rejects values below baseline VSZ (~392 GiB), _cap_memory caps at baseline + 1 GiB."""
    import importlib.util
    import resource

    host_path = Path(__file__).resolve().parents[1] / "robocoder" / "controller_host.py"
    spec = importlib.util.spec_from_file_location("_test_controller_host_darwin", host_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    vsz = 392 * 2**30
    final: list[tuple[int, int]] = []

    monkeypatch.setattr(mod.sys, "platform", "darwin")
    monkeypatch.setattr(mod.resource, "getrlimit", lambda r: (resource.RLIM_INFINITY, resource.RLIM_INFINITY))

    def fake_setrlimit(res: int, lim: tuple[int, int]) -> None:
        if lim[0] < vsz:
            raise ValueError("current limit exceeds maximum limit")
        final.append(lim)

    monkeypatch.setattr(mod.resource, "setrlimit", fake_setrlimit)
    mod._cap_memory(2**30)
    soft, hard = final[-1]
    assert soft == hard
    assert vsz + 2**30 <= soft <= vsz + 2**30 + 64 * 2**20


def test_kill_group_ignores_eperm_on_exited_process_group(monkeypatch: pytest.MonkeyPatch) -> None:
    """macOS returns EPERM (PermissionError) from killpg on an exited/zombie process group; cleanup must not crash."""
    import os
    from robocoder.agents import base

    def fake_killpg(pgid: int, sig: int) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "killpg", fake_killpg)
    proc = ControllerProcess.__new__(ControllerProcess)
    proc._pgid = 999999
    proc._kill_group()
    assert proc._pgid is None
    base._kill_group(999999)
