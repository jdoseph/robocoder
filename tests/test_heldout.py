import json
import shutil
from pathlib import Path

from robocoder.agents.base import AgentCallResult
from robocoder.heldout import heldout_seeds, overfit_arm_reach_source
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import RunResult


class FileAgent:
    name = "fake"
    model = "default"

    def __init__(self, source: Path | str) -> None:
        self.source = source
        self.feedback: list[str] = []

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        self.feedback.append((workdir / "FEEDBACK.md").read_text())
        if isinstance(self.source, Path):
            shutil.copy(self.source, workdir / "controller.py")
        else:
            (workdir / "controller.py").write_text(self.source)
        (workdir / "agent.log").write_text("x")
        return AgentCallResult(True, 0.1, workdir / "agent.log", 1, 1, 0.0)


def test_reference_solved_with_full_heldout(tmp_path: Path) -> None:
    task = get_task("arm_reach")
    run = solve(task, FileAgent(task.reference_path), 1, tmp_path / "runs", render=False)
    assert run.solved and run.heldout_passed is True and run.heldout_pass_rate == 1.0
    assert run.attempts[0].heldout_pass_rate == 1.0


def test_overfit_controller_not_solved_and_seeds_hidden(tmp_path: Path) -> None:
    task = get_task("arm_reach")
    agent = FileAgent(overfit_arm_reach_source(task))
    run = solve(task, agent, 2, tmp_path / "runs", tmp_path / "results", render=False)

    assert not run.solved
    assert run.attempts_used == 2
    a = run.attempts[0]
    assert a.passed is False and a.heldout_passed is False and a.heldout_pass_rate < 1.0
    failed = round((1 - a.heldout_pass_rate) * len(heldout_seeds(task.name)))
    assert a.message == f"This controller passed the visible seeds but failed {failed} of {len(heldout_seeds(task.name))} held-out seeds."
    assert a.message in agent.feedback[1]

    seeds = [str(s) for s in heldout_seeds(task.name)]
    for path in (tmp_path / "runs").rglob("*"):
        if path.is_file() and path.suffix in {".md", ".py", ".json", ".log"} and "eval" not in path.parts:
            text = path.read_text()
            assert not any(s in text for s in seeds), path
    assert not (tmp_path / "runs" / "attempt_1" / "eval" / "seed_1000").exists()


def test_old_results_load_with_none_defaults() -> None:
    old = {
        "agent": "a", "model": "default", "task": "t", "solved": True, "attempts_used": 1,
        "attempts": [{"attempt": 1, "passed": True, "failure_reasons": [], "agent_seconds": 1.0, "eval_seconds": 1.0}],
        "total_wall_seconds": 1.0, "started_at": "2026-01-01T00:00:00", "harness_version": "0", "git_commit": None,
    }
    run = RunResult.from_json(json.dumps(old))
    assert run.heldout_pass_rate is None and run.attempts[0].heldout_passed is None
