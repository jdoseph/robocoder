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
