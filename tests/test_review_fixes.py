import os
import time
from pathlib import Path

import pytest

from robocoder.sandbox import ControllerFailure, ControllerProcess
from tests.test_sandbox import failure_reason, run_controller


def test_import_blocker_cannot_be_removed(tmp_path: Path) -> None:
    source = "import sys\nsys.meta_path[:] = [f for f in sys.meta_path if type(f).__name__ != 'ModuleBlocker']\nimport robocoder\ndef control(obs, t):\n    return [0]\n"
    result = run_controller(tmp_path, source)
    assert isinstance(result, ControllerFailure)
    assert result.reason == "controller_import_error"


def test_audit_state_cannot_be_edited_via_main(tmp_path: Path) -> None:
    source = (
        "import sys, os\nm = sys.modules['__main__']\n"
        "for name in ('FORBIDDEN_EVENTS', 'violations'):\n"
        "    getattr(m, name, set()).clear()\n"
        "m.audit = lambda *a: None\n"
        "def control(obs, t):\n    os.system('true')\n    return [0]\n"
    )
    assert failure_reason(tmp_path, source) == "sandbox_violation"


def test_child_cwd_holds_only_a_copy_of_the_controller(tmp_path: Path) -> None:
    (tmp_path / "scene.xml").write_text("<mujoco/>")
    result = run_controller(tmp_path, "import os\ndef control(obs, t):\n    return [float(len(os.listdir('.')))]\n")
    assert result == [1.0]


@pytest.mark.parametrize("victim", ["scene.xml", "controller.py", "results/run.json"])
def test_controller_cannot_write_outside_its_cwd(tmp_path: Path, victim: str) -> None:
    target = tmp_path / victim
    target.parent.mkdir(exist_ok=True)
    body = f"open({str(target)!r}, 'w').write('tampered')"
    path = tmp_path / "controller.py"
    path.write_text(f"def control(obs, t):\n    {body}\n    return [0]\n")
    if victim != "controller.py":
        target.write_text("original")
    before = target.read_text()
    with pytest.raises(ControllerFailure) as info, ControllerProcess(path, 1, wall_limit=20.0) as proc:
        proc.reset(0)
        proc.step({}, 0.0)
    assert info.value.reason == "sandbox_violation"
    assert target.read_text() == before


@pytest.mark.parametrize("call", ["os.rename('x', {v!r} + '.moved')", "os.remove({v!r})", "os.symlink('x', {v!r} + '.link')"])
def test_controller_cannot_mutate_paths_outside_its_cwd(tmp_path: Path, call: str) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_text("original")
    body = call.format(v=str(victim))
    assert failure_reason(tmp_path, f"import os\ndef control(obs, t):\n    {body}\n    return [0]\n") == "sandbox_violation"
    assert victim.read_text() == "original" and sorted(p.name for p in tmp_path.iterdir()) == ["controller.py", "victim.txt"]


def test_controller_can_write_inside_its_cwd(tmp_path: Path) -> None:
    source = "def control(obs, t):\n    open('scratch.txt', 'w').write('ok')\n    return [float(open('scratch.txt').read() == 'ok')]\n"
    assert run_controller(tmp_path, source) == [1.0]


def test_stderr_log_cannot_be_spoofed_from_cwd(tmp_path: Path) -> None:
    source = "import os\ndef control(obs, t):\n    open('stderr.log', 'w').write('MemoryError')\n    os._exit(1)\n"
    assert failure_reason(tmp_path, source) == "controller_exception"


CLOSE_PIPES = "import os, time\ndef control(obs, t):\n    for fd in range(3, 10):\n        try:\n            os.close(fd)\n        except OSError:\n            pass\n    time.sleep(1000)\n"


def test_closed_ipc_pipe_without_exit_does_not_hang(tmp_path: Path) -> None:
    import signal

    def on_alarm(*_):
        raise TimeoutError("parent hung")

    signal.signal(signal.SIGALRM, on_alarm)
    signal.alarm(20)
    try:
        path = tmp_path / "controller.py"
        path.write_text(CLOSE_PIPES)
        start = time.monotonic()
        with pytest.raises(ControllerFailure), ControllerProcess(path, 1, wall_limit=3.0) as proc:
            proc.reset(0)
            proc.step({}, 0.0)
        assert time.monotonic() - start < 10
    finally:
        signal.alarm(0)


@pytest.mark.parametrize(
    "body",
    [
        "import socket\n    socket.socket(socket.AF_INET, socket.SOCK_DGRAM)",
        "import socket\n    socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)",
        "import socket\n    socket.socketpair()",
        "import socket\n    socket.gethostbyname('localhost')",
        "import _socket\n    _socket.socket()",
    ],
)
def test_socket_creation_is_blocked(tmp_path: Path, body: str) -> None:
    assert failure_reason(tmp_path, f"def control(obs, t):\n    {body}\n    return [0]\n") == "sandbox_violation"


class RecordingAgent:
    name = "recording"
    model = "default"

    def __init__(self) -> None:
        self.workdirs: list[Path] = []

    def write_controller(self, workdir: Path, prompt: str):
        from robocoder.agents.base import AgentCallResult

        self.workdirs.append(workdir)
        log = workdir / "agent.log"
        log.write_text("recorded")
        return AgentCallResult(True, 0.1, log)


def test_attempt_workdir_is_outside_the_repo_and_artifacts_are_copied_back(tmp_path: Path) -> None:
    from robocoder.loop import solve
    from robocoder.tasks import get_task

    repo = Path(__file__).resolve().parents[1]
    agent = RecordingAgent()
    out_dir = tmp_path / "runs"
    solve(get_task("cartpole_balance"), agent, 1, out_dir, render=False)
    [workdir] = agent.workdirs
    assert repo not in workdir.parents and out_dir not in workdir.parents
    assert not workdir.exists()
    saved = out_dir / "attempt_1"
    for name in ("controller.py", "TASK.md", "FEEDBACK.md", "agent.log", "eval/report.json"):
        assert (saved / name).exists(), name


def test_huge_int_action_is_bad_action(tmp_path: Path) -> None:
    assert failure_reason(tmp_path, "def control(obs, t):\n    return [10**400]\n") == "bad_action"


@pytest.mark.parametrize("junk", ["garbage", '{"ok": true}', '{"ok": false}', "[1]", "\\xff\\xfe"])
def test_malformed_reply_is_a_controller_failure(tmp_path: Path, junk: str) -> None:
    write = f"import os\ndef control(obs, t):\n    for fd in range(3, 10):\n        try:\n            os.write(fd, b'{junk}\\n')\n        except OSError:\n            pass\n    import time\n    time.sleep(5)\n    return [0]\n"
    assert failure_reason(tmp_path, write) in {"controller_exception", "bad_action"}


def test_failed_start_leaks_no_tempdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import tempfile

    import robocoder.sandbox as sandbox

    private = tmp_path / "private_tmp"  # own tempdir: scanning the shared system one races with concurrent runs
    private.mkdir()
    monkeypatch.setenv("TMPDIR", str(private))
    monkeypatch.setattr(tempfile, "tempdir", str(private))

    def leftovers() -> set[str]:
        return {p.name for p in private.glob("robocoder_*")}

    def boom(*args, **kwargs):
        raise OSError("no exec")

    monkeypatch.setattr(sandbox.subprocess, "Popen", boom)
    path = tmp_path / "controller.py"
    path.write_text("def control(obs, t):\n    return [0]\n")
    before = leftovers()
    with pytest.raises(OSError), ControllerProcess(path, 1):
        pass
    assert leftovers() == before




def run_step(tmp_path: Path, source: str, wall_limit: float = 6.0, **kwargs: float) -> tuple[ControllerFailure, float]:
    path = tmp_path / "controller.py"
    path.write_text(source)
    start = time.monotonic()
    with pytest.raises(ControllerFailure) as info, ControllerProcess(path, 1, wall_limit=wall_limit, **kwargs) as proc:
        proc.reset(0)
        proc.step({}, 0.0)
    return info.value, time.monotonic() - start


WRITE_ALL = "for fd in range(3, 10):\n            try:\n                os.write(fd, {data})\n            except OSError:\n                pass\n"


def test_dripping_bytes_cannot_extend_the_step_timeout(tmp_path: Path) -> None:
    source = "import os, time\ndef control(obs, t):\n    while True:\n        " + WRITE_ALL.format(data="b'x'") + "        time.sleep(0.1)\n"
    failure, elapsed = run_step(tmp_path, source, step_wall_backstop=1.0)  # the drip burns ~no CPU: the wall backstop is the fixed deadline
    assert failure.reason == "step_timeout"
    assert elapsed < 3


def test_oversized_reply_is_rejected_without_buffering_it_all(tmp_path: Path) -> None:
    source = "import os\ndef control(obs, t):\n    while True:\n        " + WRITE_ALL.format(data="b'x' * 65536")
    failure, elapsed = run_step(tmp_path, source)
    assert failure.reason == "controller_exception"
    assert "reply" in failure.message
    assert elapsed < 3


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ("import os\nos.system('true')\ndef control(obs, t):\n    return [0]\n", "sandbox_violation"),
        ("import os\ntry:\n    os.system('true')\nexcept BaseException:\n    pass\ndef control(obs, t):\n    return [0]\n", "sandbox_violation"),
        ("x = bytearray(2 * 1024**3)\ndef control(obs, t):\n    return [0]\n", "memory_limit"),
        ("raise ValueError('boom')\n", "controller_import_error"),
    ],
)
def test_import_time_failures_are_classified(tmp_path: Path, source: str, reason: str) -> None:
    assert failure_reason(tmp_path, source) == reason


def test_dataclass_with_future_annotations_loads(tmp_path: Path) -> None:
    source = (
        "from __future__ import annotations\nfrom dataclasses import dataclass\n\n@dataclass\nclass Gains:\n    kp: float = 2.0\n\n"
        "def control(obs, t):\n    return [Gains().kp]\n"
    )
    assert run_controller(tmp_path, source) == [2.0]


class ScriptedFileAgent:
    name = "files"
    model = "default"

    def __init__(self, action) -> None:
        self.action = action
        self.calls = 0

    def write_controller(self, workdir: Path, prompt: str):
        from robocoder.agents.base import AgentCallResult

        self.calls += 1
        ok = self.action(workdir, self.calls)
        log = workdir / "agent.log"
        log.write_text("x")
        return AgentCallResult(ok, 0.1, log)


def solve_with(tmp_path: Path, action, attempts: int = 2, task_name: str = "cartpole_balance"):
    from robocoder.loop import solve
    from robocoder.tasks import get_task

    agent = ScriptedFileAgent(action)
    return solve(get_task(task_name), agent, attempts, tmp_path / "runs", render=False)


def test_agent_failure_is_recorded_and_not_evaluated(tmp_path: Path) -> None:
    run = solve_with(tmp_path, lambda workdir, n: False)
    assert not run.solved and run.attempts_used == 0
    assert run.attempts == []
    assert run.stopped_reason == "agent_error"
    assert len(run.agent_errors) == 3
    assert all(e.reason == "agent_failed" for e in run.agent_errors)


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_missing_or_corrupt_controller_does_not_crash_the_loop(tmp_path: Path, damage: str) -> None:
    def action(workdir: Path, n: int) -> bool:
        if damage == "missing":
            (workdir / "controller.py").unlink()
        else:
            (workdir / "controller.py").write_bytes(b"\xff\xfe\x00")
        return True

    run = solve_with(tmp_path, action)
    assert run.attempts_used == 0 and not run.solved
    assert run.attempts == []
    assert run.stopped_reason == "agent_error"
    assert len(run.agent_errors) == 3
    assert all(e.reason == "controller_unreadable" for e in run.agent_errors)


def test_prepare_workdir_tolerates_an_existing_feedback_dir(tmp_path: Path) -> None:
    from robocoder.loop import prepare_workdir, SEEDS
    from robocoder.episode import evaluate
    from robocoder.tasks import get_task

    task = get_task("cartpole_balance")
    controller = tmp_path / "controller.py"
    controller.write_text("def control(obs, t):\n    return [0.0]\n")
    report = evaluate(task, controller, SEEDS[:1], tmp_path / "eval", render=False)
    workdir = tmp_path / "work"
    prepare_workdir(task, workdir, "x", report, tmp_path / "eval")
    prepare_workdir(task, workdir, "x", report, tmp_path / "eval")


def test_heldout_failure_keeps_a_failure_reason(tmp_path: Path) -> None:
    from robocoder.heldout import overfit_arm_reach_source
    from robocoder.tasks import get_task

    source = overfit_arm_reach_source(get_task("arm_reach"))
    run = solve_with(tmp_path, lambda workdir, n: (workdir / "controller.py").write_text(source) and True, 1, "arm_reach")
    assert not run.solved
    assert run.attempts[0].failure_reasons == ["heldout_failed"]
