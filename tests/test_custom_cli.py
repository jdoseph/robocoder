"""Custom ("any") tasks from the command line: run --spec, registry, eval, replay, regrade, leaderboard, richer brief."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from robocoder import cli
from robocoder.customtasks import (
    MAX_SPEC_BYTES,
    CustomTaskError,
    default_registry_dir,
    load_registered,
    read_spec_text,
    register_spec,
)
from robocoder.spec import CustomTaskSpec, compile_task, render_brief, spec_hash
from robocoder.taskversion import task_hash
from robocoder.tasks import TASKS

ARM = {
    "rig": "arm_reach", "goal": "reach", "target": [0.4, 0.0, 0.5], "tolerance": 0.04, "time_limit": 6.0,
    "check": {"op": "all", "terms": [
        {"op": "held_for", "seconds": 0.5, "term": {"op": "reached", "subject": "ee", "at": "target", "tol": 0.04}},
        {"op": "within_limit", "subject": "ee", "quantity": "speed", "max": 0.1},
    ]},
}
REF = Path(__file__).resolve().parent.parent / "robocoder" / "tasks" / "arm_reach" / "reference_controller.py"


def name_of(d: dict) -> str:
    return f"custom_{spec_hash(CustomTaskSpec.from_json(json.dumps(d)))[:12]}"


@pytest.fixture
def cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ROBOCODER_CUSTOM_SPECS_DIR", raising=False)
    return tmp_path


@pytest.fixture
def spec_file(cwd):
    p = cwd / "spec.json"
    p.write_text(json.dumps(ARM))
    return p


def run_spec(*extra):
    return cli.main(["run", "--spec", "spec.json", "--agent", "scripted", "--max-attempts", "1", *extra])


def test_run_spec_end_to_end_writes_result_and_registry(cwd, spec_file, capsys):
    rc = run_spec()
    name = name_of(ARM)
    out = capsys.readouterr().out
    assert rc == 1  # the scripted zero-action stub does not solve it
    assert name in out and "unsolved" in out
    reg = cwd / "results" / "custom_specs" / f"{name}.json"
    assert reg.is_file() and json.loads(reg.read_text())["rig"] == "arm_reach"
    results = [p for p in (cwd / "results").glob("*.json") if p.name != "index.json"]
    assert len(results) == 1
    data = json.loads(results[0].read_text())
    assert data["task"] == name and data["task_hash"] == task_hash(compile_task(CustomTaskSpec.from_json(json.dumps(ARM))))
    assert isinstance(data["task_version"], int)
    assert name not in TASKS  # still not a built-in
    assert any((cwd / "runs").glob(f"*_{name}"))


def test_task_name_after_registration_and_comma_list(cwd, spec_file, capsys):
    run_spec()
    capsys.readouterr()
    name = name_of(ARM)
    rc = cli.main(["run", "--agent", "scripted", "--task", f"{name}", "--max-attempts", "1"])
    assert rc == 1 and name in capsys.readouterr().out
    rc = cli.main(["run", "--agent", "scripted", "--task", f"cartpole_balance,{name}", "--max-attempts", "1"])
    out = capsys.readouterr().out
    assert rc == 1 and "cartpole_balance" in out and name in out


def test_unregistered_custom_name_is_usage_error(cwd, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["run", "--agent", "scripted", "--task", "custom_0123456789ab"])
    assert e.value.code == 2
    assert "unknown task 'custom_0123456789ab'" in capsys.readouterr().err
    assert not (cwd / "results").exists()


def test_unknown_builtin_message_unchanged(cwd, capsys):
    with pytest.raises(SystemExit):
        cli.main(["run", "--agent", "scripted", "--task", "nosuch"])
    assert "unknown task 'nosuch'; available: cartpole_balance" in capsys.readouterr().err


def test_invalid_spec_exit_2_and_writes_nothing(cwd, capsys):
    (cwd / "bad.json").write_text(json.dumps({**ARM, "tolerance": 5.0}))
    assert cli.main(["run", "--spec", "bad.json", "--agent", "scripted"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("spec invalid: ") and "tolerance" in err
    assert not (cwd / "results").exists() and not (cwd / "runs").exists()


def test_trivial_spec_rejected_by_gate(cwd, capsys):
    spec = {**ARM, "check": {"op": "any", "terms": [
        {"op": "within_limit", "subject": "ee", "quantity": "radius", "max": 2.0},
        {"op": "reached", "subject": "ee", "at": "target", "tol": 0.04}]}}
    (cwd / "t.json").write_text(json.dumps(spec))
    assert cli.main(["run", "--spec", "t.json", "--agent", "scripted"]) == 2
    assert "trivially satisfied" in capsys.readouterr().err
    assert not (cwd / "results").exists()


def test_missing_spec_file_is_clear_error(cwd, capsys):
    assert cli.main(["run", "--spec", "nope.json", "--agent", "scripted"]) == 2
    assert "spec invalid: " in capsys.readouterr().err


def test_spec_and_task_together_rejected(cwd, spec_file, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["run", "--spec", "spec.json", "--task", "arm_reach", "--agent", "scripted"])
    assert e.value.code == 2
    assert "not allowed with" in capsys.readouterr().err


def test_neither_task_nor_spec_rejected(cwd, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["run", "--agent", "scripted"])
    assert e.value.code == 2


def test_eval_with_spec_and_with_name(cwd, spec_file, capsys):
    rc = cli.main(["eval", "--spec", "spec.json", str(REF), "--no-render", "--out", "o1"])
    out = capsys.readouterr().out
    assert rc == 0 and name_of(ARM) in out and "PASSED" in out
    rc = cli.main(["eval", name_of(ARM), str(REF), "--no-render", "--out", "o2"])
    assert rc == 0 and "PASSED" in capsys.readouterr().out
    assert (cwd / "o1" / "report.json").is_file()


def test_eval_bad_arity_and_unregistered(cwd, spec_file, capsys):
    with pytest.raises(SystemExit):
        cli.main(["eval", str(REF)])  # task missing
    with pytest.raises(SystemExit):
        cli.main(["eval", "custom_0123456789ab", str(REF)])
    assert "unknown task" in capsys.readouterr().err


def test_replay_verifies_custom_episode(cwd, spec_file, capsys):
    cli.main(["eval", "--spec", "spec.json", str(REF), "--no-render", "--out", "o1"])
    capsys.readouterr()
    assert cli.main(["replay", "o1"]) == 0
    assert "verified" in capsys.readouterr().out
    # a different process with no registry cannot rebuild the task: reported, not crashed
    (cwd / "results" / "custom_specs" / f"{name_of(ARM)}.json").unlink()
    assert cli.main(["replay", "o1"]) == 1
    assert "task_changed" in capsys.readouterr().out


def test_workers_two_resolve_custom_tasks(cwd, spec_file, capsys):
    rc = run_spec("--trials", "2", "--workers", "2")
    out = capsys.readouterr().out
    assert rc == 1
    assert out.count(name_of(ARM)) >= 2 and "unsolved" in out and "Traceback" not in out
    assert len([p for p in (cwd / "results").glob("*.json")]) == 2


def test_leaderboard_includes_custom_and_not_stale(cwd, spec_file, capsys):
    from robocoder.leaderboard import generate

    run_spec()
    generate(cwd / "results", cwd / "LB.md", cwd / "docs" / "index.html")
    md = (cwd / "LB.md").read_text()
    assert name_of(ARM) in md and "older or unknown task rules" not in md
    idx = json.loads((cwd / "results" / "index.json").read_text())
    assert idx[0]["task"] == name_of(ARM)
    # unregistered -> flagged as unknown rules
    (cwd / "results" / "custom_specs" / f"{name_of(ARM)}.json").unlink()
    generate(cwd / "results", cwd / "LB.md", cwd / "docs" / "index.html")
    assert "older or unknown task rules" in (cwd / "LB.md").read_text()


def test_builtin_leaderboard_unchanged_without_custom_runs(cwd):
    from robocoder.leaderboard import stale_runs_count

    assert stale_runs_count([]) == 0


def test_regrade_custom_up_to_date_and_unregistered(cwd, spec_file, capsys):
    run_spec()
    capsys.readouterr()
    assert cli.main(["regrade", "--dry-run"]) == 0
    assert "up to date" in capsys.readouterr().out
    (cwd / "results" / "custom_specs" / f"{name_of(ARM)}.json").unlink()
    assert cli.main(["regrade", "--dry-run"]) == 0
    assert "not registered" in capsys.readouterr().out


def test_leak_audit_infers_custom_task(cwd, spec_file, capsys):
    run_spec()
    capsys.readouterr()
    rd = next((cwd / "runs").iterdir())
    assert cli.main(["leak-audit", str(rd)]) == 0
    assert name_of(ARM) in capsys.readouterr().out


# ---- security -----------------------------------------------------------------------------------------------------
def test_spec_path_symlink_rejected(cwd, spec_file, capsys):
    (cwd / "link.json").symlink_to(spec_file)
    assert cli.main(["run", "--spec", "link.json", "--agent", "scripted"]) == 2
    assert "symlink" in capsys.readouterr().err
    assert not (cwd / "results").exists()


def test_huge_spec_file_rejected(cwd, capsys):
    (cwd / "big.json").write_text(" " * (MAX_SPEC_BYTES + 10) + json.dumps(ARM))
    assert cli.main(["run", "--spec", "big.json", "--agent", "scripted"]) == 2
    assert "too large" in capsys.readouterr().err
    with pytest.raises(CustomTaskError):
        read_spec_text(cwd / "big.json")


def test_non_regular_spec_rejected(cwd, capsys):
    os.mkfifo(cwd / "fifo.json")
    assert cli.main(["run", "--spec", "fifo.json", "--agent", "scripted"]) == 2
    assert "spec invalid" in capsys.readouterr().err


def test_registry_tamper_hash_mismatch_rejected(cwd, spec_file):
    spec = CustomTaskSpec.from_json(json.dumps(ARM))
    register_spec(spec)
    name = name_of(ARM)
    p = cwd / "results" / "custom_specs" / f"{name}.json"
    other = CustomTaskSpec.from_json(json.dumps({**ARM, "time_limit": 7.0}))
    p.write_text(other.to_json())
    with pytest.raises(CustomTaskError, match="hashes to"):
        load_registered(name)
    with pytest.raises(SystemExit):
        cli.main(["run", "--agent", "scripted", "--task", name])
    # re-registering the genuine spec repairs the entry
    register_spec(spec)
    assert load_registered(name).name == name


def test_registry_entry_symlink_and_bad_names_rejected(cwd, spec_file):
    spec = CustomTaskSpec.from_json(json.dumps(ARM))
    register_spec(spec)
    name = name_of(ARM)
    p = cwd / "results" / "custom_specs" / f"{name}.json"
    real = cwd / "real.json"
    real.write_text(p.read_text())
    p.unlink()
    p.symlink_to(real)
    with pytest.raises(CustomTaskError, match="symlink"):
        load_registered(name)
    for bad in ["../x", "custom_../../etc", "custom_ABCDEF012345", "custom_0123456789abc", "custom_0123456789a", "arm_reach", "custom_0123456789ab/../x"]:
        with pytest.raises(CustomTaskError):
            load_registered(bad)


def test_registry_dir_symlink_rejected(cwd, spec_file):
    (cwd / "elsewhere").mkdir()
    (cwd / "results").mkdir()
    (cwd / "results" / "custom_specs").symlink_to(cwd / "elsewhere")
    with pytest.raises(CustomTaskError, match="symlink"):
        register_spec(CustomTaskSpec.from_json(json.dumps(ARM)))
    assert list((cwd / "elsewhere").iterdir()) == []


def test_hostile_strings_cannot_escape(cwd, capsys):
    evil = {**ARM, "rig": "../../etc/passwd", "goal": "$(touch pwned); `id`"}
    (cwd / "evil.json").write_text(json.dumps(evil))
    assert cli.main(["run", "--spec", "evil.json", "--agent", "scripted"]) == 2
    assert not (cwd / "pwned").exists() and not (cwd / "results").exists()
    # content never reaches a path: registry names derive only from the hex hash
    good = {**ARM, "check": {"op": "reached", "subject": "ee", "at": "target", "tol": 0.04}}
    (cwd / "g.json").write_text(json.dumps(good))
    run_rc = cli.main(["run", "--spec", "g.json", "--agent", "scripted", "--max-attempts", "1"])
    assert run_rc in (0, 1)
    files = sorted(p.name for p in (cwd / "results" / "custom_specs").iterdir())
    assert files == [f"{name_of(good)}.json"]
    assert (cwd / "evil.json").exists() and not (cwd / "etc").exists()


def test_env_override_registry_dir(cwd, spec_file, monkeypatch):
    monkeypatch.setenv("ROBOCODER_CUSTOM_SPECS_DIR", str(cwd / "elsewhere"))
    assert default_registry_dir() == cwd / "elsewhere"
    run_spec()
    assert (cwd / "elsewhere" / f"{name_of(ARM)}.json").is_file()
    assert not (cwd / "results" / "custom_specs").exists()


# ---- richer brief ---------------------------------------------------------------------------------------------------
def test_brief_arm_has_all_sections():
    spec = CustomTaskSpec.from_json(json.dumps(ARM))
    text = compile_task(spec).readme_path.read_text()
    for needle in ["`q`", "`qd`", "`ee`", "`ee_vel`", "`target`", "rad/s", "m/s", "[-15, 15]", "shoulder_torque", "Gravity 9.81",
                   "50 Hz", "6 s", "300 control steps", "within 0.04 m", "speed is at most 0.1 m/s", "held continuously for 0.5 s",
                   "(0.4, 0.5)", "Spec hash: " + spec_hash(spec), "## Start", "## Success", "## Physics", "## Action", "## Observation"]:
        assert needle in text, needle


def test_brief_push_has_all_sections():
    spec = CustomTaskSpec.from_json(json.dumps({"rig": "block_push", "goal": "push", "target": [0.2, 0.1, 0], "tolerance": 0.05, "time_limit": 15}))
    text = compile_task(spec).readme_path.read_text()
    for needle in ["`pusher`", "`block_vel`", "`goal`", "[-0.5, 0.5]", "velocity servo", "friction", "15 s", "750 control steps", "(0.2, 0.1)", "the block is within 0.05 m"]:
        assert needle in text, needle


def test_brief_is_deterministic_and_covered_by_task_hash():
    spec = CustomTaskSpec.from_json(json.dumps(ARM))
    assert render_brief(spec, "n", "h") == render_brief(spec, "n", "h")
    a = compile_task(spec)
    other = CustomTaskSpec.from_json(json.dumps({**ARM, "time_limit": 7.0}))
    assert task_hash(a) != task_hash(compile_task(other))


PINNED_BUILTIN_HASHES = {
    "cartpole_balance": "77c52e86e40156e72dc7f52fdb185ce7691ece170ac3b32225af982f7c0941e0",
    "arm_reach": "d1e29a5efea04fd7142d5b2d1eb02098c599facdf6971cf82cbf7b66112becf2",
    "block_push": "cae69375a08997e06689eb119de4bbe042040e571051b147d5c3765ebf8df285",
    "pick_place": "9b001e6b9beea1da752e0867fb3691eceeb2dfe50f1791700d0f26a40604f738",
    "biped_balance": "fdc03c79a6197e19ef3ccb227bc5e3df2d54b7f4c36ca1403fd739fece0136c2",
    "so101_reach": "ccf638acee3cb6b054bbd1b39c6ea6ef3bd37314f5a3b5b954377404ff0fd4f8",
    "so101_pick_place": "2bbd66ec0fa16adcd5f16bbd3d429d2698d91d672f53750f04824567650aeec3",
}


def test_builtin_task_hashes_unchanged():
    """The custom-task work (registry, richer brief) must not move any built-in task_hash."""
    hashes = {n: task_hash(t) for n, t in TASKS.items()}
    assert {n: hashes[n] for n in PINNED_BUILTIN_HASHES} == PINNED_BUILTIN_HASHES
    # the ladder tasks were added after the pin; they only need to exist and be distinct
    extra = set(hashes) - set(PINNED_BUILTIN_HASHES)
    assert {"cartpole_swingup", "block_push_wall", "acrobot_swingup"} <= extra
    assert len(set(hashes.values())) == len(hashes)
