from __future__ import annotations

import json
import subprocess
from dataclasses import asdict
from pathlib import Path

from robocoder.leaderboard import tables
from robocoder.types import AttemptRecord, RunResult



def _core(row):
    """Overall row without the incomplete / agent errors columns."""
    return row[:2] + row[4:]


def _mk_run(
    agent: str,
    task: str,
    solved: bool,
    attempts_used: int,
    wall: float,
    run_id: str,
    *,
    model: str = "default",
    stopped_reason: str | None = None,
    heldout_pass_rate: float | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    cost_usd: float | None = None,
) -> RunResult:
    attempts = [
        AttemptRecord(
            attempt=i + 1,
            passed=solved and i + 1 == attempts_used,
            failure_reasons=[] if (solved and i + 1 == attempts_used) else ["timeout"],
            agent_seconds=1.0,
            eval_seconds=1.0,
            input_tokens=input_tokens if i == 0 else None,
            output_tokens=output_tokens if i == 0 else None,
            cost_usd=cost_usd if i == 0 else None,
        )
        for i in range(attempts_used)
    ]
    return RunResult(
        agent=agent,
        model=model,
        task=task,
        solved=solved,
        attempts_used=attempts_used,
        attempts=attempts,
        total_wall_seconds=wall,
        started_at="2026-01-01T00:00:00+00:00",
        harness_version="0.1.0",
        git_commit=None,
        run_id=run_id,
        heldout_passed=None if heldout_pass_rate is None else heldout_pass_rate == 1.0,
        heldout_pass_rate=heldout_pass_rate,
        stopped_reason=stopped_reason,
    )


def _run_web_leaderboard(runs: list[RunResult]) -> dict[str, list[list[str]]]:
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
    app_js = Path(__file__).resolve().parents[1] / "web" / "app.js"
    proc = subprocess.run(
        ["node", "-e", driver, str(app_js)],
        input=json.dumps([asdict(r) for r in runs]),
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def test_lucky_rerun_does_not_turn_failed_task_into_100_percent() -> None:
    runs = [
        _mk_run("lucky", "cartpole_balance", False, 4, 20.0, "l1", heldout_pass_rate=0.0),
        _mk_run("lucky", "cartpole_balance", True, 2, 10.0, "l2", heldout_pass_rate=1.0),
        _mk_run("reliable", "cartpole_balance", True, 2, 12.0, "r1", heldout_pass_rate=1.0),
    ]

    overall, matrix = tables(runs)
    assert [row[0] for row in overall[1]] == ["reliable", "lucky"]

    by_agent = {row[0]: row for row in overall[1]}
    assert _core(by_agent["reliable"])[:3] == ["reliable", "1 / 1", "100%"]
    assert _core(by_agent["lucky"])[:3] == ["lucky", "1 / 2", "50%"]
    assert by_agent["lucky"][6] == "15s"
    assert by_agent["lucky"][11] == "50%"

    matrix_by_agent = {row[0]: row for row in matrix[1]}
    cp_idx = matrix[0].index("cartpole_balance")
    assert matrix_by_agent["reliable"][cp_idx] == "✓ 2 att, 12s"
    assert "1/2" in matrix_by_agent["lucky"][cp_idx]
    assert "50%" in matrix_by_agent["lucky"][cp_idx]
    assert "2 att, 10s" in matrix_by_agent["lucky"][cp_idx]


def test_mean_over_trials_averaged_equally_across_tasks() -> None:
    runs = [
        # mixed: 1/2 on task_a (50%), 1/1 on task_b (100%) -> task mean = 75%
        _mk_run("mixed", "task_a", False, 3, 10.0, "m1", heldout_pass_rate=0.0),
        _mk_run("mixed", "task_a", True, 2, 12.0, "m2", heldout_pass_rate=1.0),
        _mk_run("mixed", "task_b", True, 1, 8.0, "m3", heldout_pass_rate=1.0),
        # spammer: 0/1 on task_a (0%), 5/5 on task_b (100%) -> task mean = 50% (not 5/6 = 83%)
        _mk_run("spammer", "task_a", False, 4, 10.0, "s0", heldout_pass_rate=0.0),
        *[_mk_run("spammer", "task_b", True, 1, 10.0, f"s{i}", heldout_pass_rate=1.0) for i in range(1, 6)],
    ]

    overall, matrix = tables(runs)
    # mixed has the better rate but only 3 of 10 expected trials; the missing ones count as not solved in the order
    assert [row[0] for row in overall[1]] == ["spammer", "mixed"]

    by_agent = {row[0]: row for row in overall[1]}
    assert _core(by_agent["mixed"])[:3] == ["mixed", "2 / 3", "75%"]
    assert by_agent["mixed"][11] == "75%"
    assert _core(by_agent["spammer"])[:3] == ["spammer", "5 / 6", "50%"]
    assert by_agent["spammer"][11] == "50%"

    matrix_by_agent = {row[0]: row for row in matrix[1]}
    a_idx = matrix[0].index("task_a")
    b_idx = matrix[0].index("task_b")
    assert matrix_by_agent["mixed"][a_idx] == "1/2 (50%, best 2 att, 12s)"
    assert matrix_by_agent["mixed"][b_idx] == "✓ 1 att, 8s"
    assert matrix_by_agent["spammer"][a_idx] == "✗ 4 att"
    assert matrix_by_agent["spammer"][b_idx] == "✓ 5/5 (1 att, 10s)"


def test_incomplete_runs_excluded_from_trial_mean_and_count() -> None:
    runs = [
        _mk_run("agent_x", "task_a", False, 2, 10.0, "x1"),
        _mk_run("agent_x", "task_a", True, 1, 20.0, "x2"),
        _mk_run("agent_x", "task_a", False, 0, 1.0, "x3", stopped_reason="agent_limit"),
        _mk_run("agent_x", "task_a", False, 0, 1.0, "x4", stopped_reason="agent_error"),
        _mk_run("agent_x", "task_b", False, 0, 2.0, "x5", stopped_reason="agent_limit"),
    ]

    overall, matrix = tables(runs)
    by_agent = {row[0]: row for row in overall[1]}
    assert _core(by_agent["agent_x"])[:5] == ["agent_x", "1 / 2", "50%", "1.0", "15s"]

    matrix_by_agent = {row[0]: row for row in matrix[1]}
    assert matrix_by_agent["agent_x"][matrix[0].index("task_a")] == "1/2 (50%, best 1 att, 20s)"
    assert matrix_by_agent["agent_x"][matrix[0].index("task_b")] == "⚠ incomplete: usage limit"


def test_multi_trial_all_solved_and_all_failed_stats() -> None:
    runs = [
        _mk_run("always_ok", "t1", True, 1, 10.0, "ok1"),
        _mk_run("always_ok", "t1", True, 3, 20.0, "ok2"),
        _mk_run("always_fail", "t1", False, 2, 15.0, "f1"),
        _mk_run("always_fail", "t1", False, 4, 25.0, "f2"),
    ]

    overall, matrix = tables(runs)
    by_agent = {row[0]: row for row in overall[1]}
    assert _core(by_agent["always_ok"])[:5] == ["always_ok", "2 / 2", "100%", "2.0", "15s"]
    assert _core(by_agent["always_fail"])[:5] == ["always_fail", "0 / 2", "0%", "-", "20s"]

    matrix_by_agent = {row[0]: row for row in matrix[1]}
    assert matrix_by_agent["always_ok"][1] == "✓ 2/2 (1 att, 10s)"
    assert matrix_by_agent["always_fail"][1] == "✗ 0/2 (2 att)"


def test_t7_python_and_web_app_js_parity() -> None:
    runs = [
        # lucky: 1/2 on t1 (plus 1 incomplete), 0/2 on t2
        _mk_run("lucky", "t1", False, 3, 18.0, "l1", heldout_pass_rate=0.0, input_tokens=50, cost_usd=0.025),
        _mk_run("lucky", "t1", True, 1, 6.0, "l2", heldout_pass_rate=1.0, output_tokens=70, cost_usd=0.10),
        _mk_run("lucky", "t1", False, 0, 1.0, "l3", stopped_reason="agent_limit"),
        _mk_run("lucky", "t2", False, 2, 10.0, "l4", heldout_pass_rate=0.25),
        _mk_run("lucky", "t2", False, 4, 14.0, "l5", heldout_pass_rate=0.0),
        # steady: 2/2 on t1, 1/1 on t2
        _mk_run("steady", "t1", True, 1, 10.5, "s1", model="v2", heldout_pass_rate=1.0),
        _mk_run("steady", "t1", True, 2, 19.5, "s2", model="v2", heldout_pass_rate=0.5),
        _mk_run("steady", "t2", True, 3, 60.5, "s3", model="v2", heldout_pass_rate=1.0),
        # broken: incomplete only
        _mk_run("broken", "t1", False, 0, 2.0, "b1", stopped_reason="agent_error"),
    ]

    overall, matrix = tables(runs)
    web = _run_web_leaderboard(runs)
    assert overall[1] == web["overall"]
    assert matrix[1] == web["matrix"]
