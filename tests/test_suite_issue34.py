"""Suite fix (#34)."""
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


def test_key_uses_env_resolved_round(env, monkeypatch):
    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "salty")
    monkeypatch.setenv("ROBOCODER_HELDOUT_ROUND", "R7")
    run_suite(Path("s.toml"))
    keys = _state_keys(env)
    assert keys and all(k.endswith("/R7") for k in keys), keys


def test_key_uses_default_round_when_salted_without_round(env, monkeypatch):
    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "salty")
    run_suite(Path("s.toml"))
    assert all(k.endswith("/default") for k in _state_keys(env))


def test_different_env_rounds_get_different_locks_and_keys(env, monkeypatch):
    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "salty")
    monkeypatch.setenv("ROBOCODER_HELDOUT_ROUND", "A")
    run_suite(Path("s.toml"))
    monkeypatch.setenv("ROBOCODER_HELDOUT_ROUND", "B")
    run_suite(Path("s.toml"))
    keys = _state_keys(env)
    assert len(keys) == 2 and keys[0].endswith("/A") and keys[1].endswith("/B")


def test_explicit_round_without_salt_is_public_and_legacy_record_reused(env):
    (env / "t.toml").write_text(SUITE.replace('agent = "scripted"', 'agent = "scripted"\nheldout_round = "r1"'))
    legacy = job_key("scripted", "default", "cartpole_balance", 0, 1, "r1")
    sp = state_path(Path("t.toml"), env / "results")
    sp.parent.mkdir(parents=True)
    sp.write_text(json.dumps({"jobs": {legacy: {"status": "error", "attempts": 3}}}))
    run_suite(Path("t.toml"))
    jobs = json.loads(sp.read_text())["jobs"]
    assert any(k.endswith("/public") and v["attempts"] == 4 for k, v in jobs.items()), jobs


def test_suite_no_attempt_memory_arm_runs_and_resumes_separately(env, monkeypatch):
    seen = []
    real = cli._run_trial_job
    monkeypatch.setattr(cli, "_run_trial_job", lambda job: (seen.append(job["attempt_memory"]), real(job))[1])
    assert run_suite(Path("s.toml"), attempt_memory=False) in (0, 1)
    assert seen == [False]
    run_suite(Path("s.toml"), attempt_memory=False)   # same arm: resumed, not rerun
    assert seen == [False]
    run_suite(Path("s.toml"))                         # other arm: must run again
    assert seen == [False, True]


def test_suite_cli_flag_reaches_run_suite(monkeypatch):
    got = {}
    monkeypatch.setattr("robocoder.suite.run_suite", lambda p, **kw: got.update(kw) or 0)
    assert cli.main(["suite", "x.toml", "--no-attempt-memory"]) == 0
    assert got["attempt_memory"] is False
    cli.main(["suite", "x.toml"])
    assert got["attempt_memory"] is True
