"""#121/#122: a run worker still inside MuJoCo when the interpreter finalizes segfaults the process (exit 139).

CPython 3.12 ends a daemon thread with pthread_exit() when it asks for the GIL during finalization. In a MuJoCo call that
unwinds through C++ frames and crashes. RunManager must therefore have its worker out of native code before that point."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from robocoder.runs import RunError, RunManager
from tests.fake_llm import FakeTransport
from tests.test_serve_runs import BODY, CANARY

REPO = Path(__file__).resolve().parent.parent
# Registered before robocoder.runs is imported, so it runs after that module's own exit hook.
PRELUDE = """
import atexit, sys, threading, time
from pathlib import Path
mgr = run = None
atexit.register(lambda: print("worker_alive", run.thread.is_alive(), "cancelled", run.cancel.is_set(), flush=True))
from robocoder.runs import RunManager
BODY = {"task_id": "cartpole_balance", "provider": "anthropic", "model": "m", "max_attempts": 1}
KEY = "sk-ant-api03-EXITCANARY0123456789abcdef"
"""


def _exit_with_live_run(tmp_path: Path, script: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": str(REPO), "ROBOCODER_HELDOUT_REPORTS_DIR": str(tmp_path / "heldout")}
    return subprocess.run([sys.executable, "-c", PRELUDE + textwrap.dedent(script), str(tmp_path)], env=env,
                          capture_output=True, text=True, timeout=90)


def test_exit_waits_for_a_worker_inside_mujoco(tmp_path: Path):
    p = _exit_with_live_run(tmp_path, """
        import mujoco
        from types import SimpleNamespace
        inside = threading.Event()

        def solve(task, *args, cancel, **kwargs):  # native code nearly all the time, like an evaluation
            while not cancel.is_set():
                mujoco.MjModel.from_xml_path(str(task.xml_path))
                inside.set()
            return SimpleNamespace(solved=False, attempts_used=0, stopped_reason="cancelled")

        mgr = RunManager(Path(sys.argv[1]), solve_fn=solve)
        run = mgr.start(BODY, KEY)
        assert inside.wait(60)
        """)
    assert (p.returncode, p.stdout.strip()) == (0, "worker_alive False cancelled True"), p.stderr


def test_exit_keeps_temporary_directories_until_the_worker_has_stopped(tmp_path: Path):
    """The exit hook of weakref.finalize deletes them all, also the one that solve() works in."""
    p = _exit_with_live_run(tmp_path, """
        import tempfile
        from types import SimpleNamespace
        inside = threading.Event()

        def solve(*args, cancel, **kwargs):
            with tempfile.TemporaryDirectory() as scratch:
                inside.set()
                cancel.wait(60)
                print("scratch", Path(scratch).exists(), flush=True)
            return SimpleNamespace(solved=False, attempts_used=0, stopped_reason="cancelled")

        mgr = RunManager(Path(sys.argv[1]), solve_fn=solve)
        run = mgr.start(BODY, KEY)
        assert inside.wait(60)
        """)
    assert (p.returncode, p.stdout.split()) == (0, ["scratch", "True", "worker_alive", "False", "cancelled", "True"]), p.stderr


def test_exit_does_not_wait_for_a_pending_model_call(tmp_path: Path):
    """A provider call can take minutes. It holds no native frames, and solve() sees the cancel before it evaluates."""
    p = _exit_with_live_run(tmp_path, """
        calling = threading.Event()

        def transport(*args):
            calling.set()
            time.sleep(600)

        mgr = RunManager(Path(sys.argv[1]), transport=transport)
        run = mgr.start(BODY, KEY)
        assert calling.wait(60)
        t0 = time.monotonic()
        import robocoder.runs as r
        r._close_managers()
        print("quick", time.monotonic() - t0 < 5, flush=True)
        """)
    assert (p.returncode, p.stdout.split()) == (0, ["quick", "True", "worker_alive", "True", "cancelled", "True"]), p.stderr


def test_close_cancels_everything_joins_the_worker_and_refuses_new_runs(tmp_path: Path):
    entered = threading.Event()

    def solve(*args, cancel, **kwargs):
        entered.set()
        assert cancel.wait(30)
        time.sleep(0.2)  # still busy for a moment after the cancel
        return SimpleNamespace(solved=False, attempts_used=0, stopped_reason="cancelled")

    mgr = RunManager(tmp_path, transport=FakeTransport(), solve_fn=solve)
    runs = [mgr.start(dict(BODY), CANARY) for _ in range(3)]
    assert entered.wait(5)
    worker = runs[0].thread
    mgr.close()
    assert not worker.is_alive()
    assert [r.status for r in runs] == ["cancelled"] * 3
    with pytest.raises(RunError) as exc:
        mgr.start(dict(BODY), CANARY)
    assert exc.value.status == 503
    mgr.close()  # idempotent
