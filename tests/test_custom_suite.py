"""`robocoder suite` can run registered custom tasks by name (custom_<hash12>)."""

from __future__ import annotations

import json

import pytest

from robocoder.cli import main as cli_main
from robocoder.customtasks import register_spec
from robocoder.leaderboard import load_results
from robocoder.spec import CustomTaskSpec
from robocoder.suite import load_suite

ARM = {"rig": "arm_reach", "goal": "reach", "target": [0.4, 0.0, 0.5], "tolerance": 0.04, "time_limit": 6.0,
       "randomize": {"ranges": {"body_mass_scale": [0.9, 1.1]}}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ROBOCODER_CUSTOM_SPECS_DIR", raising=False)
    monkeypatch.setattr("robocoder.loop.git_commit", lambda: "deadbeef")
    task, _ = register_spec(CustomTaskSpec.from_json(json.dumps(ARM)), tmp_path / "results" / "custom_specs")
    (tmp_path / "s.toml").write_text(f'max_attempts = 1\n[[job]]\nagent = "scripted"\ntasks = ["{task.name}", "arm_reach"]\n')
    return tmp_path, task.name


def test_load_suite_accepts_registered_custom(env):
    root, name = env
    jobs = load_suite(root / "s.toml", results_dir=root / "results")
    assert [j["task"] for j in jobs] == [name, "arm_reach"]


def test_unregistered_custom_is_a_clear_error(env):
    root, _ = env
    (root / "t.toml").write_text('[[job]]\nagent = "scripted"\ntasks = ["custom_abcdef012345"]\n')
    with pytest.raises(ValueError, match="not registered"):
        load_suite(root / "t.toml", results_dir=root / "results")


def test_all_does_not_expand_to_custom(env):
    root, name = env
    (root / "t.toml").write_text('[[job]]\nagent = "scripted"\ntasks = "all"\n')
    assert name not in [j["task"] for j in load_suite(root / "t.toml", results_dir=root / "results")]


def test_suite_runs_custom_task_end_to_end_and_resumes(env, capsys):
    root, name = env
    assert cli_main(["suite", "s.toml"]) in (0, 1)
    runs = [r for r in load_results(root / "results") if r.task == name]
    assert len(runs) == 1 and runs[0].attempts_used == 1
    capsys.readouterr()
    assert cli_main(["suite", "s.toml", "--dry-run"]) == 0
    assert capsys.readouterr().out.count("would skip") == 2
