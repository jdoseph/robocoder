import json
import shutil
from pathlib import Path

import pytest

from robocoder.agents import ScriptedAgent
from robocoder.agents.base import AgentCallResult
from robocoder.agents.claude import parse_result
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import RunResult


class FakeAgent:
    name = "fake"
    model = "default"

    def __init__(self, task_name: str, solve_on: int) -> None:
        self.reference = get_task(task_name).reference_path
        self.solve_on = solve_on
        self.calls = 0
        self.feedback_seen: list[str] = []

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        self.calls += 1
        self.feedback_seen.append((workdir / "FEEDBACK.md").read_text())
        if self.calls == self.solve_on:
            shutil.copy(self.reference, workdir / "controller.py")
        log = workdir / "agent.log"
        log.write_text("fake")
        return AgentCallResult(True, 1.5, log, 100, 20, 0.01)


def test_fake_agent_solves_on_second_attempt(tmp_path: Path) -> None:
    agent = FakeAgent("cartpole_balance", solve_on=2)
    results = tmp_path / "results"
    run = solve(get_task("cartpole_balance"), agent, 4, tmp_path / "runs", results, render=False)

    assert run.solved and run.attempts_used == 2
    first, second = run.attempts
    assert not first.passed and first.failure_reasons and "seed" in first.message
    assert second.passed and second.failure_reasons == []
    assert second.controller_code == get_task("cartpole_balance").reference_path.read_text()
    assert "+" in second.diff_from_previous and "-" in second.diff_from_previous
    assert (second.input_tokens, second.output_tokens, second.cost_usd) == (100, 20, 0.01)
    assert "No previous attempt" in agent.feedback_seen[0]
    assert "FAILED" in agent.feedback_seen[1]

    [saved] = [p for p in results.glob("*.json")]
    assert RunResult.from_json(saved.read_text()) == run
    assert (results / "controllers" / f"{saved.stem}.py").read_text() == second.controller_code
    assert run.run_id in saved.name


def test_scripted_agent_does_not_solve(tmp_path: Path) -> None:
    run = solve(get_task("cartpole_balance"), ScriptedAgent(), 2, tmp_path / "runs", render=False)
    assert not run.solved and run.attempts_used == 2
    assert all(not a.passed for a in run.attempts)
    assert run.attempts[0].cost_usd is None and run.attempts[0].diff_from_previous == ""


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_clip_is_written_when_rendering(tmp_path: Path) -> None:
    agent = FakeAgent("arm_reach", solve_on=1)
    results = tmp_path / "results"
    run = solve(get_task("arm_reach"), agent, 1, tmp_path / "runs", results)
    clip = run.attempts[0].clip
    assert clip == f"clips/{run.run_id}_a1.mp4"
    assert (results / clip).stat().st_size > 0


def test_parse_claude_result_json() -> None:
    out = json.dumps({
        "result": "done",
        "total_cost_usd": 0.123,
        "usage": {"input_tokens": 10, "cache_creation_input_tokens": 5, "cache_read_input_tokens": 100, "output_tokens": 7},
    })
    assert parse_result(out) == (115, 7, 0.123)
    assert parse_result("not json") == (None, None, None)
