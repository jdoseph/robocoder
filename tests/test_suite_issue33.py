"""Suite fix (#33)."""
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


def test_out_dir_unique_across_suites_in_same_second(env, monkeypatch):
    class Frozen(_datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 14, 1, 2, 3)

    monkeypatch.setattr(_datetime, "datetime", Frozen)
    seen: list[str] = []

    def fake(job):
        seen.append(job["out_dir"])
        raise RuntimeError("stop")

    monkeypatch.setattr(cli, "_run_trial_job", fake)
    run_suite(Path("s.toml"))
    run_suite(Path("s.toml"))
    assert len(seen) == 2 and seen[0] != seen[1]
