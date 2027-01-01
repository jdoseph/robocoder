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


def test_cancel_during_heldout_still_scrubs_secrets(tmp_path: Path, monkeypatch) -> None:
    """agy review: breaking out on cancel skipped scrub_tree over the held-out report dir."""
    import threading
    from robocoder import heldout as ho
    from robocoder.agents.base import AgentCallResult
    from robocoder.loop import solve
    canary = "sk-ant-api03-CANARYCANARYCANARY0123456789abcdef"
    monkeypatch.setenv(ho.REPORTS_ENV_VAR, str(tmp_path / "hr"))
    ev = threading.Event()

    class Agent:
        name, model, jail = "x", "m", "none"
        secrets = (canary,)

        def write_controller(self, workdir: Path, prompt: str):
            from tests.fake_llm import REF
            (workdir / "controller.py").write_text(REF)
            log = workdir / "agent.log"
            log.write_text("ok")
            return AgentCallResult(True, 0.0, log)

    orig = ho.heldout_report

    def spy(*a, **k):
        rep = orig(*a, **k)
        out = k.get("out_dir")
        (Path(out) / "leak.txt").write_text(f"trace {canary}")  # a secret that reached the held-out dir
        ev.set()  # the cancel lands during the held-out stage
        return rep

    monkeypatch.setattr(ho, "heldout_report", spy)
    res = solve(TASKS["cartpole_balance"], Agent(), 2, tmp_path / "w", results_dir=tmp_path / "res", render=False, cancel=ev)
    assert res.stopped_reason == "cancelled"
    leaks = [p for p in (tmp_path / "hr").rglob("*") if p.is_file() and canary.encode() in p.read_bytes()]
    assert leaks == []


def test_evaluate_cancel_after_passing_seed_does_not_mark_report_passed(tmp_path: Path, monkeypatch) -> None:
    """Cancelling between seeds after seed 0 passes must not produce report.passed=True or score=1.0."""
    import robocoder.episode as ep

    task = TASKS["cartpole_balance"]
    cancelled = False
    orig = ep._run_seed

    def flip_after_first(*a, **k):
        nonlocal cancelled
        res = orig(*a, **k)
        cancelled = True
        return res

    monkeypatch.setattr(ep, "_run_seed", flip_after_first)
    rep = evaluate(task, task.reference_path, [0, 1, 2], tmp_path / "eval", render=False, estop=lambda: cancelled)
    assert len(rep.seeds) == 1 and rep.seeds[0].passed
    assert rep.passed is False
    assert rep.score != 1.0
