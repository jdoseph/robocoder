import threading
from robocoder.agents import ScriptedAgent
from robocoder.loop import solve
from robocoder.tasks import get_task


def test_cancel_after_eval_honoured(tmp_path):
    cancel, events = threading.Event(), []

    def on_ev(e):
        events.append(e["type"])
        if e["type"] == "eval_done":
            cancel.set()
    run = solve(get_task("cartpole_balance"), ScriptedAgent(), 1, tmp_path / "o", tmp_path / "r",
                render=False, on_event=on_ev, cancel=cancel)
    assert run.stopped_reason == "cancelled" and "cancelled" in events
