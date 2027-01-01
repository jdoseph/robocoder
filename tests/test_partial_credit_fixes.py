from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from robocoder.cli import main as cli_main
from robocoder.loop import save_result
from robocoder.tasks import get_task
from robocoder.types import RunResult
from tests.test_t3_regrade import _make_run


def test_runresult_has_single_score_field() -> None:
    import inspect, re
    import robocoder.types as t

    body = inspect.getsource(t.RunResult).split("def to_json")[0]
    assert len(re.findall(r"^    score:", body, re.M)) == 1
    assert [f.name for f in dataclasses.fields(RunResult)].count("score") == 1


@pytest.mark.parametrize("bad", [5, -3, 1e400, -0.1])
def test_from_json_rejects_out_of_range_score(bad: float) -> None:
    d = json.loads(_make_run().to_json())
    d["score"] = bad
    with pytest.raises(ValueError):
        RunResult.from_json(json.dumps(d))
    d["score"] = 0.5
    d["attempts"][0]["score"] = bad
    with pytest.raises(ValueError):
        RunResult.from_json(json.dumps(d))
    d["attempts"][0]["score"] = 1.0
    assert RunResult.from_json(json.dumps(d)).score == 0.5


def test_regrade_keeps_run_and_last_attempt_score_consistent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    task = get_task("cartpole_balance")
    code = task.reference_path.read_text()
    run = _make_run(task="cartpole_balance", solved=True, controller_code=code, run_id="sc000001", task_version=1, task_hash_val="0" * 64)
    p = save_result(run, code, tmp_path / "results")
    assert cli_main(["regrade"]) == 0
    new = RunResult.from_json(p.read_text())
    assert new.score is not None
    assert new.attempts[-1].score == new.score


def test_anti_cheat_failed_controller_gets_zero_score(tmp_path: Path) -> None:
    """A controller that passes physics but triggers anti-cheat must receive score 0.0, not 0.99."""
    from robocoder.episode import evaluate

    task = get_task("cartpole_balance")
    ref = task.reference_path.read_text()
    cheat = "import time\ndef control(obs, t):\n    time.perf_counter()\n" + "\n".join(ref.splitlines()[1:]) + "\n"
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(cheat)
    report = evaluate(task, ctrl, [0], tmp_path / "eval", render=False)
    assert not report.passed
    assert report.seeds[0].failure_reason == "anti_cheat"
    assert report.seeds[0].score == 0.0
    assert report.score == 0.0


def test_cancelled_episode_gets_zero_score(tmp_path: Path) -> None:
    """A cancelled episode on a task without a safety envelope must receive score 0.0."""
    from robocoder.episode import run_episode

    task = get_task("cartpole_balance")
    calls = 0

    def estop() -> bool:
        nonlocal calls
        calls += 1
        return calls >= 25

    res = run_episode(task, task.reference_path, 0, False, tmp_path / "eval", estop=estop)
    assert not res.passed and res.failure_reason == "cancelled"
    assert res.score == 0.0
