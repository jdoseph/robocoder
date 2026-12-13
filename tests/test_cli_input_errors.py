"""Bad CLI input gives a one-line usage error (exit 2), not a traceback (issues #11, #12)."""

from __future__ import annotations

import pytest

from robocoder import cli

REF = "robocoder/tasks/cartpole_balance/reference_controller.py"


def _usage_error(argv, capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "error:" in err and "Traceback" not in err
    return err


@pytest.fixture
def ref(request):
    from pathlib import Path

    return str(Path(request.config.rootpath) / REF)


@pytest.mark.parametrize(
    "argv_tail, needle",
    [
        (["nosuch", "{ref}"], "unknown task 'nosuch'"),
        (["cartpole_balance", "/nonexistent_controller.py"], "/nonexistent_controller.py"),
        (["cartpole_balance", "{ref}", "--seeds", "0,,1"], "--seeds"),
        (["cartpole_balance", "{ref}", "--seeds", "abc"], "--seeds"),
        (["cartpole_balance", "{ref}", "--seeds", "-1"], "--seeds"),
        (["cartpole_balance", "{ref}", "--seeds", ""], "--seeds"),
    ],
)
def test_eval_bad_input_is_usage_error(argv_tail, needle, ref, capsys, monkeypatch, tmp_path):
    argv = ["eval"] + [a.replace("{ref}", ref) for a in argv_tail] + ["--no-render", "--out", str(tmp_path / "o")]
    err = _usage_error(argv, capsys, monkeypatch, tmp_path)
    assert needle in err
    assert not (tmp_path / "o").exists()


def test_reference_unknown_task_is_usage_error(capsys, monkeypatch, tmp_path):
    assert "unknown task 'nosuch'" in _usage_error(["reference", "--task", "nosuch"], capsys, monkeypatch, tmp_path)


@pytest.mark.parametrize("task", ["nosuch", "arm_reach,nosuch"])
def test_run_unknown_task_is_usage_error(task, capsys, monkeypatch, tmp_path):
    err = _usage_error(["run", "--agent", "scripted", "--task", task], capsys, monkeypatch, tmp_path)
    assert "unknown task 'nosuch'" in err
    assert not (tmp_path / "results").exists()


@pytest.mark.parametrize("n", ["0", "-3"])
def test_run_max_attempts_below_one_is_rejected_and_writes_nothing(n, capsys, monkeypatch, tmp_path):
    err = _usage_error(["run", "--agent", "scripted", "--task", "arm_reach", "--max-attempts", n], capsys, monkeypatch, tmp_path)
    assert "--max-attempts" in err and ">= 1" in err
    assert not (tmp_path / "results").exists()
    assert not (tmp_path / "runs").exists()


def test_valid_seed_lists_still_parse():
    assert cli.parse_seeds("0,1,2") == [0, 1, 2]
    assert cli.parse_seeds(" 3, 4 ") == [3, 4]
