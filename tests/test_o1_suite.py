from __future__ import annotations

import json
from pathlib import Path

import pytest

from robocoder.agents.scripted import ScriptedAgent
from robocoder.cli import main as cli_main
from robocoder.leaderboard import load_results
from robocoder.types import RunResult

SUITE = """
max_attempts = 1
trials = 1

[[job]]
agent = "scripted"
tasks = ["cartpole_balance", "arm_reach"]
"""


def _calls(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    calls: list[Path] = []
    orig = ScriptedAgent.write_controller

    def wrapped(self, workdir, prompt):
        calls.append(workdir)
        return orig(self, workdir, prompt)

    monkeypatch.setattr(ScriptedAgent, "write_controller", wrapped)
    return calls


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("robocoder.loop.git_commit", lambda: "deadbeef")
    (tmp_path / "s.toml").write_text(SUITE)
    return tmp_path


def _state(root: Path) -> dict:
    return json.loads((root / "results" / "suites" / "s.state.json").read_text())


def test_second_run_is_idempotent_and_state_valid(env, monkeypatch):
    calls = _calls(monkeypatch)
    assert cli_main(["suite", "s.toml"]) in (0, 1)
    assert len(calls) == 2
    st = _state(env)
    assert len(st["jobs"]) == 2
    for rec in st["jobs"].values():
        assert rec["status"] == "complete"
        assert rec["attempts"] == 1 and rec["run_id"]
    calls.clear()
    cli_main(["suite", "s.toml"])
    assert calls == []
    assert all(r["attempts"] == 1 for r in _state(env)["jobs"].values())
    assert not list((env / "results" / "suites").glob("*.tmp"))


def test_skips_complete_runs_missing_only(env, monkeypatch):
    calls = _calls(monkeypatch)
    cli_main(["suite", "s.toml"])
    victim = next(p for p in (env / "results").glob("*.json") if RunResult.from_json(p.read_text()).task == "arm_reach")
    victim.unlink()
    calls.clear()
    cli_main(["suite", "s.toml"])
    assert len(calls) == 1


def test_retries_incomplete(env, monkeypatch):
    from robocoder.loop import save_result
    r = RunResult.from_json(_one_result(env, monkeypatch).read_text())
    for p in (env / "results").glob("*.json"):
        p.unlink()
    import dataclasses
    r = dataclasses.replace(r, stopped_reason="agent_limit", solved=False, attempts_used=0, attempts=[], run_id="inc00001", max_attempts=1, git_commit="deadbeef")
    save_result(r, "", env / "results")
    calls = _calls(monkeypatch)
    cli_main(["suite", "s.toml"])
    assert len(calls) == 2  # incomplete one + the missing one


def _one_result(env, monkeypatch) -> Path:
    cli_main(["run", "--agent", "scripted", "--task", "cartpole_balance", "--max-attempts", "1"])
    return next((env / "results").glob("*.json"))


def test_crash_left_running_is_retried(env, monkeypatch):
    calls = _calls(monkeypatch)
    sd = env / "results" / "suites"
    sd.mkdir(parents=True)
    key = "scripted/default/cartpole_balance/0"
    (sd / "s.state.json").write_text(json.dumps({"jobs": {key: {"status": "running", "run_id": None, "attempts": 1}}}))
    cli_main(["suite", "s.toml"])
    assert len(calls) == 2
    rec = _state(env)["jobs"][key]
    assert rec["status"] == "complete" and rec["attempts"] == 2


def test_job_exception_does_not_stop_suite(env, monkeypatch):
    import robocoder.cli as cli
    orig = cli._run_trial_job

    def boom(job):
        if job["task"] == "cartpole_balance":
            raise RuntimeError("kaboom")
        return orig(job)

    monkeypatch.setattr(cli, "_run_trial_job", boom)
    calls = _calls(monkeypatch)
    cli_main(["suite", "s.toml"])
    assert len(calls) == 1
    jobs = _state(env)["jobs"]
    assert jobs["scripted/default/cartpole_balance/0"]["status"] == "error"
    assert "kaboom" in jobs["scripted/default/cartpole_balance/0"]["error"]
    assert jobs["scripted/default/arm_reach/0"]["status"] == "complete"


def test_status_and_dry_run_run_nothing(env, monkeypatch, capsys):
    calls = _calls(monkeypatch)
    cli_main(["suite", "s.toml", "--status"])
    out = capsys.readouterr().out
    assert "cartpole_balance" in out and "pending" in out
    cli_main(["suite", "s.toml", "--dry-run"])
    assert "would run" in capsys.readouterr().out
    assert calls == []
    assert not (env / "results").exists() or not list((env / "results").glob("*.json"))
    cli_main(["suite", "s.toml"])
    calls.clear()
    cli_main(["suite", "s.toml", "--dry-run"])
    out = capsys.readouterr().out
    assert "would skip" in out and calls == []
    cli_main(["suite", "s.toml", "--status"])
    assert "complete" in capsys.readouterr().out


def test_tasks_all_and_defaults_expand(env):
    from robocoder.suite import load_suite
    (env / "a.toml").write_text('trials = 2\nmodel = "m"\n[[job]]\nagent = "scripted"\ntasks = "all"\n[[job]]\nagent="scripted"\ntasks=["arm_reach"]\ntrials=1\n')
    jobs = load_suite(env / "a.toml")
    from robocoder.tasks import TASKS
    assert len(jobs) == 2 * len(TASKS) + 1
    assert all(j["model"] == "m" for j in jobs)


def test_duplicate_keys_run_once_and_listed_once(env, monkeypatch, capsys):
    (env / "d.toml").write_text(
        'max_attempts = 1\n[[job]]\nagent = "scripted"\ntasks = ["arm_reach", "arm_reach"]\n'
        '[[job]]\nagent = "scripted"\ntasks = ["arm_reach"]\n'
    )
    calls = _calls(monkeypatch)
    cli_main(["suite", "d.toml", "--dry-run"])
    assert capsys.readouterr().out.count("arm_reach") == 1
    cli_main(["suite", "d.toml", "--status"])
    assert capsys.readouterr().out.count("arm_reach") == 1
    cli_main(["suite", "d.toml"])
    assert len(calls) == 1


def test_state_uses_is_complete_result(env, monkeypatch):
    import robocoder.loop as loop

    monkeypatch.setattr(loop, "is_complete_result", lambda r: False)
    cli_main(["suite", "s.toml"])
    assert {j["status"] for j in _state(env)["jobs"].values()} == {"incomplete"}
