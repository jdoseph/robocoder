from __future__ import annotations

import json
from pathlib import Path

from robocoder.leaderboard import render_markdown, tables
from robocoder.types import AgentErrorRecord, AttemptRecord, RunResult
from tests.test_t7_mean_trials import _run_web_leaderboard

HEADER_TAIL = ["tokens", "cost", "cost / solve", "tokens / solve", "held-out pass rate", "partial credit", "leak flags"]


def _att(i=1, passed=False, ti=None, to=None, c=None) -> AttemptRecord:
    return AttemptRecord(
        attempt=i, passed=passed, failure_reasons=[] if passed else ["x"], agent_seconds=1.0, eval_seconds=1.0,
        input_tokens=ti, output_tokens=to, cost_usd=c,
    )


def _run(agent, rid, solved, attempts, errors=(), stopped=None, task="t") -> RunResult:
    return RunResult(
        agent=agent, model="default", task=task, solved=solved, attempts_used=len(attempts), attempts=list(attempts),
        total_wall_seconds=5.0, started_at="2026-01-01T00:00:00+00:00", harness_version="0.1.0", git_commit=None,
        run_id=rid, heldout_passed=None, heldout_pass_rate=None, agent_errors=list(errors), stopped_reason=stopped,
    )


def _cells(runs, agent="a"):
    overall, _ = tables(runs)
    row = next(r for r in overall[1] if r[0] == agent)
    return row[9], row[10]


def test_header_has_cost_per_solve_columns_after_cost() -> None:
    overall, _ = tables([_run("a", "r", True, [_att(passed=True, c=1.0)])])
    assert overall[0][7:] == HEADER_TAIL
    assert "cost / solve" in render_markdown(overall, ([], []))


def test_all_known_spend_includes_failed_incomplete_and_agent_errors() -> None:
    runs = [
        _run("a", "r1", True, [_att(passed=True, ti=100, to=50, c=0.10)], [AgentErrorRecord(1, "agent_error", "m", 1.0, 10, 5, 0.05)]),
        _run("a", "r2", False, [_att(ti=200, to=100, c=0.20)]),
        _run("a", "r3", False, [_att(ti=50, c=0.15)], stopped="agent_limit"),
    ]
    assert _cells(runs) == ("$0.50", "515")


def test_two_solves_divide_spend() -> None:
    runs = [_run("a", "r1", True, [_att(passed=True, ti=300, c=1.0)]), _run("a", "r2", True, [_att(passed=True, ti=100, c=0.5)])]
    assert _cells(runs) == ("$0.75", "200")


def test_one_record_without_cost_is_unknown_not_partial_total() -> None:
    runs = [_run("a", "r1", True, [_att(passed=True, ti=1, to=1, c=0.2)]), _run("a", "r2", False, [_att(ti=1, to=1)])]
    assert _cells(runs) == ("unknown", "4")


def test_agent_error_without_cost_makes_cost_unknown() -> None:
    runs = [_run("a", "r1", True, [_att(passed=True, ti=1, c=0.2)], [AgentErrorRecord(1, "agent_error", "m", 1.0)])]
    assert _cells(runs) == ("unknown", "unknown")


def test_tokens_only_and_no_usage() -> None:
    assert _cells([_run("a", "r", True, [_att(passed=True, ti=1000, to=234)])]) == ("unknown", "1,234")
    assert _cells([_run("a", "r", True, [_att(passed=True)])]) == ("unknown", "unknown")


def test_no_records_is_unknown() -> None:
    assert _cells([_run("a", "r", True, [])]) == ("unknown", "unknown")


def test_nonfinite_cost_is_unknown() -> None:
    assert _cells([_run("a", "r", True, [_att(passed=True, c=float("nan"))])])[0] == "unknown"


def test_zero_solves_is_no_solves_when_known_else_unknown() -> None:
    assert _cells([_run("a", "r", False, [_att(ti=40, to=2, c=0.3)])]) == ("no solves", "no solves")
    assert _cells([_run("a", "r", False, [_att()])]) == ("unknown", "unknown")


def test_incomplete_only_agent_has_no_solves_but_spend() -> None:
    assert _cells([_run("a", "r", False, [_att(ti=1, c=0.1)], stopped="agent_limit")]) == ("no solves", "no solves")


def test_half_up_ties() -> None:
    # 0.125 is an exact binary tie; 1.01 / 2 = 0.505 is a float-noise tie; 3 tokens / 2 = 1.5.
    exact = [_run("a", "r1", True, [_att(passed=True, ti=1, c=0.125)]), _run("a", "r2", True, [_att(passed=True, to=2, c=0.125)])]
    assert _cells(exact) == ("$0.13", "2")
    noisy = [_run("a", "r1", True, [_att(passed=True, c=0.50)]), _run("a", "r2", True, [_att(passed=True, c=0.51)])]
    assert _cells(noisy)[0] == "$0.51"
    assert _cells([_run("a", "r", True, [_att(passed=True, ti=5, c=1.005)])])[0] == "$1.01"
    assert _cells([_run("a", "r1", True, [_att(passed=True, ti=1)]), _run("a", "r2", True, [_att(passed=True, ti=4)])])[1] == "3"


def test_markdown_and_web_agree_on_fixture() -> None:
    fixture = Path(__file__).resolve().parents[1] / "web" / "fixtures" / "cost-per-success.json"
    raw = json.loads(fixture.read_text())
    for d in raw:
        d.pop("fixture", None)
    runs = [
        RunResult(**{**d, "attempts": [AttemptRecord(**a) for a in d["attempts"]],
                     "agent_errors": [AgentErrorRecord(**e) for e in d["agent_errors"]], "regrades": []})
        for d in raw
    ]
    overall, _ = tables(runs)
    web = _run_web_leaderboard(runs)
    assert overall[1] == web["overall"]
    assert {r[0]: r[9:11] for r in overall[1]}["tie"] == ["$0.51", "2"]


# ---- review fixes: invalid values, summation order, overflow, int formatting ----

import math

import pytest


def _both(runs, agent="a"):
    py = _cells(runs, agent)
    web = _run_web_leaderboard(runs)["overall"]
    w = next(r for r in web if r[0] == agent)
    return py, (w[9], w[10])


@pytest.mark.parametrize("c", [-0.05, -0.5, -0.005, -0.004, -1.235])
def test_negative_cost_is_unknown_in_both(c) -> None:
    py, web = _both([_run("a", "r1", True, [_att(passed=True, ti=10, c=c)])])
    assert py[0] == web[0] == "unknown"
    assert py[1] == web[1] == "10"


def test_negative_cost_on_one_record_makes_unknown() -> None:
    runs = [_run("a", "r1", True, [_att(passed=True, ti=1, c=0.5), _att(2, ti=1, c=-0.1)])]
    py, web = _both(runs)
    assert py[0] == web[0] == "unknown"


def test_negative_tokens_unknown_in_both() -> None:
    py, web = _both([_run("a", "r1", True, [_att(passed=True, ti=-5, to=10, c=1.0)])])
    assert py[1] == web[1] == "unknown"
    assert py[0] == web[0] == "$1.00"


def test_negative_zero_never_printed() -> None:
    py, _ = _both([_run("a", "r1", True, [_att(passed=True, ti=1, c=-0.0)])])
    assert "-" not in py[0]


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_nonfinite_tokens_unknown_python(bad) -> None:
    for kw in ({"ti": bad}, {"ti": 100, "to": bad}):
        assert _cells([_run("a", "r1", True, [_att(passed=True, c=0.1, **kw)])])[1] == "unknown"


def test_summation_order_matches_input_order() -> None:
    runs = [
        _run("a", "r1", True, [_att(passed=True, ti=1, c=0.0013)], task="t1"),
        _run("a", "r2", False, [_att(ti=1, c=0.00013)], task="t2"),
        _run("a", "r3", False, [_att(ti=1, c=0.0135695)], task="t1"),
    ]
    py, web = _both(runs)
    assert py == web
    overall, _ = tables(runs)
    w = next(r for r in _run_web_leaderboard(runs)["overall"] if r[0] == "a")
    assert overall[1][0][8] == w[8]


@pytest.mark.parametrize("vals", [[1e21], [1e26], [1e308, 1e308], [1e15], [1e14]])
def test_huge_costs_never_raise(vals) -> None:
    runs = [_run("a", f"r{i}", i == 0, [_att(passed=i == 0, ti=1, c=v)]) for i, v in enumerate(vals)]
    py, web = _both(runs)
    assert py[0] == web[0]
    if max(vals) >= 1e15 or math.isinf(sum(vals)):
        assert py[0] == "unknown"


def test_float_token_counts_print_int() -> None:
    r = RunResult.from_json(json.dumps({
        "agent": "a", "model": "default", "task": "t", "solved": True, "attempts_used": 1,
        "attempts": [{"attempt": 1, "passed": True, "failure_reasons": [], "agent_seconds": 1, "eval_seconds": 1,
                      "input_tokens": 100.0, "output_tokens": 0, "cost_usd": 0.1}],
        "total_wall_seconds": 5, "started_at": "2026-01-01T00:00:00+00:00", "harness_version": "0.1.0",
        "git_commit": None, "run_id": "r1"}))
    py, web = _both([r])
    assert py[1] == web[1] == "100"


def test_large_safe_integer_tokens_exact() -> None:
    runs = [_run("a", "r0", True, [_att(passed=True, ti=2**52 + 1, c=0.0)])] + [
        _run("a", f"r{i}", True, [_att(passed=True, ti=0, c=0.0)]) for i in range(1, 5)
    ]
    py, web = _both(runs)
    assert py[1] == web[1] == "900,719,925,474,099"
