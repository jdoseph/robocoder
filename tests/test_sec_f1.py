import json
from pathlib import Path
from robocoder.agents.http_llm import HttpLlmAgent
from robocoder.loop import solve
from robocoder.tasks import get_task

CANARY = "sk-test-CANARY-0000"


def test_runtime_secret_not_in_result_event_or_feedback(tmp_path):
    code = 'def control(obs, t):\n    raise RuntimeError("sk-" + "test-CANARY-0000")\n'
    bodies, events = [], []

    def tr(u, h, b, t):
        bodies.append(b.decode())
        return 200, json.dumps({"model": f"m-{CANARY}", "content": [{"type": "text", "text": f"```python\n{code}```"}]}).encode()

    run = solve(get_task("cartpole_balance"), HttpLlmAgent("anthropic", "m", CANARY, transport=tr),
                2, tmp_path / "out", tmp_path / "res", render=False, on_event=events.append)
    assert CANARY not in run.to_json()
    assert CANARY not in json.dumps([e for e in events if e["type"] == "attempt_finished"])
    assert CANARY not in bodies[1]
    for p in (tmp_path).rglob("*"):
        if p.is_file() and p.suffix in (".json", ".md", ".log", ".py"):
            assert CANARY not in p.read_text(errors="replace"), p


def test_heldout_report_dir_is_scrubbed(tmp_path, monkeypatch):
    """Reaches the held-out scrub: a passing controller triggers the held-out eval; its persisted report/files get the secret
    injected (as a controller error message would) and must come out clean (JSON still valid, value redacted)."""
    import shutil
    import robocoder.loop as loop
    from robocoder.agents.base import AgentCallResult
    from robocoder.heldout import heldout_reports_dir

    real = loop.evaluate_heldout_scored
    seen = []

    def spy(task, controller, *, config=None, out_dir=None, **kw):
        res = real(task, controller, config=config, out_dir=out_dir, **kw)
        assert out_dir is not None and (out_dir / "report.json").is_file()
        d = json.loads((out_dir / "report.json").read_text())
        d["seeds"][0]["message"] = f"boom {CANARY}"
        (out_dir / "report.json").write_text(json.dumps(d))
        (out_dir / "notes.txt").write_text(f"trace {CANARY}\n")
        seen.append(out_dir)
        return res

    monkeypatch.setattr(loop, "evaluate_heldout_scored", spy)
    task = get_task("cartpole_balance")

    class A:
        name, model, secrets = "a", "m", (CANARY,)

        def write_controller(self, wd, p):
            shutil.copy(task.reference_path, wd / "controller.py")
            (wd / "agent.log").write_text("ok")
            return AgentCallResult(True, 0.0, wd / "agent.log")

    solve(task, A(), 1, tmp_path / "out", tmp_path / "res", render=False)
    assert seen, "held-out evaluation never ran"
    files = [p for p in seen[0].rglob("*") if p.is_file()]
    assert files
    for p in files:
        assert CANARY not in p.read_text(errors="replace"), p
    assert "message" in json.loads((seen[0] / "report.json").read_text())["seeds"][0]
