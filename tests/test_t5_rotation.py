from __future__ import annotations

import os
from pathlib import Path

import pytest

import shutil
import subprocess

from robocoder.heldout import REPORTS_ENV_VAR, ROUND_ENV_VAR, SALT_ENV_VAR, heldout_seeds
from robocoder.loop import solve
from robocoder.replay import replay
from robocoder.tasks import get_task
from tests.test_heldout import FileAgent

SECRET = "t5-secret-salt-QWERTY-9876543210"


def _salted_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(SALT_ENV_VAR, SECRET)
    monkeypatch.setenv(ROUND_ENV_VAR, "r-t5")
    monkeypatch.setenv(REPORTS_ENV_VAR, str(tmp_path / "private_reports"))
    task = get_task("cartpole_balance")
    results = tmp_path / "results"
    agent = FileAgent(task.reference_path)
    run = solve(task, agent, 1, tmp_path / "runs", results, render=False)
    return task, run, results, agent


def test_raw_salt_appears_in_no_written_file(tmp_path, monkeypatch):
    _, run, results, agent = _salted_run(tmp_path, monkeypatch)
    assert run.heldout_mode == "salted"
    files = [p for root in (results, tmp_path / "runs", tmp_path / "private_reports") for p in root.rglob("*") if p.is_file()]
    assert files
    for p in files:
        assert SECRET.encode() not in p.read_bytes(), p
    assert all(SECRET not in fb for fb in agent.feedback)


def test_heldout_seeds_not_under_results_and_pointer_is_relative(tmp_path, monkeypatch):
    task, run, results, _ = _salted_run(tmp_path, monkeypatch)
    seed_strs = [str(x) for x in heldout_seeds(task.name)]
    for p in results.rglob("*"):
        if p.is_file():
            text = p.read_text(errors="replace")
            assert not any(sd in text for sd in seed_strs), p
    assert not (results / "heldout").exists()
    ptr = run.attempts[-1].heldout_report
    assert ptr == f"r-t5/{run.run_id}_a{run.attempts[-1].attempt}/report.json"
    assert (tmp_path / "private_reports" / ptr).is_file()
    assert not any(sd in ptr for sd in seed_strs)


def test_old_attempt_json_without_pointer_loads():
    from robocoder.types import AttemptRecord
    a = AttemptRecord(attempt=1, passed=True, failure_reasons=[], agent_seconds=0.0, eval_seconds=0.0)
    assert a.heldout_report is None


def test_recorded_heldout_report_replays_verified_without_salt(tmp_path, monkeypatch):
    task, run, results, _ = _salted_run(tmp_path, monkeypatch)
    reports = list((tmp_path / "private_reports").rglob("report.json"))
    assert len(reports) == 1, "held-out report must be persisted under the private reports dir"
    assert not list((tmp_path / "runs").rglob("heldout*"))
    live = set(heldout_seeds(task.name))
    monkeypatch.delenv(SALT_ENV_VAR)
    monkeypatch.setenv(ROUND_ENV_VAR, "other")
    res = replay(reports[0], write=False)
    assert {r.seed for r in res} == live and all(r.status == "verified" for r in res)
    monkeypatch.setenv(SALT_ENV_VAR, "a-different-salt")
    assert all(r.status == "verified" for r in replay(reports[0], write=False))


def test_gitignore_ignores_private_reports():
    root = Path(__file__).resolve().parent.parent
    probe = ".robocoder/heldout_reports/round-1/x_a1/report.json"
    if shutil.which("git"):
        r = subprocess.run(["git", "check-ignore", "-q", probe], cwd=root)
        assert r.returncode == 0
    else:
        assert ".robocoder/heldout_reports/" in (root / ".gitignore").read_text().splitlines()
    assert ".robocoder/heldout_salt" in (root / ".gitignore").read_text().splitlines()


def test_rotation_changes_seeds_same_reproduces():
    a = heldout_seeds("cartpole_balance", salt="s", round_id="r1")
    assert a == heldout_seeds("cartpole_balance", salt="s", round_id="r1")
    assert a != heldout_seeds("cartpole_balance", salt="s", round_id="r2")
    assert a != heldout_seeds("cartpole_balance", salt="s2", round_id="r1")


def test_public_dev_mode_needs_no_secret(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(SALT_ENV_VAR, raising=False)
    task = get_task("cartpole_balance")
    run = solve(task, FileAgent(task.reference_path), 1, tmp_path / "runs", tmp_path / "res", render=False)
    assert run.heldout_mode == "public-dev" and run.heldout_salt_fingerprint is None and run.solved
