import json
import pytest
from robocoder.agents.http_llm import HttpLlmAgent
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import RunResult

OK = "```python\ndef control(obs,t):\n return [0.0]\n```"


@pytest.mark.parametrize("k", ["custom\\secret-12345", '"', "custom\"quote-12345"])
def test_saved_json_redacts_escaped_and_parses(tmp_path, k):
    tr = lambda *a: (200, json.dumps({"model": f"m-{k}", "content": [{"type": "text", "text": OK}]}).encode())
    solve(get_task("cartpole_balance"), HttpLlmAgent("anthropic", "m", k, transport=tr), 1, tmp_path / "o", tmp_path / "r", render=False)
    [j] = list((tmp_path / "r").glob("*.json"))
    run = RunResult.from_json(j.read_text())  # must parse
    assert k not in (run.reported_model or "")
