import json
import os
from pathlib import Path

import pytest

from robocoder.agents.http_llm import ALLOWED_HOSTS, HttpLlmAgent, check_url, extract_controller

KEY = "sk-test-CANARY-0000"
CODE = "def control(obs, t):\n    return [1.0, 2.0]\n"


def _wd(tmp_path: Path) -> Path:
    (tmp_path / "TASK.md").write_text("TASK TEXT")
    (tmp_path / "FEEDBACK.md").write_text("FEEDBACK TEXT")
    (tmp_path / "controller.py").write_text("PREVIOUS CODE")
    return tmp_path


def test_extract_controller() -> None:
    assert extract_controller(f"hi\n```python\n{CODE}```\nbye") == CODE
    assert extract_controller(f"```\n{CODE}```") == CODE
    assert extract_controller("```python\nx=1\n```\n```python\n" + CODE + "```") == CODE
    assert extract_controller("no fence at all") is None
    assert extract_controller("```python\nunterminated") is None


def test_anthropic_request_and_response(tmp_path: Path) -> None:
    seen = {}

    def transport(url, headers, body, timeout):
        seen.update(url=url, headers=headers, body=json.loads(body))
        return 200, json.dumps({"model": "claude-x", "content": [{"type": "text", "text": f"```python\n{CODE}```"}],
                                "usage": {"input_tokens": 11, "output_tokens": 22}}).encode()

    agent = HttpLlmAgent("anthropic", "claude-test", KEY, transport=transport)
    res = agent.write_controller(_wd(tmp_path), "prompt")
    assert res.ok and (tmp_path / "controller.py").read_text() == CODE
    assert (res.input_tokens, res.output_tokens, res.reported_model) == (11, 22, "claude-x")
    assert seen["url"].startswith("https://api.anthropic.com/") and KEY not in seen["url"]
    assert seen["headers"]["x-api-key"] == KEY
    user = json.dumps(seen["body"])
    assert "TASK TEXT" in user and "FEEDBACK TEXT" in user and "PREVIOUS CODE" in user
    assert KEY not in res.log_path.read_text()


def test_openai_request_and_response(tmp_path: Path) -> None:
    seen = {}

    def transport(url, headers, body, timeout):
        seen.update(url=url, headers=headers)
        return 200, json.dumps({"choices": [{"message": {"content": f"```python\n{CODE}```"}}],
                                "usage": {"prompt_tokens": 3, "completion_tokens": 4}}).encode()

    res = HttpLlmAgent("openai", "gpt-test", KEY, transport=transport).write_controller(_wd(tmp_path), "p")
    assert res.ok and (res.input_tokens, res.output_tokens) == (3, 4)
    assert seen["url"].startswith("https://api.openai.com/")
    assert seen["headers"]["Authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize("reply", [
    (200, b'{"content":[{"type":"text","text":"sorry, no code"}]}'),
    (200, b"not json"),
    (500, b"boom"),
])
def test_bad_replies_are_agent_errors_not_crashes(tmp_path: Path, reply) -> None:
    agent = HttpLlmAgent("anthropic", "m", KEY, transport=lambda *a: reply)
    res = agent.write_controller(_wd(tmp_path), "p")
    assert not res.ok and (tmp_path / "controller.py").read_text() == "PREVIOUS CODE"
    assert res.log_path.read_text().strip()


def test_transport_exception_is_agent_error(tmp_path: Path) -> None:
    def boom(*a):
        raise OSError(f"connect failed for key {KEY}")

    res = HttpLlmAgent("anthropic", "m", KEY, transport=boom).write_controller(_wd(tmp_path), "p")
    assert not res.ok and KEY not in res.log_path.read_text()


@pytest.mark.parametrize("pad", [0, 276, 285, 299, 300])
def test_complete_http_error_never_shows_part_of_the_key(pad) -> None:
    """#120: the error body was cut at 300 characters before redaction, so a key across the cut lost its tail and matched nothing."""
    key = "CANARYDRAFTKEY0123456789"  # made up, and not key-shaped: only the exact match can redact it
    agent = HttpLlmAgent("openai", "m", key, transport=lambda *a: (401, ("x" * pad + key + " tail").encode()))
    with pytest.raises(RuntimeError) as exc:
        agent.complete("s", "u")
    assert str(exc.value) == "RuntimeError: HTTP 401: " + ("x" * pad + "[REDACTED] tail")[:300]


def test_allowlist_and_no_base_url() -> None:
    assert set(ALLOWED_HOSTS) == {"api.anthropic.com", "api.openai.com", "generativelanguage.googleapis.com", "api.grok.com",
                                  "api.mistral.ai", "api.deepseek.com", "api.groq.com", "openrouter.ai"}
    with pytest.raises(ValueError):
        HttpLlmAgent("evil", "m", KEY)
    with pytest.raises(TypeError):
        HttpLlmAgent("openai", "m", KEY, base_url="https://evil.example")  # type: ignore[call-arg]
    for bad in ("http://api.openai.com/v1", "https://evil.example/v1", "https://api.openai.com.evil.example/x",
                "https://user@evil.example/", "https://api.openai.com:8443/x"):
        with pytest.raises(ValueError):
            check_url(bad)
    check_url("https://api.openai.com/v1/chat/completions")


def test_key_validation_and_not_in_env_or_repr() -> None:
    before = dict(os.environ)
    agent = HttpLlmAgent("openai", "m", KEY, transport=lambda *a: (500, b""))
    assert dict(os.environ) == before
    assert KEY not in repr(agent) and KEY not in str(vars(agent).get("name"))
    assert agent.secrets == (KEY,)
    for bad in ("", "has space", "line\nbreak"):
        with pytest.raises(ValueError):
            HttpLlmAgent("openai", "m", bad)


@pytest.mark.parametrize("url", ["https://api.anthropic.com@evil.com/v1", "https://api.anthropic.com:/v1/messages",
                                 "https://evil.com@api.anthropic.com/v1"])
def test_check_url_rejects_at_and_empty_port(url) -> None:
    with pytest.raises(ValueError):
        check_url(url)


def test_bool_token_counts_rejected(tmp_path: Path) -> None:
    body = json.dumps({"content": [{"type": "text", "text": f"```python\n{CODE}```"}],
                       "usage": {"input_tokens": True, "output_tokens": 5}}).encode()
    a = HttpLlmAgent("anthropic", "m", KEY, transport=lambda *x: (200, body))
    res = a.write_controller(_wd(tmp_path), "p")
    assert (res.input_tokens, res.output_tokens) == (None, 5)


def test_http_error_closed(monkeypatch) -> None:
    import io, urllib.error
    from robocoder.agents import http_llm
    closed = []
    class Op:
        def open(self, *a, **k):
            e = urllib.error.HTTPError("https://api.anthropic.com/x", 500, "x", {}, io.BytesIO(b"boom"))
            e.close = lambda: closed.append(1)
            raise e
    monkeypatch.setattr(http_llm.urllib.request, "build_opener", lambda *a: Op())
    assert http_llm.urllib_transport("https://api.anthropic.com/v1/messages", {}, b"", 1) == (500, b"boom")
    assert closed
