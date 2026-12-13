from __future__ import annotations

from robocoder import cli, leaderboard
from robocoder.types import AgentErrorRecord, RunResult


def _run(task="t", solved=False, stopped=None, errors=0, attempts_used=0, rid="r", agent="a"):
    return RunResult(
        agent=agent, model="default", task=task, solved=solved, attempts_used=attempts_used, attempts=[],
        total_wall_seconds=1.0, started_at="2026-01-01T00:00:00Z", harness_version="0", git_commit=None, run_id=rid, stopped_reason=stopped,
        agent_errors=[AgentErrorRecord(attempt=1, reason="agent_failed", message="x", agent_seconds=1.0) for _ in range(errors)],
    )


def _line(capsys, result):
    cli._print_result({"task": "t", "trial": 1}, result, 1)
    return capsys.readouterr().out


def test_print_result_incomplete(capsys):
    out = _line(capsys, _run(stopped="agent_limit", errors=2))
    assert "INCOMPLETE" in out and "unsolved" not in out
    assert "stopped=agent_limit" in out and "agent_errors=2" in out


def test_print_result_solved_and_unsolved(capsys):
    out = _line(capsys, _run(solved=True, attempts_used=1))
    assert "SOLVED" in out and "agent_errors" not in out and "stopped=" not in out
    out = _line(capsys, _run(attempts_used=2))
    assert "unsolved" in out and "INCOMPLETE" not in out
    assert "agent_errors=1" in _line(capsys, _run(attempts_used=2, errors=1))


def test_summary_line():
    rs = [_run(solved=True, rid="1"), _run(rid="2"), _run(stopped="agent_limit", errors=2, rid="3")]
    assert cli._summary_line(rs) == "Summary: 1 solved, 1 unsolved, 1 incomplete (2 agent errors)"


def test_leaderboard_columns_and_footnote():
    runs = [_run(solved=True, attempts_used=1, rid="1"), _run(stopped="agent_limit", errors=2, rid="2", task="u")]
    overall, matrix = leaderboard.tables(runs)
    h = overall[0]
    assert h[1:4] == ["trials solved / complete", "incomplete", "agent errors"]
    row = overall[1][0]
    assert row[1:4] == ["1 / 1", "1", "2"]
    md = leaderboard.render_markdown(overall, matrix)
    assert leaderboard.INCOMPLETE_NOTE in md
    assert matrix[1][0][matrix[0].index("u")] == "⚠ incomplete: usage limit"


def test_cell_labels():
    assert leaderboard._format_cell([_run(stopped="agent_error")]) == "⚠ incomplete: agent crash"
    assert leaderboard._format_cell([_run(stopped="weird")]) == "⚠ incomplete: weird"
