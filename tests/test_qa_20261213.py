"""Regression tests for bugs found in the 2026-12-13 QA pass (issues #4, #5, #6)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from robocoder.agents.scripted import ScriptedAgent
from robocoder.cli import main as cli_main
from robocoder.leaderboard import tables
from tests.test_t7_mean_trials import _mk_run, _run_web_leaderboard


def _count_calls(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    calls: list[Path] = []
    orig = ScriptedAgent.write_controller

    def wrapped(self: ScriptedAgent, workdir: Path, prompt: str):
        calls.append(workdir)
        return orig(self, workdir, prompt)

    monkeypatch.setattr(ScriptedAgent, "write_controller", wrapped)
    return calls


def _run(*extra: str) -> None:
    cli_main(["run", "--agent", "scripted", "--task", "arm_reach", "--max-attempts", "1", *extra])


# Issue #4: --resume must not reuse results graded under a different held-out configuration.
def test_resume_reruns_when_heldout_config_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ROBOCODER_HELDOUT_SALT", raising=False)
    monkeypatch.delenv("ROBOCODER_HELDOUT_ROUND", raising=False)
    calls = _count_calls(monkeypatch)

    _run()  # public-dev
    assert len(calls) == 1
    _run("--resume")  # same config: skipped
    assert len(calls) == 1

    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "qa-salt-one")
    _run("--resume")  # salted now: public-dev result must not count
    assert len(calls) == 2
    _run("--resume")  # salted, same round: skipped
    assert len(calls) == 2
    _run("--resume", "--heldout-round", "r2")  # new round: rerun
    assert len(calls) == 3
    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "qa-salt-two")
    _run("--resume", "--heldout-round", "r2")  # rotated salt: rerun
    assert len(calls) == 4

    modes = sorted(
        (d["heldout_mode"], d["heldout_round"]) for d in
        (json.loads(p.read_text()) for p in (tmp_path / "results").glob("*.json"))
    )
    assert modes == [("public-dev", None), ("salted", "default"), ("salted", "r2"), ("salted", "r2")]


# Issue #5: --resume must not reuse a result produced under a different attempt budget.
def test_resume_reruns_when_max_attempts_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ROBOCODER_HELDOUT_SALT", raising=False)
    calls = _count_calls(monkeypatch)

    _run()
    data = json.loads(next((tmp_path / "results").glob("*.json")).read_text())
    assert data["max_attempts"] == 1
    _run("--resume")
    assert len(calls) == 1
    cli_main(["run", "--agent", "scripted", "--task", "arm_reach", "--max-attempts", "2", "--resume"])
    assert len(calls) == 1 + 2  # reran with the larger budget (scripted agent never solves)
    cli_main(["run", "--agent", "scripted", "--task", "arm_reach", "--max-attempts", "2", "--resume"])
    assert len(calls) == 3


def test_resume_reruns_legacy_result_without_recorded_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ROBOCODER_HELDOUT_SALT", raising=False)
    calls = _count_calls(monkeypatch)
    _run()
    path = next((tmp_path / "results").glob("*.json"))
    data = json.loads(path.read_text())
    data.pop("max_attempts", None)
    path.write_text(json.dumps(data))
    _run("--resume")
    assert len(calls) == 2


# Issue #6: LEADERBOARD.md and the web viewer must round the mean pass rate identically.
@pytest.mark.parametrize(
    "task_rates",
    [
        [(0, 1), (1, 6), (2, 6), (3, 5)],  # exact 27.5% -> 28%
        [(0, 1), (1, 5), (1, 2), (3, 5)],  # exact 32.5% -> 33%
        [(1, 6), (1, 5), (1, 5), (2, 6)],  # exact 22.5% -> 23%
    ],
)
def test_pass_rate_and_heldout_round_half_up_identically_in_markdown_and_web(task_rates: list[tuple[int, int]]) -> None:
    runs = []
    for t, (k, n) in enumerate(task_rates):
        for i in range(n):
            solved = i < k
            runs.append(_mk_run("a", f"t{t}", solved, 1, 5.0, f"r{t}_{i}", heldout_pass_rate=(1.0 if solved else 0.0)))
    overall, matrix = tables(runs)
    web = _run_web_leaderboard(runs)
    from fractions import Fraction
    exact = sum(Fraction(k, n) for k, n in task_rates) / len(task_rates) * 100
    want = f"{int(exact + Fraction(1, 2))}%"
    assert overall[1][0][4] == want
    assert overall[1][0][11] == want
    assert overall[1] == web["overall"]
    assert matrix[1] == web["matrix"]
