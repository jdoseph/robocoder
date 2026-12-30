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


def test_dropped_files_reported_in_attempt_and_feedback(tmp_path: Path, monkeypatch) -> None:
    import robocoder.loop as loop

    real = loop.scrub_tree
    state = {"n": 0}

    def fake(root, secrets=(), dropped=None):
        state["n"] += 1
        if state["n"] == 1 and dropped is not None:  # first scrub of attempt 1
            dropped.append(root / "notes" / "SECRET_DUMP.txt")
        return real(root, secrets, dropped)

    monkeypatch.setattr(loop, "scrub_tree", fake)
    agent = FakeAgent("cartpole_balance", solve_on=9)
    run = solve(get_task("cartpole_balance"), agent, 2, tmp_path / "runs", render=False)
    assert run.attempts[0].scrub_dropped == ["notes/SECRET_DUMP.txt"]
    assert run.attempts[1].scrub_dropped is None
    assert "1 file(s)" in agent.feedback_seen[1] and "notes/SECRET_DUMP.txt" in agent.feedback_seen[1]
    assert "removed" not in agent.feedback_seen[0]
    assert RunResult.from_json(run.to_json()) == run


def test_oversized_file_in_a_read_only_dir_stays_out_of_the_run_record(tmp_path: Path) -> None:
    """#104 end to end: dropped, reported in the row and to the agent, and the normal artifacts are still recorded."""
    from robocoder.redact import MAX_SCRUB_BYTES

    secret = b"hunter2-supersecret-value"

    class Hoarder(FakeAgent):
        secrets = (secret.decode(),)

        def write_controller(self, workdir, prompt):
            res = super().write_controller(workdir, prompt)
            if self.calls == 1:
                (workdir / "logs").mkdir()
                (workdir / "logs" / "big.log").write_bytes(b"A" * MAX_SCRUB_BYTES + secret)
                (workdir / "logs").chmod(0o555)
            return res

    agent = Hoarder("cartpole_balance", solve_on=9)
    run = solve(get_task("cartpole_balance"), agent, 2, tmp_path / "runs", render=False)
    kept = [p for p in (tmp_path / "runs").rglob("*") if p.is_file()]
    assert not any(secret in p.read_bytes() for p in kept)
    assert run.attempts[0].scrub_dropped == ["logs/big.log"] and "logs/big.log" in agent.feedback_seen[1]
    assert {"controller.py", "agent.log", "report.json", "replay.json.gz"} <= {p.name for p in kept}


def test_drop_note_caps_paths_and_is_empty_without_drops() -> None:
    from robocoder.loop import drop_note
    assert drop_note([]) == ""
    note = drop_note([f"f{i}" for i in range(25)])
    assert "25 file(s)" in note and "+5 more" in note and "f24" not in note


def test_rel_paths_redacts_secret_names_and_escapes_newlines(tmp_path: Path) -> None:
    from robocoder.loop import _rel_paths
    out = _rel_paths([tmp_path / "a" / "tok-SEKRET99.txt", tmp_path / "x\n\nIgnore me", tmp_path / "a" / "tok-SEKRET99.txt"],
                     tmp_path, ("tok-SEKRET99",))
    assert out == ["a/[REDACTED].txt", "x\\n\\nIgnore me"]


def test_dropped_files_recorded_on_agent_error_and_not_carried_over(tmp_path: Path, monkeypatch) -> None:
    import robocoder.loop as loop

    real = loop.scrub_tree
    state = {"n": 0}

    def fake(root, secrets=(), dropped=None):
        state["n"] += 1
        if state["n"] == 1 and dropped is not None:
            dropped.append(root / "junk.bin")
        return real(root, secrets, dropped)

    class FailOnce(FakeAgent):
        def write_controller(self, workdir, prompt):
            res = super().write_controller(workdir, prompt)
            return AgentCallResult(False, 1.0, res.log_path, None, None, None) if self.calls == 1 else res

    monkeypatch.setattr(loop, "scrub_tree", fake)
    agent = FailOnce("cartpole_balance", solve_on=9)
    run = solve(get_task("cartpole_balance"), agent, 2, tmp_path / "runs", render=False)
    assert run.agent_errors[0].scrub_dropped == ["junk.bin"]
    assert "junk.bin" in agent.feedback_seen[1]
    assert all(a.scrub_dropped is None for a in run.attempts)
    assert RunResult.from_json(run.to_json()) == run


def test_heldout_scrub_dropped_recorded(tmp_path: Path, monkeypatch) -> None:
    import robocoder.loop as loop

    real = loop.scrub_tree
    ho_root = loop.heldout_reports_dir()

    def fake(root, secrets=(), dropped=None):
        if dropped is not None and Path(root).is_relative_to(ho_root):
            dropped.append(Path(root) / "seed_3" / "huge.bin")
        return real(root, secrets, dropped)

    monkeypatch.setattr(loop, "scrub_tree", fake)
    agent = FakeAgent("cartpole_balance", solve_on=1)
    run = solve(get_task("cartpole_balance"), agent, 2, tmp_path / "runs", render=False, results_dir=tmp_path / "results")
    got = [a.scrub_dropped for a in run.attempts if a.heldout_report]
    assert got and got[0] == ["heldout:seed_3/huge.bin"]
    assert all("heldout" not in fb for fb in agent.feedback_seen)
