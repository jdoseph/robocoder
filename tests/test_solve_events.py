import threading
from pathlib import Path

from robocoder.agents import ScriptedAgent
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import RunResult

TASK = "cartpole_balance"


def test_event_order(tmp_path: Path) -> None:
    events: list[dict] = []
    run = solve(get_task(TASK), ScriptedAgent(), 2, tmp_path / "r", render=False, on_event=events.append)
    kinds = [e["type"] for e in events]
    assert kinds == ["run_started", "attempt_started", "agent_done", "eval_done", "attempt_finished",
                     "attempt_started", "agent_done", "eval_done", "attempt_finished", "run_finished"]
    ev = next(e for e in events if e["type"] == "eval_done")
    assert ev["attempt"] == 1 and len(ev["seeds"]) == 3 and {"seed", "passed", "score", "message"} <= set(ev["seeds"][0])
    fin = events[-1]
    assert fin["run_id"] == run.run_id and fin["solved"] is False and fin["stopped_reason"] is None


def test_cancel_before_start_and_mid_run(tmp_path: Path) -> None:
    cancel = threading.Event()
    events: list[dict] = []

    def on_event(e: dict) -> None:
        events.append(e)
        if e["type"] == "attempt_finished":
            cancel.set()

    results = tmp_path / "res"
    run = solve(get_task(TASK), ScriptedAgent(), 5, tmp_path / "r", results, render=False, on_event=on_event, cancel=cancel)
    assert run.stopped_reason == "cancelled" and run.attempts_used == 1 and not run.solved
    kinds = [e["type"] for e in events]
    assert kinds[-2:] == ["cancelled", "run_finished"] and kinds.count("attempt_started") == 1
    [saved] = results.glob("*.json")
    assert RunResult.from_json(saved.read_text()).stopped_reason == "cancelled"

    pre = threading.Event()
    pre.set()
    run2 = solve(get_task(TASK), ScriptedAgent(), 3, tmp_path / "r2", render=False, cancel=pre.is_set)
    assert run2.stopped_reason == "cancelled" and run2.attempts_used == 0


def test_cancel_after_agent_call_discards_attempt(tmp_path: Path) -> None:
    cancel = threading.Event()

    def on_event(e: dict) -> None:
        if e["type"] == "agent_done":
            cancel.set()

    run = solve(get_task(TASK), ScriptedAgent(), 3, tmp_path / "r", render=False, on_event=on_event, cancel=cancel)
    assert run.stopped_reason == "cancelled" and run.attempts_used == 0


def test_callback_exception_isolated(tmp_path: Path) -> None:
    calls = []

    def bad(e: dict) -> None:
        calls.append(e["type"])
        raise RuntimeError("boom")

    run = solve(get_task(TASK), ScriptedAgent(), 2, tmp_path / "r", render=False, on_event=bad)
    assert run.attempts_used == 2 and run.stopped_reason is None
    assert calls[-1] == "run_finished"


def test_cancel_is_threaded_into_episodes_as_estop(tmp_path: Path, monkeypatch) -> None:
    import robocoder.loop as loop

    cancel = threading.Event()
    seen: list = []
    real = loop.evaluate

    def spy(*a, **kw):
        seen.append(kw.get("estop"))
        return real(*a, **kw)

    monkeypatch.setattr(loop, "evaluate", spy)
    solve(get_task(TASK), ScriptedAgent(), 1, tmp_path / "r", render=False, cancel=cancel)
    estop = seen[0]
    assert callable(estop) and estop() is False
    cancel.set()
    assert estop() is True
    seen.clear()
    solve(get_task(TASK), ScriptedAgent(), 1, tmp_path / "r2", render=False)
    assert seen[0] is None


def test_cancel_before_eval_done_and_remaining_seeds_skipped(tmp_path: Path, monkeypatch) -> None:
    import robocoder.episode as episode
    import robocoder.loop as loop

    cancel = threading.Event()
    ran: list = []
    real = episode.run_episode

    def spy(task, path, seed, *a, **kw):
        ran.append(seed)
        cancel.set()  # cancel arrives during the first seed
        return real(task, path, seed, *a, **kw)

    monkeypatch.setattr(episode, "run_episode", spy)
    events: list = []
    run = solve(get_task(TASK), ScriptedAgent(), 1, tmp_path / "r", render=False, cancel=cancel, on_event=lambda e: events.append(e["type"]))
    assert run.stopped_reason == "cancelled"
    assert len(ran) == 1, ran  # seeds after the cancel are not started
    assert "eval_done" not in events  # no spurious failed eval_done right before cancelled
