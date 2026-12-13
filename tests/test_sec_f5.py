import json
from robocoder.agents.http_llm import HttpLlmAgent


def test_controller_py_redacted(tmp_path):
    k = "sk-test-CANARY-9999"
    tr = lambda *a: (200, json.dumps({"content": [{"type": "text", "text": f"```python\n# {k}\ndef control(obs,t):\n return [0.0]\n```"}]}).encode())
    HttpLlmAgent("anthropic", "m", k, transport=tr).write_controller(tmp_path, "p")
    assert k not in (tmp_path / "controller.py").read_text()
