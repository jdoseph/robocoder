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


def test_incomplete_row_does_not_fail_the_verify_step_but_a_tampered_row_does(tmp_path, monkeypatch):
    import json
    import shutil
    _run(tmp_path)  # two graded rows; the reruns below use the real `verify` without the replay, whose hashes can differ between runs
    _run_env(monkeypatch, FAKE_REAL_VERIFY="1", FAKE_SUITE_OUT="Summary: 0 solved, 2 unsolved, 0 incomplete\\n")
    res = tmp_path / "results"
    graded = sorted(f for f in res.glob("*.json") if f.name not in ("index.json", "gate.json"))
    row = ROOT / "tests" / "fixtures" / "round_r20261227" / "2026-12-27_claude_so101_stack_three_620172fad6104e81.json"
    shutil.copy(row, res)
    p = _fake_run(tmp_path, rows=())
    assert p.returncode == 0, p.stdout + p.stderr
    assert "verified rows: 2/3 (1 incomplete, not ranked)" in p.stdout and "VERIFY FAILED" not in p.stdout
    d = json.loads(graded[0].read_text())
    d["chain"] = None
    graded[0].write_text(json.dumps(d))
    p = _fake_run(tmp_path, rows=())
    assert p.returncode == 2, p.stdout + p.stderr
    assert f"VERIFY FAILED: {graded[0].name}" in p.stdout and "verified rows: 1/3 (1 incomplete, not ranked)" in p.stdout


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


# ---- exit codes 2/3/4 and lock fd hygiene, using a fake interpreter (no real suite run) ----

_FAKE = """#!/usr/bin/env bash
# fake ROUND_PYTHON: intercepts `-m robocoder.cli <sub>`; FAKE_* env picks the behaviour
if [[ "$1" == "-m" && "$2" == "robocoder.cli" ]]; then
  sub="$3"
  case "$sub" in
    heldout-salt) mkdir -p .robocoder; echo fakesalt > .robocoder/heldout_salt; exit 0;;
    suite)
      if [[ "$4" == "--dry-run" ]]; then
        [[ -n "${FAKE_DRY_FAIL:-}" ]] && { echo "bad task: nope" >&2; exit 2; }
        exit 0
      fi
      if [[ -n "${FAKE_HANG:-}" ]]; then touch "$FAKE_HANG"; exec sleep 30; fi
      if [[ -n "${FAKE_SLEEPER:-}" ]]; then sleep 60 >/dev/null 2>&1 </dev/null & echo $! > "$FAKE_SLEEPER"; fi
      printf '%b' "${FAKE_SUITE_OUT:-}"; exit "${FAKE_SUITE_RC:-0}";;
    leaderboard) exit "${FAKE_LB_RC:-0}";;
    verify) [[ -n "${FAKE_REAL_VERIFY:-}" ]] && exec "$REAL_PYTHON" "$@" --no-replay
      [[ "$(basename "$4")" == "${FAKE_BAD_ROW:-none}" ]] && exit 1; exit 0;;
  esac
fi
exec "$REAL_PYTHON" "$@"
"""


def _fake_run(tmp_path, rows=("a.json", "b.json"), **env):
    fake = tmp_path.parent / (tmp_path.name + "-fakepy")
    fake.write_text(_FAKE)
    fake.chmod(0o755)
    res = tmp_path / "results"
    res.mkdir(exist_ok=True)
    for r in rows:
        (res / r).write_text("{}")
    return _run(tmp_path, ROUND_PYTHON=str(fake), REAL_PYTHON=sys.executable, **env)


def _run_env(monkeypatch, **env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)


def test_exit_2_when_a_row_fails_verify(tmp_path, monkeypatch):
    _run_env(monkeypatch, FAKE_BAD_ROW="b.json", FAKE_SUITE_OUT="Summary: 2 jobs, 0 incomplete\\n")
    p = _fake_run(tmp_path)
    assert p.returncode == 2, p.stdout + p.stderr
    assert "VERIFY FAILED: b.json" in p.stdout and "verified rows: 1/2" in p.stdout


def test_exit_3_when_suite_reports_incomplete_jobs(tmp_path, monkeypatch):
    _run_env(monkeypatch, FAKE_SUITE_RC="2", FAKE_SUITE_OUT="Summary: 3 jobs, 1 incomplete\\n")
    p = _fake_run(tmp_path)
    assert p.returncode == 3, p.stdout + p.stderr
    assert "INCOMPLETE jobs" in p.stdout


@pytest.mark.parametrize("reasons,limits,others", [(("agent_error", "agent_error"), 0, 2), (("agent_limit", "agent_error"), 1, 1)])
def test_exit_3_says_how_many_jobs_hit_a_usage_limit(tmp_path, monkeypatch, reasons, limits, others):
    jobs = "".join(f"so101_stack        INCOMPLETE attempts=0 heldout=None mode=salted wall=9s stopped={r} agent_errors=3 trial=1\\n"
                   "    last agent error (attempt 1): text with stopped=agent_limit in it\\n" for r in reasons)
    _run_env(monkeypatch, FAKE_SUITE_RC="1", FAKE_SUITE_OUT=jobs + "Summary: 5 solved, 1 unsolved, 2 incomplete (6 agent errors)\\n")
    p = _fake_run(tmp_path)
    assert p.returncode == 3, p.stdout + p.stderr
    assert f"INCOMPLETE jobs: {limits} usage limit, {others} other agent error" in p.stdout


@pytest.mark.parametrize("suite_rc", ["1", "2"])
def test_exit_3_when_a_job_crashed_beside_finished_jobs(tmp_path, monkeypatch, suite_rc):
    # the Summary line counts only jobs that gave a result, so a crashed job is not in its "incomplete"
    _run_env(monkeypatch, FAKE_SUITE_RC=suite_rc, FAKE_SUITE_OUT="so101_stack        ERROR      RuntimeError: boom\\n"
             "Summary: 1 solved, 0 unsolved, 0 incomplete (0 agent errors)\\n")
    p = _fake_run(tmp_path)
    assert p.returncode == 3, p.stdout + p.stderr
    assert "INCOMPLETE jobs: 0 usage limit, 0 other agent error, 1 crashed job" in p.stdout


def test_exit_3_beats_verify_failure_only_by_size(tmp_path, monkeypatch):
    # both 3 and 2 apply: the larger code wins
    _run_env(monkeypatch, FAKE_SUITE_RC="2", FAKE_SUITE_OUT="Summary: 3 jobs, 1 incomplete\\n", FAKE_BAD_ROW="a.json")
    p = _fake_run(tmp_path)
    assert p.returncode == 3 and "VERIFY FAILED: a.json" in p.stdout


def test_exit_4_when_suite_crashes_after_skipped_lines(tmp_path, monkeypatch):
    _run_env(monkeypatch, FAKE_SUITE_RC="1", FAKE_SUITE_OUT="job a SKIPPED (complete)\\nTraceback (most recent call last): boom\\n")
    assert _fake_run(tmp_path).returncode == 4


def test_exit_5_leaderboard_failure_and_6_no_rows(tmp_path, monkeypatch):
    _run_env(monkeypatch, FAKE_LB_RC="1", FAKE_SUITE_OUT="Summary: 1 solved, 0 unsolved, 0 incomplete\\n")
    assert _fake_run(tmp_path).returncode == 5
    empty = tmp_path.parent / (tmp_path.name + "x")
    empty.mkdir()
    assert _fake_run(empty, rows=()).returncode == 6


def test_exit_4_when_suite_crashes_without_summary(tmp_path, monkeypatch):
    _run_env(monkeypatch, FAKE_SUITE_RC="1", FAKE_SUITE_OUT="Traceback (most recent call last): boom\\n")
    p = _fake_run(tmp_path)
    assert p.returncode == 4, p.stdout + p.stderr
    assert "no summary" in p.stdout


def test_lock_not_leaked_to_background_children(tmp_path, monkeypatch):
    import fcntl
    pidfile = tmp_path.parent / (tmp_path.name + "-sleeper.pid")
    _run_env(monkeypatch, FAKE_SLEEPER=str(pidfile), FAKE_SUITE_OUT="Summary: 1 jobs, 0 incomplete\\n")
    try:
        p = _fake_run(tmp_path)
        assert p.returncode == 0, p.stdout + p.stderr
        pid = int(pidfile.read_text())
        os.kill(pid, 0)  # the stray child is still alive after the round ended
        with open(tmp_path / "results" / "round.lock", "w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)  # must not raise: the child holds no lock fd
    finally:
        if pidfile.exists():
            try:
                os.kill(int(pidfile.read_text()), 15)
            except OSError:
                pass


# ---- temp-file hygiene (TMPDIR is private to each test so leaks are visible) ----

def _tmpdir(tmp_path, monkeypatch):
    td = tmp_path.parent / (tmp_path.name + "-tmp")
    td.mkdir()
    _run_env(monkeypatch, TMPDIR=str(td))
    return td


def test_temp_files_removed_after_normal_run(tmp_path, monkeypatch):
    td = _tmpdir(tmp_path, monkeypatch)
    _run_env(monkeypatch, FAKE_SUITE_OUT="Summary: 1 jobs, 0 incomplete\\n")
    p = _fake_run(tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    assert list(td.iterdir()) == []
    assert not list((tmp_path / "results").glob(".round-dryrun*"))


def test_temp_files_removed_on_sigterm_during_suite(tmp_path, monkeypatch):
    import signal
    import time
    td = _tmpdir(tmp_path, monkeypatch)
    ready = tmp_path.parent / (tmp_path.name + "-ready")
    _run_env(monkeypatch, FAKE_HANG=str(ready))
    fake = tmp_path.parent / (tmp_path.name + "-fakepy")
    fake.write_text(_FAKE)
    fake.chmod(0o755)
    (tmp_path / "results").mkdir()
    e = {**os.environ, "ROUND_DIR": str(tmp_path), "ROUND_PYTHON": str(fake), "REAL_PYTHON": sys.executable,
         "ROUND_AGENT": "scripted", "ROUND_TASKS": "cartpole_balance", "ROUND_TRIALS": "2", "ROUND_ID": "t1",
         "ROUND_ALLOW_PREVIEW": "1"}
    proc = subprocess.Popen(["bash", str(SCRIPT)], env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            start_new_session=True)
    try:
        for _ in range(100):
            if ready.exists():
                break
            time.sleep(0.1)
        assert ready.exists(), "suite step never started"
        assert list(td.iterdir()), "expected the suite temp file to exist mid-run"
        os.killpg(proc.pid, signal.SIGTERM)  # like a terminal/service kill: whole group
        proc.communicate(timeout=30)
        assert proc.returncode == 143
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
    assert list(td.iterdir()) == []


def test_dry_run_error_printed_and_exit_64_without_leftovers(tmp_path, monkeypatch):
    td = _tmpdir(tmp_path, monkeypatch)
    _run_env(monkeypatch, FAKE_DRY_FAIL="1")
    p = _fake_run(tmp_path)
    assert p.returncode == 64, p.stdout + p.stderr
    out = p.stdout + p.stderr  # the script merges stderr into stdout (tee)
    assert "bad task: nope" in out and "invalid suite" in out
    assert not list((tmp_path / "results").glob(".round-dryrun*"))
    assert list(td.iterdir()) == []


# ---- round rules: 1200 s per call, no web

def test_round_rules_are_in_the_suite_file_and_the_log(tmp_path, monkeypatch):
    import tomllib
    _run_env(monkeypatch, FAKE_SUITE_OUT="Summary: 1 solved, 0 unsolved, 0 incomplete\\n")
    p = _fake_run(tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    suite = tomllib.loads((tmp_path / "results" / "round-t1.suite.toml").read_text())
    assert suite["timeout"] == 1200 and suite["no_web"] is True
    assert "timeout=1200 s" in p.stdout and "web=off" in p.stdout
    _fake_run(tmp_path, ROUND_TIMEOUT="900")
    assert tomllib.loads((tmp_path / "results" / "round-t1.suite.toml").read_text())["timeout"] == 900


def test_a_grok_round_starts_and_logs_the_cli_version(tmp_path, monkeypatch):
    d = tmp_path.parent / (tmp_path.name + "-bin")
    d.mkdir()
    (d / "grok").write_text("#!/bin/sh\necho 'grok 1.0.122'\n")
    (d / "grok").chmod(0o755)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    _run_env(monkeypatch, FAKE_SUITE_OUT="Summary: 1 solved, 0 unsolved, 0 incomplete\\n")
    p = _fake_run(tmp_path, ROUND_AGENT="grok")
    assert p.returncode == 0 and "cli version: grok 1.0.122" in p.stdout, p.stdout + p.stderr


def test_round_refuses_an_agent_whose_web_tools_stay_on(tmp_path):
    p = _run(tmp_path, ROUND_AGENT="codex")
    assert p.returncode == 64 and "web" in p.stdout + p.stderr
