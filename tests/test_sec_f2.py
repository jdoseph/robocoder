from robocoder.agents.http_llm import HttpLlmAgent


def test_boundary_secret_prefix_not_logged(tmp_path):
    secret = "sk-CANARY1234567890"
    body = ("A" * 990 + secret).encode()
    res = HttpLlmAgent("anthropic", "m", secret, transport=lambda *a: (500, body)).write_controller(tmp_path, "p")
    assert "sk-CANARY1" not in res.log_path.read_text()
    reply = ("B" * 1990 + secret)
    import json
    tr = lambda *a: (200, json.dumps({"content": [{"type": "text", "text": reply}]}).encode())
    res = HttpLlmAgent("anthropic", "m", secret, transport=tr).write_controller(tmp_path, "p")
    assert "sk-CANARY1" not in res.log_path.read_text()
