"""Regression tests for the independent review of the custom-spec CLI (issues #68-#75)."""

from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path

import pytest

from robocoder import cli
from robocoder.customtasks import CustomTaskError, load_registered, register_spec
from robocoder.spec import CustomTaskSpec, compile_task, spec_hash

ARM = {
    "rig": "arm_reach", "goal": "reach", "target": [0.4, 0.0, 0.5], "tolerance": 0.04, "time_limit": 6.0,
    "check": {"op": "all", "terms": [
        {"op": "held_for", "seconds": 0.5, "term": {"op": "reached", "subject": "ee", "at": "target", "tol": 0.04}},
        {"op": "within_limit", "subject": "ee", "quantity": "speed", "max": 0.1},
    ]},
}
PUSH = {"rig": "block_push", "goal": "push", "target": [0.2, 0.1, 0], "tolerance": 0.05, "time_limit": 15}
TRIVIAL = {**ARM, "check": {"op": "any", "terms": [
    {"op": "within_limit", "subject": "ee", "quantity": "radius", "max": 2.0},
    {"op": "reached", "subject": "ee", "at": "target", "tol": 0.04}]}}
REF = Path(__file__).resolve().parent.parent / "robocoder" / "tasks" / "arm_reach" / "reference_controller.py"
TASKS_DIR = Path(__file__).resolve().parent.parent / "robocoder" / "tasks"


def spec_of(d: dict) -> CustomTaskSpec:
    return CustomTaskSpec.from_json(json.dumps(d))


def name_of(d: dict) -> str:
    return f"custom_{spec_hash(spec_of(d))[:12]}"


def brief(d: dict) -> str:
    return compile_task(spec_of(d)).readme_path.read_text()


@pytest.fixture
def cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ROBOCODER_CUSTOM_SPECS_DIR", raising=False)
    return tmp_path


def plant_trivial(cwd: Path) -> str:
    """Write a gate-failing spec into the registry under its true hash name (bypassing register_spec's gate)."""
    name = name_of(TRIVIAL)
    reg = cwd / "results" / "custom_specs"
    reg.mkdir(parents=True)
    (reg / f"{name}.json").write_text(spec_of(TRIVIAL).to_json())
    return name


# ---- #68 -------------------------------------------------------------------------------------------------------
def test_68_push_brief_does_not_claim_all_lists_and_marks_yaw_scalar():
    text = brief(PUSH)
    assert "all lists of floats" not in text
    assert re.search(r"block_yaw`[^\n]*(scalar|single float)", text)
    assert re.search(r"block_yaw_rate`[^\n]*(scalar|single float)", text)


def test_68_arm_brief_keeps_its_own_heading():
    assert "## Observation (`obs` dict, all lists of floats)" in brief(ARM)


# ---- #69 -------------------------------------------------------------------------------------------------------
def test_69_planted_trivial_entry_rejected_everywhere(cwd, capsys):
    name = plant_trivial(cwd)
    with pytest.raises(CustomTaskError, match="trivially satisfied"):
        load_registered(name)
    with pytest.raises(SystemExit) as e:
        cli.main(["run", "--agent", "scripted", "--task", name])
    assert e.value.code == 2
    assert "trivially satisfied" in capsys.readouterr().err
    with pytest.raises(SystemExit) as e:
        cli.main(["eval", name, str(REF), "--no-render"])
    assert e.value.code == 2
    assert "trivially satisfied" in capsys.readouterr().err
    assert not list((cwd / "results").glob("*.json"))


def test_69_replay_regrade_leaderboard_do_not_crash_on_planted(cwd):
    from robocoder.customtasks import find_task

    name = plant_trivial(cwd)
    assert find_task(name) is None


# ---- #70 -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cmd", ["reference", "audit"])
def test_70_reference_audit_reject_custom_names_cleanly(cwd, cmd, capsys):
    spec = spec_of(ARM)
    register_spec(spec)
    with pytest.raises(SystemExit) as e:
        cli.main([cmd, "--task", name_of(ARM)])
    assert e.value.code == 2
    assert "built-in" in capsys.readouterr().err


# ---- #71 -------------------------------------------------------------------------------------------------------
def test_71_empty_spec_path_run_and_eval(cwd, capsys):
    assert cli.main(["run", "--spec", "", "--agent", "scripted"]) == 2
    assert "spec invalid" in capsys.readouterr().err
    assert cli.main(["eval", "--spec", "", str(REF), "--no-render"]) == 2
    assert "spec invalid" in capsys.readouterr().err
    assert not (cwd / "results").exists()


# ---- #72 -------------------------------------------------------------------------------------------------------
def test_72_arm_brief_describes_safety_envelope_from_toml():
    text = brief(ARM)
    cfg = tomllib.loads((TASKS_DIR / "arm_reach" / "safety.toml").read_text())
    assert "## Safety envelope" in text
    sec = text.split("## Safety envelope", 1)[1].split("\n## ", 1)[0]
    for key in ("qd_max", "max_action_delta", "table_z"):
        assert f"{cfg[key]:g}" in sec, key
    for v in (*cfg["ee_box_min"], *cfg["ee_box_max"]):
        assert f"{v:g}" in sec
    assert "safety_floor" in sec or "safety_" in sec
    assert "fails with reason `timeout`" not in text
    assert "timeout" in text  # still mentions the timeout outcome in some form


@pytest.mark.parametrize("d", [ARM, PUSH])
def test_72_wording_nits(d):
    text = brief(d)
    assert text.count("each clipped") <= 1
    assert "The goal below is fixed" not in text


def test_72_push_has_no_safety_section():
    assert not (TASKS_DIR / "block_push" / "safety.toml").exists()
    assert "## Safety envelope" not in brief(PUSH)


# ---- #73 -------------------------------------------------------------------------------------------------------
def test_73_symlinked_results_parent_rejected_on_write(cwd):
    (cwd / "elsewhere").mkdir()
    (cwd / "results").symlink_to(cwd / "elsewhere")
    with pytest.raises(CustomTaskError, match="symlink"):
        register_spec(spec_of(ARM))
    assert list((cwd / "elsewhere").iterdir()) == []


def test_73_symlinked_parent_rejected_on_read_and_explicit_dir(cwd):
    register_spec(spec_of(ARM))
    name = name_of(ARM)
    (cwd / "results").rename(cwd / "real_results")
    (cwd / "results").symlink_to(cwd / "real_results")
    with pytest.raises(CustomTaskError, match="symlink"):
        load_registered(name)
    link = cwd / "linkparent"
    link.symlink_to(cwd / "real_results")
    with pytest.raises(CustomTaskError, match="symlink"):
        register_spec(spec_of(ARM), link / "custom_specs")
    with pytest.raises(CustomTaskError, match="symlink"):
        load_registered(name, link / "custom_specs")


# ---- #74 -------------------------------------------------------------------------------------------------------
def test_74_spec_check_refuses_symlink_fifo_and_huge(cwd, capsys):
    real = cwd / "real.json"
    real.write_text(json.dumps(ARM))
    (cwd / "link.json").symlink_to(real)
    assert cli.main(["spec", "check", "link.json"]) == 2
    assert "symlink" in capsys.readouterr().err
    os.mkfifo(cwd / "fifo.json")
    assert cli.main(["spec", "check", "fifo.json"]) == 2
    assert "not a regular file" in capsys.readouterr().err
    (cwd / "big.json").write_text(" " * (70 * 1024))
    assert cli.main(["spec", "check", "big.json"]) == 2
    assert "too large" in capsys.readouterr().err
    assert cli.main(["spec", "check", "real.json"]) == 0


# ---- #75 -------------------------------------------------------------------------------------------------------
def test_75_eval_usage_errors_use_eval_subparser(cwd, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["eval", str(REF)])
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("usage: robocoder eval")
    assert "robocoder eval: error:" in err
    with pytest.raises(SystemExit):
        cli.main(["eval", "nosuch", str(REF)])
    assert "robocoder eval: error:" in capsys.readouterr().err


# ---- version -----------------------------------------------------------------------------------------------------
def test_custom_version_is_int_and_json_safe():
    t = compile_task(spec_of(ARM))
    assert isinstance(t.version, int) and t.version < 2**53
