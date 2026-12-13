"""Suite fix (#35)."""
from __future__ import annotations

import datetime as _datetime
import fcntl
import json
import subprocess
from pathlib import Path

import pytest

from robocoder import cli
from robocoder.suite import job_key, job_lock_path, run_suite, state_path

SUITE = """
max_attempts = 1

[[job]]
agent = "scripted"
tasks = ["cartpole_balance"]
"""
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("robocoder.loop.git_commit", lambda: "deadbeef")
    monkeypatch.delenv("ROBOCODER_HELDOUT_SALT", raising=False)
    monkeypatch.delenv("ROBOCODER_HELDOUT_ROUND", raising=False)
    monkeypatch.setenv("ROBOCODER_HELDOUT_REPORTS_DIR", str(tmp_path / "hr"))
    (tmp_path / "s.toml").write_text(SUITE)
    return tmp_path


def _state_keys(root: Path) -> list[str]:
    return sorted(json.loads(state_path(Path("s.toml"), root / "results").read_text())["jobs"])


def test_lock_files_are_gitignored():
    for p in ("results/suites/locks/abc.lock", "results/suites/x-1234.lock"):
        r = subprocess.run(["git", "check-ignore", "-q", p], cwd=ROOT)
        assert r.returncode == 0, p


def test_stale_locks_pruned_but_held_lock_kept(env):
    locks = env / "results" / "suites" / "locks"
    locks.mkdir(parents=True)
    stale = locks / "stale.lock"
    stale.write_text("1\n")
    held = locks / "held.lock"
    fd = open(held, "a+")
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        run_suite(Path("s.toml"))
        assert not stale.exists()
        assert held.exists()
        assert list((env / "results" / "suites").glob("*.lock")) == []
        assert [p.name for p in locks.glob("*.lock")] == ["held.lock"]
    finally:
        fd.close()
