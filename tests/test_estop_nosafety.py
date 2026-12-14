"""estop must stop an episode in a task WITHOUT safety.toml (it used to be honoured only by tasks with an envelope)."""
from __future__ import annotations

from pathlib import Path

from robocoder.episode import evaluate, run_episode
from robocoder.tasks import TASKS

CTRL = "def control(obs, t):\n    return [0.0]\n"


def test_estop_stops_cartpole_midway(tmp_path: Path) -> None:
    task = TASKS["cartpole_balance"]
    c = tmp_path / "controller.py"
    c.write_text(CTRL)
    calls = {"n": 0}

    def estop() -> bool:
        calls["n"] += 1
        return calls["n"] > 5

    r = run_episode(task, c, 0, False, tmp_path / "o", estop=estop)
    assert not r.passed and r.failure_reason == "cancelled"
    assert r.steps <= 6


def test_no_estop_unchanged(tmp_path: Path) -> None:
    task = TASKS["cartpole_balance"]
    c = tmp_path / "controller.py"
    c.write_text(CTRL)
    r = run_episode(task, c, 0, False, tmp_path / "o")
    assert r.failure_reason != "cancelled" and r.steps > 20


def test_evaluate_stops_after_cancel(tmp_path: Path) -> None:
    task = TASKS["cartpole_balance"]
    c = tmp_path / "controller.py"
    c.write_text(CTRL)
    rep = evaluate(task, c, [0, 1, 2], tmp_path / "o", render=False, estop=lambda: True)
    assert len(rep.seeds) == 1 and rep.seeds[0].failure_reason == "cancelled"


def test_heldout_eval_honours_estop(tmp_path: Path) -> None:
    from robocoder.heldout import evaluate_heldout_scored
    task = TASKS["cartpole_balance"]
    c = tmp_path / "controller.py"
    c.write_text(CTRL)
    ev = evaluate_heldout_scored(task, c, salt="x", estop=lambda: True)
    assert ev.total == 1 and ev.report.seeds[0].failure_reason == "cancelled"


def test_solve_cancel_during_heldout_discards_attempt(tmp_path: Path) -> None:
    """cancel flips only once the visible eval is done: the held-out stage must not run to completion."""
    import threading
    from robocoder.loop import solve
    from robocoder.agents.scripted import ScriptedAgent
    ev = threading.Event()
    task = TASKS["cartpole_balance"]
    res = solve(task, ScriptedAgent(), 2, tmp_path / "w", render=False, cancel=ev,
                on_event=lambda e: ev.set() if e["type"] == "agent_done" else None)
    assert res.stopped_reason == "cancelled" and res.attempts_used == 0
