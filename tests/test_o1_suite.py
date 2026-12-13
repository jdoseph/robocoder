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


def _state_file(root: Path, name: str = "s.toml") -> Path:
    from robocoder.suite import state_path
    return state_path(root / name, root / "results")


def _state(root: Path) -> dict:
    return json.loads(_state_file(root).read_text())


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
    sd = _state_file(env).parent
    sd.mkdir(parents=True)
    key = "scripted/default/cartpole_balance/0/a1/public"
    _state_file(env).write_text(json.dumps({"jobs": {key: {"status": "running", "run_id": None, "attempts": 1}}}))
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
    assert jobs["scripted/default/cartpole_balance/0/a1/public"]["status"] == "error"
    assert "kaboom" in jobs["scripted/default/cartpole_balance/0/a1/public"]["error"]
    assert jobs["scripted/default/arm_reach/0/a1/public"]["status"] == "complete"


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


def test_state_path_hashes_resolved_suite_path(env):
    import hashlib
    sp = _state_file(env)
    h = hashlib.sha256(str((env / "s.toml").resolve()).encode()).hexdigest()[:8]
    assert sp.name == f"s-{h}.state.json"
    (env / "sub").mkdir()
    (env / "sub" / "s.toml").write_text(SUITE)
    assert _state_file(env, "sub/s.toml") != sp


def test_save_state_unique_tmp_and_cleanup(env, monkeypatch):
    from robocoder.suite import save_state
    sp = env / "results" / "suites" / "x.state.json"
    save_state(sp, {"jobs": {}})
    assert sp.read_text() and sorted(p.name for p in sp.parent.iterdir()) == ["x.state.json"]
    (sp.parent / "x.state.json.tmp").write_text("foreign")  # old fixed tmp name must not be used/clobbered
    save_state(sp, {"jobs": {"a": {}}})
    assert (sp.parent / "x.state.json.tmp").read_text() == "foreign"
    monkeypatch.setattr("os.replace", lambda *a: (_ for _ in ()).throw(OSError("x")))
    with pytest.raises(OSError):
        save_state(sp, {"jobs": {}})
    assert sorted(p.name for p in sp.parent.iterdir()) == ["x.state.json", "x.state.json.tmp"]


def test_malformed_state_records_tolerated(env, monkeypatch, capsys):
    sp = _state_file(env)
    sp.parent.mkdir(parents=True)
    sp.write_text(json.dumps({"jobs": {
        "scripted/default/cartpole_balance/0/a1/public": "oops",
        "scripted/default/arm_reach/0/a1/public": {"status": None, "attempts": None, "run_id": 5},
        "junk": [1],
    }}))
    assert cli_main(["suite", "s.toml", "--status"]) == 0
    assert "pending" in capsys.readouterr().out
    _calls(monkeypatch)
    cli_main(["suite", "s.toml"])
    assert all(r["status"] == "complete" for k, r in _state(env)["jobs"].items() if k.startswith("scripted"))


def test_key_includes_attempts_round_and_out_dir_model(env, monkeypatch):
    from robocoder.suite import job_key, load_suite
    assert job_key("a", "m", "t", 0, 3, None) == "a/m/t/0/a3/public"
    assert job_key("a", "m", "t", 0, 3, "r1") == "a/m/t/0/a3/r1"
    (env / "m.toml").write_text('max_attempts=1\n[[job]]\nagent="scripted"\ntasks=["arm_reach"]\nmodel="m1"\n'
                                '[[job]]\nagent="scripted"\ntasks=["arm_reach"]\nmodel="m2"\n')
    import robocoder.cli as cli
    outs = []
    orig = cli._run_trial_job
    monkeypatch.setattr(cli, "_run_trial_job", lambda j: (outs.append(j["out_dir"]), orig(j))[1])
    cli_main(["suite", "m.toml"])
    assert len(outs) == 2 and len(set(outs)) == 2


@pytest.mark.parametrize("body", [
    'bogus = 1\n[[job]]\nagent="scripted"\ntasks="all"\n',
    '[[job]]\nagent="scripted"\ntasks="all"\nbogus=1\n',
    '[job]\nagent="scripted"\ntasks="all"\n',
    '[[job]]\nagent=3\ntasks="all"\n',
    '[[job]]\nagent="scripted"\ntasks=[1]\n',
    '[[job]]\nagent="scripted"\ntasks=5\n',
    '[[job]]\nagent="scripted"\ntasks=["nope"]\n',
    '[[job]]\nagent="scripted"\ntasks="all"\ntrials=0\n',
    '[[job]]\nagent="scripted"\ntasks="all"\ntrials=true\n',
    'max_attempts=1.5\n[[job]]\nagent="scripted"\ntasks="all"\n',
    'heldout_round=3\n[[job]]\nagent="scripted"\ntasks="all"\n',
    '[[job]]\nagent="scripted"\ntasks=[]\n',
])
def test_load_suite_validation(env, body, capsys):
    from robocoder.suite import load_suite
    (env / "bad.toml").write_text(body)
    with pytest.raises(ValueError):
        load_suite(env / "bad.toml")
    assert cli_main(["suite", "bad.toml"]) == 2


def test_find_failure_recorded_as_error_and_cleared(env, monkeypatch, capsys):
    import robocoder.suite as suite
    orig = suite._find
    monkeypatch.setattr(suite, "_find", lambda *a: (_ for _ in ()).throw(RuntimeError("nope")))
    cli_main(["suite", "s.toml", "--status"])
    out = capsys.readouterr().out
    assert "error" in out
    cli_main(["suite", "s.toml", "--dry-run"])
    assert "error" in capsys.readouterr().out
    monkeypatch.setattr(suite, "_find", orig)
    _calls(monkeypatch)
    cli_main(["suite", "s.toml"])
    assert all(r["status"] == "complete" and "error" not in r for r in _state(env)["jobs"].values())


def test_skip_transition_saved(env, monkeypatch):
    _calls(monkeypatch)
    cli_main(["suite", "s.toml"])
    sp = _state_file(env)
    sp.write_text(json.dumps({"jobs": {}}))
    import robocoder.suite as suite
    monkeypatch.setattr(suite, "save_state", suite.save_state)
    cli_main(["suite", "s.toml"])  # all skipped
    assert {r["status"] for r in _state(env)["jobs"].values()} == {"complete"}
