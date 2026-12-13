"""Two concurrent `robocoder suite` runs must not execute the same job twice."""
from __future__ import annotations

import fcntl
import threading
import time
from pathlib import Path

import pytest

from robocoder.agents.scripted import ScriptedAgent
from robocoder.suite import job_key, run_suite

SUITE = """
max_attempts = 1

[[job]]
agent = "scripted"
tasks = ["cartpole_balance"]
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("robocoder.loop.git_commit", lambda: "deadbeef")
    (tmp_path / "s.toml").write_text(SUITE)
    return tmp_path


def _lock_path_for(root: Path) -> Path:
    from robocoder.suite import job_lock_path

    return job_lock_path(root / "results", job_key("scripted", "default", "cartpole_balance", 0, 1, None))


def test_concurrent_runners_execute_job_once(env, monkeypatch):
    calls: list[int] = []
    started, release = threading.Event(), threading.Event()
    orig = ScriptedAgent.write_controller

    def slow(self, workdir, prompt):
        calls.append(1)
        started.set()
        assert release.wait(30)
        return orig(self, workdir, prompt)

    monkeypatch.setattr(ScriptedAgent, "write_controller", slow)
    codes: list[int] = []
    a = threading.Thread(target=lambda: codes.append(run_suite(Path("s.toml"))))
    a.start()
    assert started.wait(30)
    b = threading.Thread(target=lambda: codes.append(run_suite(Path("s.toml"))))
    b.start()
    time.sleep(1.0)
    assert len(calls) == 1  # B is waiting on A's lock, not running the job
    release.set()
    a.join(60)
    b.join(60)
    assert not a.is_alive() and not b.is_alive()
    assert len(calls) == 1  # B reused A's completed result
    assert len(codes) == 2 and codes[0] == codes[1]


def test_held_lock_blocks_then_releases(env, monkeypatch):
    lp = _lock_path_for(env)
    lp.parent.mkdir(parents=True, exist_ok=True)
    fd = open(lp, "a+")
    fcntl.flock(fd, fcntl.LOCK_EX)
    calls: list[int] = []
    orig = ScriptedAgent.write_controller
    monkeypatch.setattr(ScriptedAgent, "write_controller", lambda self, w, p: (calls.append(1), orig(self, w, p))[1])
    t = threading.Thread(target=lambda: run_suite(Path("s.toml")))
    t.start()
    time.sleep(1.0)
    assert calls == []
    fcntl.flock(fd, fcntl.LOCK_UN)
    fd.close()
    t.join(60)
    assert len(calls) == 1


def test_stale_lock_file_does_not_block(env, monkeypatch):
    lp = _lock_path_for(env)
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text("999999\n")  # leftover from a dead process: no flock held
    calls: list[int] = []
    orig = ScriptedAgent.write_controller
    monkeypatch.setattr(ScriptedAgent, "write_controller", lambda self, w, p: (calls.append(1), orig(self, w, p))[1])
    t = threading.Thread(target=lambda: run_suite(Path("s.toml")))
    t.start()
    t.join(60)
    assert len(calls) == 1


def test_unknown_agent_job_does_not_abort_suite(env, monkeypatch):
    from robocoder.suite import load_state, state_path

    (env / "s.toml").write_text(
        'max_attempts = 1\n\n[[job]]\nagent = "bogus"\ntasks = ["cartpole_balance"]\n\n' + SUITE.split("max_attempts = 1\n", 1)[1]
    )
    calls: list[int] = []
    orig = ScriptedAgent.write_controller
    monkeypatch.setattr(ScriptedAgent, "write_controller", lambda self, w, p: (calls.append(1), orig(self, w, p))[1])
    code = run_suite(Path("s.toml"))  # must not raise KeyError
    assert code != 0
    assert len(calls) == 1  # the scripted job still ran
    jobs = load_state(state_path(Path("s.toml"), Path("results")))["jobs"]
    assert [r["status"] for k, r in jobs.items() if k.startswith("bogus")] == ["error"]
