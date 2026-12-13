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


# ---- review fixes: path traversal, pointer validation, perms, env scrub ----
from robocoder.heldout import HeldoutConfig, heldout_report_relpath, hide_salt_env, heldout_reports_dir  # noqa: E402


@pytest.mark.parametrize("rid", ["..", ".", "../x", "a/../../b", "...", ".hidden"])
def test_relpath_cannot_escape(tmp_path, monkeypatch, rid):
    monkeypatch.setenv(REPORTS_ENV_VAR, str(tmp_path / "rep"))
    cfg = HeldoutConfig(mode="salted", round_id=rid, salt_fingerprint="x", source="env", _salt="s")
    for run_id in ("run1", "..", "../../evil"):
        rel = heldout_report_relpath(cfg, run_id, 1)
        assert not rel.is_absolute() and ".." not in rel.parts
        base = heldout_reports_dir().resolve()
        (base / rel).resolve().relative_to(base)


def test_from_json_validates_heldout_report(tmp_path, monkeypatch):
    from robocoder.types import RunResult
    task, run, results, _ = _salted_run(tmp_path, monkeypatch)
    import json
    d = json.loads(run.to_json())
    d["attempts"][0].pop("heldout_report", None)
    assert RunResult.from_json(json.dumps(d)).attempts[0].heldout_report is None
    for bad in ("/etc/passwd", "../x/report.json", "a/../b", 5):
        d["attempts"][0]["heldout_report"] = bad
        with pytest.raises(ValueError):
            RunResult.from_json(json.dumps(d))
    d["attempts"][0]["heldout_report"] = "r-t5/x_a1/report.json"
    RunResult.from_json(json.dumps(d))


def test_reports_dirs_private(tmp_path, monkeypatch):
    task, run, results, _ = _salted_run(tmp_path, monkeypatch)
    root = tmp_path / "private_reports"
    dirs = [p for p in root.rglob("*") if p.is_dir() and len(p.relative_to(root).parts) <= 2]
    assert dirs
    for p in dirs:
        assert (p.stat().st_mode & 0o777) == 0o700, p


def test_reports_env_scrubbed(monkeypatch):
    monkeypatch.setenv(REPORTS_ENV_VAR, "/somewhere")
    monkeypatch.setenv(SALT_ENV_VAR, "s")
    with hide_salt_env():
        assert REPORTS_ENV_VAR not in os.environ and SALT_ENV_VAR not in os.environ
    assert os.environ[REPORTS_ENV_VAR] == "/somewhere"


def test_cli_env_scrubbed(monkeypatch, tmp_path):
    from robocoder.agents.base import run_cli
    monkeypatch.setenv(REPORTS_ENV_VAR, "/somewhere")
    monkeypatch.setenv(SALT_ENV_VAR, "s3cr3t")
    r = run_cli(["sh", "-c", "echo X${ROBOCODER_HELDOUT_REPORTS_DIR}Y${ROBOCODER_HELDOUT_SALT}Z"], tmp_path, 10, jail="none")
    assert "XYZ" in r[2]
