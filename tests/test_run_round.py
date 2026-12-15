"""scripts/run_round.sh end to end with the scripted agent (no claude call)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "run_round.sh"


_BASE = {"ROUND_DIR", "ROUND_PYTHON", "ROUND_AGENT", "ROUND_TASKS", "ROUND_TRIALS", "ROUND_ATTEMPTS", "ROUND_ID", "ROUND_SKIP_AUDIT", "ROUND_ALLOW_PREVIEW"}


def _run(tmp_path, **env):
    e = {**os.environ, "ROUND_DIR": str(tmp_path), "ROUND_PYTHON": sys.executable, "ROUND_AGENT": "scripted",
         "ROUND_TASKS": "cartpole_balance", "ROUND_TRIALS": "2", "ROUND_ATTEMPTS": "1", "ROUND_ID": "t1",
         "ROUND_SKIP_AUDIT": "1", "ROUND_ALLOW_PREVIEW": "1", **env}
    for k in [k for k in e if k.startswith("ROUND_") and k not in env and k not in _BASE]:
        e.pop(k)
    e.pop("ROBOCODER_HELDOUT_SALT", None)
    return subprocess.run(["bash", str(SCRIPT)], env=e, capture_output=True, text=True, timeout=900)


def test_rejects_bad_input(tmp_path):
    p = _run(tmp_path, ROUND_TRIALS="0")
    assert p.returncode == 64 and "ROUND_TRIALS" in p.stderr
    p = _run(tmp_path, ROUND_TASKS='a"; rm -rf /; "')
    assert p.returncode == 64
    assert _run(tmp_path, ROUND_TRIALS="05").returncode == 64
    assert _run(tmp_path, ROUND_TASKS="a,,b").returncode == 64


def test_round_end_to_end_and_resume(tmp_path):
    p = _run(tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr  # graded-but-unsolved (the scripted stub) is a normal outcome
    out = p.stdout
    assert "fingerprint=" in out and "trials=2" in out and "< 5" in out
    assert (tmp_path / ".robocoder" / "heldout_salt").is_file()
    salt = (tmp_path / ".robocoder" / "heldout_salt").read_text().strip()
    assert salt not in out
    assert "verified rows: 2/2" in out
    assert (tmp_path / "results" / "round-t1.log").is_file()
    assert (tmp_path / "LEADERBOARD.md").is_file()
    rows = [f for f in (tmp_path / "results").glob("*.json") if f.name not in ("index.json", "gate.json")]
    assert len(rows) == 2
    # rerun: salt kept, jobs skipped, no new rows
    p2 = _run(tmp_path)
    assert p2.returncode == 0, p2.stdout + p2.stderr
    assert p2.stdout.count("SKIPPED") == 2
    assert (tmp_path / ".robocoder" / "heldout_salt").read_text().strip() == salt
    assert len([f for f in (tmp_path / "results").glob("*.json") if f.name not in ("index.json", "gate.json")]) == 2


def test_second_instance_refused(tmp_path):
    import fcntl
    (tmp_path / "results").mkdir()
    with open(tmp_path / "results" / "round.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        p = _run(tmp_path)
    assert p.returncode == 64 and "already running" in p.stderr


def test_fewer_than_five_trials_refused_without_override(tmp_path):
    p = _run(tmp_path, ROUND_TRIALS="2", ROUND_ALLOW_PREVIEW="")
    assert p.returncode == 64 and "k>=5" in p.stderr


def test_unknown_task_is_config_error_not_incomplete(tmp_path):
    p = _run(tmp_path, ROUND_TASKS="no_such_task")
    assert p.returncode == 64 and "invalid suite" in p.stdout + p.stderr
    assert not list((tmp_path / "results").glob("2*.json"))
