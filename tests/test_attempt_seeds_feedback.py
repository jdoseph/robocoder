"""Workbench slice: each saved attempt keeps per-seed pass/fail (additive) and the path of its FEEDBACK text."""
from __future__ import annotations

import json
from pathlib import Path

from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import RunResult
from tests.test_loop import FakeAgent


def test_attempt_records_seeds_and_feedback(tmp_path: Path) -> None:
    results = tmp_path / "results"
    run = solve(get_task("cartpole_balance"), FakeAgent("cartpole_balance", solve_on=2), 3, tmp_path / "runs", results, render=False)
    first, second = run.attempts
    assert first.seeds and all(set(s) == {"seed", "passed", "failure_reason", "sim_time"} for s in first.seeds)
    assert any(not s["passed"] for s in first.seeds) and all(s["passed"] for s in second.seeds)
    assert isinstance(first.seeds[0]["seed"], int) and isinstance(first.seeds[0]["sim_time"], float)
    # feedback: relative path under results/, the text a following attempt would read
    assert first.feedback == f"feedback/{run.run_id}_a1.md"
    text = (results / first.feedback).read_text()
    assert "FAILED" in text
    [saved] = results.glob("*.json")
    assert RunResult.from_json(saved.read_text()) == run  # round trip keeps the new fields
    assert json.loads(saved.read_text())["attempts"][0]["seeds"] == first.seeds


def test_old_results_without_new_fields_still_load(tmp_path: Path) -> None:
    run = solve(get_task("cartpole_balance"), FakeAgent("cartpole_balance", solve_on=1), 1, tmp_path / "runs", None, render=False)
    d = json.loads(run.to_json())
    for a in d["attempts"]:
        a.pop("seeds"); a.pop("feedback")
    old = RunResult.from_json(json.dumps(d))
    assert old.attempts[0].seeds is None and old.attempts[0].feedback is None
