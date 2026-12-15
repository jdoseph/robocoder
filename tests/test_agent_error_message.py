from __future__ import annotations

from pathlib import Path

from robocoder.agents.base import STDERR_MARK, agent_failure_summary
from robocoder.tasks import get_task
from robocoder.loop import solve
from tests.test_t1_agent_errors import ScriptedOutcomeAgent


def test_summary_prefers_stderr_tail() -> None:
    log = "noise" + STDERR_MARK + "\n" + "\n".join(f"line{i} " + "x" * 40 for i in range(50)) + "\nError: not logged in\n"
    s = agent_failure_summary(log)
    assert "Error: not logged in" in s and "line0 " not in s and len(s) <= 600


def test_summary_json_error_result_and_empty() -> None:
    assert "Invalid API key" in agent_failure_summary('{"is_error": true, "result": "Invalid API key"}')
    assert agent_failure_summary("") == ""


def test_summary_notes_timeout() -> None:
    assert "timed out" in agent_failure_summary("partial\n--- timed out after 600 s ---")


def test_failure_message_in_record_and_feedback_is_redacted(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    log = "x" + STDERR_MARK + "\nclaude: Not logged in, key sk-ant-abcdefghijklmnopqrstuvwxyz123456\n"
    agent = ScriptedOutcomeAgent([(False, log, None), (False, log, None)])
    seen: list[str] = []
    orig = agent.write_controller

    def spy(workdir, prompt):
        fb = workdir / "FEEDBACK.md"
        seen.append(fb.read_text() if fb.exists() else "")
        return orig(workdir, prompt)

    agent.write_controller = spy  # type: ignore[method-assign]
    run = solve(task, agent, max_attempts=1, out_dir=tmp_path / "r", results_dir=tmp_path / "res", render=False,
                max_consecutive_agent_errors=2)
    msg = run.agent_errors[0].message
    assert "Not logged in" in msg and "agent call failed" in msg
    assert "sk-ant-abcdefgh" not in msg
    assert "Not logged in" in seen[1] and "sk-ant-abcdefgh" not in seen[1]


def test_cli_prints_last_agent_error(capsys) -> None:
    from robocoder.cli import _print_result
    from robocoder.types import AgentErrorRecord, RunResult
    import dataclasses
    run = object.__new__(RunResult)
    run.__dict__.update(solved=False, stopped_reason="agent_error", attempts_used=0, heldout_pass_rate=None,
                        heldout_mode=None, total_wall_seconds=1.0, leak_audit=None,
                        agent_errors=[AgentErrorRecord(attempt=1, reason="agent_failed", message="agent call failed: Not logged in",
                                                       agent_seconds=0.1)])
    _print_result({"task": "t", "trial": 0}, run, 1)
    assert "Not logged in" in capsys.readouterr().out


def test_summary_strips_terminal_control_bytes() -> None:
    log = "o" + STDERR_MARK + "\n\x1b]0;pwned\x07boom\r\x1b[2K done\x00\n"
    s = agent_failure_summary(log)
    assert "boom" in s and "done" in s
    assert not any(ord(c) < 32 and c not in "\n\t" for c in s) and "\x7f" not in s
