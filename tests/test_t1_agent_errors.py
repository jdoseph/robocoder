from __future__ import annotations

import json
import subprocess
from dataclasses import asdict
from pathlib import Path

import pytest

from robocoder.agents.base import AgentCallResult
from robocoder.leaderboard import tables
from robocoder.loop import DEFAULT_MAX_CONSECUTIVE_AGENT_ERRORS, detect_agent_limit, solve
from robocoder.tasks import get_task
from robocoder.types import AttemptRecord, RunResult


class ScriptedOutcomeAgent:
    name = "fake"
    model = "default"

    def __init__(self, outcomes: list[tuple[bool, str, str | None]]) -> None:
        self.outcomes = outcomes
        self.calls = 0

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        idx = min(self.calls, len(self.outcomes) - 1)
        self.calls += 1
        ok, log_text, code = self.outcomes[idx]
        if code == "__DELETE__":
            (workdir / "controller.py").unlink(missing_ok=True)
        elif code is not None:
            (workdir / "controller.py").write_text(code)
        log = workdir / "agent.log"
        log.write_text(log_text)
        return AgentCallResult(ok, 0.25, log, 10, 5, 0.01)



def _core(row):
    """Overall row without the incomplete / agent errors columns."""
    return row[:2] + row[4:]


def test_transient_agent_failure_does_not_count_as_attempt(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    ref_code = task.reference_path.read_text()
    agent = ScriptedOutcomeAgent([
        (False, "temporary CLI crash", None),
        (True, "ok", ref_code),
    ])
    results = tmp_path / "results"
    out_dir = tmp_path / "runs"

    run = solve(task, agent, max_attempts=1, out_dir=out_dir, results_dir=results, render=False)

    assert agent.calls == 2
    assert run.solved is True
    assert run.attempts_used == 1
    assert len(run.attempts) == 1
    assert run.attempts[0].attempt == 1
    assert run.attempts[0].passed is True
    assert run.stopped_reason is None
    assert len(run.agent_errors) == 1
    assert run.agent_errors[0].attempt == 1
    assert run.agent_errors[0].reason == "agent_failed"
    assert (out_dir / "agent_error_1" / "agent.log").read_text() == "temporary CLI crash"
    assert (out_dir / "attempt_1" / "eval" / "report.json").exists()

    [saved] = [p for p in results.glob("*.json")]
    raw = json.loads(saved.read_text())
    assert len(raw["agent_errors"]) == 1
    assert raw["stopped_reason"] is None
    assert RunResult.from_json(saved.read_text()) == run


def test_agent_failure_then_failing_attempt_then_solve(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    ref_code = task.reference_path.read_text()
    bad_code = "def control(obs, t):\n    return [0.0]\n"
    agent = ScriptedOutcomeAgent([
        (False, "cli error 1", None),
        (True, "wrote bad controller", bad_code),
        (False, "cli error 2", None),
        (True, "wrote good controller", ref_code),
    ])

    run = solve(task, agent, max_attempts=2, out_dir=tmp_path / "runs", render=False)

    assert agent.calls == 4
    assert run.solved is True
    assert run.attempts_used == 2
    assert [a.attempt for a in run.attempts] == [1, 2]
    assert [e.attempt for e in run.agent_errors] == [1, 2]
    assert [e.reason for e in run.agent_errors] == ["agent_failed", "agent_failed"]
    assert run.stopped_reason is None


def test_controller_unreadable_recorded_as_agent_error_not_attempt(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    ref_code = task.reference_path.read_text()
    agent = ScriptedOutcomeAgent([
        (True, "deleted controller", "__DELETE__"),
        (True, "wrote controller", ref_code),
    ])

    run = solve(task, agent, max_attempts=1, out_dir=tmp_path / "runs", render=False)

    assert run.solved is True
    assert run.attempts_used == 1
    assert len(run.agent_errors) == 1
    assert run.agent_errors[0].reason == "controller_unreadable"
    assert run.stopped_reason is None


@pytest.mark.parametrize(
    "log_text",
    [
        "Error: rate limit exceeded, please retry later",
        "You have reached your usage limit for this period",
        "API error: insufficient quota remaining",
        "HTTP 429 Too Many Requests",
        "status_code=429",
    ],
)
def test_rate_or_usage_limit_stops_run_immediately(tmp_path: Path, log_text: str) -> None:
    task = get_task("cartpole_balance")
    agent = ScriptedOutcomeAgent([
        (False, log_text, None),
        (True, "ok", task.reference_path.read_text()),
    ])

    run = solve(task, agent, max_attempts=4, out_dir=tmp_path / "runs", render=False)

    assert agent.calls == 1
    assert run.solved is False
    assert run.attempts_used == 0
    assert run.attempts == []
    assert run.stopped_reason == "agent_limit"
    assert len(run.agent_errors) == 1
    assert run.agent_errors[0].reason == "agent_limit"


def test_rate_limit_with_zero_exit_and_unchanged_controller_stops_run(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    agent = ScriptedOutcomeAgent([
        (True, "You've hit your usage limit; resets at 14:00", None),
        (True, "ok", task.reference_path.read_text()),
    ])

    run = solve(task, agent, max_attempts=3, out_dir=tmp_path / "runs", render=False)

    assert agent.calls == 1
    assert run.solved is False
    assert run.attempts_used == 0
    assert run.stopped_reason == "agent_limit"
    assert len(run.agent_errors) == 1
    assert run.agent_errors[0].reason == "agent_limit"


def test_detect_agent_limit_avoids_numeric_false_positives(tmp_path: Path) -> None:
    assert detect_agent_limit('{"output_tokens": 429, "duration_ms": 1429}') is None
    assert detect_agent_limit("pole angle reached 0.429 rad") is None
    assert detect_agent_limit("HTTP 429") is not None
    assert detect_agent_limit("Rate limit exceeded") is not None
    assert detect_agent_limit("usage limit reached") is not None
    assert detect_agent_limit("quota exceeded") is not None

    task = get_task("cartpole_balance")
    agent = ScriptedOutcomeAgent([
        (True, '{"output_tokens": 429, "result": "done"}', task.reference_path.read_text()),
    ])
    run = solve(task, agent, max_attempts=1, out_dir=tmp_path / "runs", render=False)
    assert run.solved is True
    assert run.stopped_reason is None
    assert run.agent_errors == []


def test_consecutive_agent_error_cap_stops_broken_cli(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    agent = ScriptedOutcomeAgent([(False, "connection refused", None)])

    run = solve(task, agent, max_attempts=5, out_dir=tmp_path / "runs", render=False)

    assert DEFAULT_MAX_CONSECUTIVE_AGENT_ERRORS == 3
    assert agent.calls == DEFAULT_MAX_CONSECUTIVE_AGENT_ERRORS
    assert run.solved is False
    assert run.attempts_used == 0
    assert run.attempts == []
    assert run.stopped_reason == "agent_error"
    assert len(run.agent_errors) == DEFAULT_MAX_CONSECUTIVE_AGENT_ERRORS
    assert all(e.reason == "agent_failed" for e in run.agent_errors)


def test_consecutive_error_counter_resets_after_evaluated_attempt(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    bad_code = "def control(obs, t):\n    return [0.0]\n"
    ref_code = task.reference_path.read_text()
    agent = ScriptedOutcomeAgent([
        (False, "err 1", None),
        (False, "err 2", None),
        (True, "attempt 1", bad_code),
        (False, "err 3", None),
        (False, "err 4", None),
        (True, "attempt 2", ref_code),
    ])

    run = solve(task, agent, max_attempts=2, out_dir=tmp_path / "runs", render=False)

    assert agent.calls == 6
    assert run.solved is True
    assert run.attempts_used == 2
    assert len(run.agent_errors) == 4
    assert run.stopped_reason is None


def test_leaderboard_excludes_incomplete_runs_from_solve_rate_and_matches_web() -> None:
    def mk(
        agent: str,
        task: str,
        solved: bool,
        attempts_used: int,
        wall: float,
        run_id: str,
        stopped_reason: str | None = None,
    ) -> RunResult:
        attempts = [
            AttemptRecord(i + 1, solved and i + 1 == attempts_used, [], 1.0, 1.0)
            for i in range(attempts_used)
        ]
        return RunResult(
            agent=agent,
            model="default",
            task=task,
            solved=solved,
            attempts_used=attempts_used,
            attempts=attempts,
            total_wall_seconds=wall,
            started_at="2026-01-01T00:00:00+00:00",
            harness_version="0.1.0",
            git_commit=None,
            run_id=run_id,
            stopped_reason=stopped_reason,
        )

    runs = [
        mk("agent_a", "cartpole_balance", True, 1, 10.0, "a1"),
        mk("agent_a", "arm_reach", False, 0, 2.0, "a2", stopped_reason="agent_limit"),
        mk("agent_b", "arm_reach", False, 0, 3.0, "b1", stopped_reason="agent_error"),
        mk("agent_c", "arm_reach", False, 0, 1.0, "c1", stopped_reason="agent_limit"),
        mk("agent_c", "arm_reach", False, 2, 12.0, "c2"),
    ]

    overall, matrix = tables(runs)
    by_agent = {row[0]: row for row in overall[1]}
    assert _core(by_agent["agent_a"])[:3] == ["agent_a", "1 / 1", "100%"]
    assert by_agent["agent_a"][6] == "10s"
    assert _core(by_agent["agent_b"])[:3] == ["agent_b", "0 / 0", "-"]
    assert by_agent["agent_b"][6] == "-"
    assert _core(by_agent["agent_c"])[:3] == ["agent_c", "0 / 1", "0%"]
    assert [row[0] for row in overall[1]] == ["agent_a", "agent_c", "agent_b"]

    matrix_by_agent = {row[0]: row for row in matrix[1]}
    arm_idx = matrix[0].index("arm_reach")
    assert matrix_by_agent["agent_a"][arm_idx] == "⚠ incomplete: usage limit"
    assert matrix_by_agent["agent_b"][arm_idx] == "⚠ incomplete: agent crash"
    assert matrix_by_agent["agent_c"][arm_idx] == "✗ 2 att"

    driver = r"""
const fs = require("fs");
const appSrc = fs.readFileSync(process.argv[1], "utf8");
const runs = JSON.parse(fs.readFileSync(0, "utf8"));
global.location = { search: "", href: "http://localhost/web/", origin: "http://localhost", hash: "" };
const mkEl = (tag) => {
  const node = {
    tag, attrs: {}, children: [],
    setAttribute(k, v) { this.attrs[k] = v; },
    append(...kids) { this.children.push(...kids); },
    text() { return this.children.map((c) => typeof c === "string" ? c : c.text()).join(""); },
  };
  return node;
};
global.document = { getElementById: () => mkEl("div"), createElement: mkEl };
global.addEventListener = () => {};
const cut = appSrc.indexOf("function diffView(");
const fn = new Function("runs", appSrc.slice(0, cut) + "\nreturn leaderboard(runs);");
const tabs = fn(runs).filter((n) => n.tag === "table");
const t1 = tabs.find((n) => n.attrs.id === "leaderboard"), t2 = tabs.find((n) => n.attrs.id === "matrix");
const extractRows = (tbl) => tbl.children[1].children.map((tr) => tr.children.map((td) => td.text()));
process.stdout.write(JSON.stringify({ overall: extractRows(t1), matrix: extractRows(t2) }));
"""
    proc = subprocess.run(
        ["node", "-e", driver, str(Path(__file__).resolve().parents[1] / "web" / "app.js")],
        input=json.dumps([asdict(r) for r in runs]),
        capture_output=True,
        text=True,
        check=True,
    )
    web = json.loads(proc.stdout)
    assert overall[1] == web["overall"]
    assert matrix[1] == web["matrix"]


def test_from_json_backward_compatible_with_existing_results() -> None:
    results_dir = Path(__file__).resolve().parents[1] / "results" / "archive" / "public-dev-2026-12-13"
    files = [p for p in sorted(results_dir.glob("*.json")) if p.name not in ("index.json", "gate.json")]
    assert files
    for path in files:
        run = RunResult.from_json(path.read_text(encoding="utf-8"))
        assert run.agent_errors == []
        assert run.stopped_reason is None
