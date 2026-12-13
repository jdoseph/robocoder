"""Exit codes: 0 solved / 1 failed on merit / 2 incomplete (agent error, usage limit) or usage error."""
from __future__ import annotations

import pytest

from robocoder.cli import main as cli_main
from robocoder.types import RunResult

SUITE = """
max_attempts = 1

[[job]]
agent = "scripted"
tasks = ["cartpole_balance", "arm_reach"]
"""


def _res(task, solved=False, attempts=1, stopped=None):
    return RunResult(
        agent="scripted", model="default", task=task, solved=solved, attempts_used=attempts, attempts=[],
        total_wall_seconds=0.0, started_at="t", harness_version="x", git_commit="deadbeef",
        run_id=f"r_{task}", stopped_reason=stopped,
    )


def _patch(monkeypatch, outcomes):
    def fake(job):
        return job, outcomes[job["task"]]

    monkeypatch.setattr("robocoder.cli._run_trial_job", fake)


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("robocoder.loop.git_commit", lambda: "deadbeef")
    (tmp_path / "s.toml").write_text(SUITE)


CASES = [
    ({"cartpole_balance": _res("cartpole_balance", True), "arm_reach": _res("arm_reach", True)}, 0),
    ({"cartpole_balance": _res("cartpole_balance", True), "arm_reach": _res("arm_reach")}, 1),
    ({"cartpole_balance": _res("cartpole_balance", stopped="agent_limit", attempts=0),
      "arm_reach": _res("arm_reach", stopped="agent_error", attempts=0)}, 2),
    ({"cartpole_balance": _res("cartpole_balance", stopped="agent_limit", attempts=0), "arm_reach": _res("arm_reach")}, 1),
    ({"cartpole_balance": _res("cartpole_balance", True), "arm_reach": _res("arm_reach", stopped="agent_error", attempts=0)}, 2),
]


@pytest.mark.parametrize("outcomes,code", CASES)
def test_run_exit_codes(monkeypatch, outcomes, code):
    _patch(monkeypatch, outcomes)
    assert cli_main(["run", "--agent", "scripted", "--task", "cartpole_balance,arm_reach", "--max-attempts", "1"]) == code


@pytest.mark.parametrize("outcomes,code", CASES)
def test_suite_exit_codes(monkeypatch, outcomes, code):
    _patch(monkeypatch, outcomes)
    assert cli_main(["suite", "s.toml"]) == code


def test_suite_job_exception_is_incomplete(monkeypatch):
    def boom(job):
        raise RuntimeError("boom")

    monkeypatch.setattr("robocoder.cli._run_trial_job", boom)
    assert cli_main(["suite", "s.toml"]) == 2
