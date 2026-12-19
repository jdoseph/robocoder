"""Suite state/lock are per attempt-memory ablation arm."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from robocoder.suite import job_key, job_lock_path, load_suite, run_suite, state_path

SUITE = 'max_attempts = 1\n\n[[job]]\nagent = "scripted"\ntasks = ["cartpole_balance"]\n'


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("robocoder.loop.git_commit", lambda: "deadbeef")
    monkeypatch.delenv("ROBOCODER_HELDOUT_SALT", raising=False)
    monkeypatch.delenv("ROBOCODER_HELDOUT_ROUND", raising=False)
    monkeypatch.setenv("ROBOCODER_HELDOUT_REPORTS_DIR", str(tmp_path / "hr"))
    (tmp_path / "s.toml").write_text(SUITE)
    return tmp_path


def _keys(root: Path, name="s.toml") -> list[str]:
    return sorted(json.loads(state_path(Path(name), root / "results").read_text())["jobs"])


def test_arms_have_distinct_keys_and_locks(tmp_path):
    on = job_key("a", "m", "t", 0, 3, None)
    off = job_key("a", "m", "t", 0, 3, None, attempt_memory=False)
    assert on == "a/m/t/0/a3/public"  # memory-on key unchanged = legacy readable
    assert off != on
    assert job_lock_path(tmp_path, on) != job_lock_path(tmp_path, off)


def test_two_arms_keep_separate_state_records(env):
    run_suite(Path("s.toml"))
    run_suite(Path("s.toml"), attempt_memory=False)
    keys = _keys(env)
    assert len(keys) == 2 and keys[1] == keys[0] + "/nomem", keys
    jobs = json.loads(state_path(Path("s.toml"), env / "results").read_text())["jobs"]
    assert all(r["attempts"] == 1 and r["status"] in ("complete", "incomplete") for r in jobs.values()), jobs


def test_off_arm_leaves_legacy_memory_on_record_alone(env):
    legacy = job_key("scripted", "default", "cartpole_balance", 0, 1, None)
    sp = state_path(Path("s.toml"), env / "results")
    sp.parent.mkdir(parents=True)
    sp.write_text(json.dumps({"jobs": {legacy: {"status": "error", "attempts": 3}}}))
    run_suite(Path("s.toml"), attempt_memory=False)
    jobs = json.loads(sp.read_text())["jobs"]
    assert jobs[legacy]["attempts"] == 3  # off-arm did not touch the memory-on record
    assert len(jobs) == 2


def test_per_job_toml_attempt_memory(env, monkeypatch):
    (env / "t.toml").write_text(SUITE.replace('agent = "scripted"', 'agent = "scripted"\nattempt_memory = false'))
    assert load_suite(Path("t.toml"))[0]["attempt_memory"] is False
    assert load_suite(Path("s.toml"))[0]["attempt_memory"] is None
    from robocoder import cli

    seen = []
    real = cli._run_trial_job
    monkeypatch.setattr(cli, "_run_trial_job", lambda job: (seen.append(job["attempt_memory"]), real(job))[1])
    run_suite(Path("t.toml"))  # CLI default is on, job says off
    assert _keys(env, "t.toml")[0].endswith("/nomem")
    assert seen == [False]  # the solver really gets the job's arm
    run_suite(Path("t.toml"))  # resumes (result's provenance matches the off arm)
    assert seen == [False]


@pytest.mark.parametrize("bad", ['"off"', "1", "0"])
def test_per_job_attempt_memory_rejects_non_bool(env, bad):
    (env / "t.toml").write_text(SUITE.replace('agent = "scripted"', f'agent = "scripted"\nattempt_memory = {bad}'))
    with pytest.raises(ValueError, match="attempt_memory"):
        load_suite(Path("t.toml"))


def test_memory_on_reads_legacy_record(env):
    legacy = job_key("scripted", "default", "cartpole_balance", 0, 1, None)
    sp = state_path(Path("s.toml"), env / "results")
    sp.parent.mkdir(parents=True)
    sp.write_text(json.dumps({"jobs": {legacy: {"status": "error", "attempts": 3}}}))
    run_suite(Path("s.toml"))
    assert json.loads(sp.read_text())["jobs"][legacy]["attempts"] == 4
