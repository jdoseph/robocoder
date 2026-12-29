"""Every HTTP provider of HttpLlmAgent, on a stub transport: request, key header, reply, usage and errors. No network, no real keys."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from robocoder.agents.http_llm import ALLOWED_HOSTS, ENDPOINTS, HttpLlmAgent, check_url
from robocoder.agents.models import default_model
from robocoder.explain import _PROVIDERS
from robocoder.specdraft import KEY_ENV, pick_provider
from tests.test_agent_failure_cause import http_cause

KEY = "FAKEKEY.for-tests-only.0123456789"  # no known key shape: only the exact match can redact it
CODE = "def control(obs, t):\n    return [1.0]\n"
TEXT = f"```python\n{CODE}```"
GOOGLE = "https://generativelanguage.googleapis.com/v1beta/models/"
# provider: (url, name of the field with the token limit, key variable, name in messages)
CHAT = {
    "openai": ("https://api.openai.com/v1/chat/completions", "max_completion_tokens", "OPENAI_API_KEY", "OpenAI"),
    "xai": ("https://api.grok.com/v1/chat/completions", "max_completion_tokens", "XAI_API_KEY", "xAI"),
    "mistral": ("https://api.mistral.ai/v1/chat/completions", "max_tokens", "MISTRAL_API_KEY", "Mistral"),
    "deepseek": ("https://api.deepseek.com/chat/completions", "max_tokens", "DEEPSEEK_API_KEY", "DeepSeek"),
    "groq": ("https://api.groq.com/openai/v1/chat/completions", "max_completion_tokens", "GROQ_API_KEY", "Groq"),
    "openrouter": ("https://openrouter.ai/api/v1/chat/completions", "max_tokens", "OPENROUTER_API_KEY", "OpenRouter"),
}
NAMES = {**{p: (v[2], v[3]) for p, v in CHAT.items()}, "google": ("GEMINI_API_KEY", "Google Gemini"), "anthropic": ("ANTHROPIC_API_KEY", "Anthropic")}
NEW = ["google", *(p for p in CHAT if p != "openai")]


class Stub:
    def __init__(self, reply: dict, status: int = 200) -> None:
        self.reply, self.status = reply, status

    def __call__(self, url, headers, body, timeout):
        self.url, self.headers, self.body = url, headers, json.loads(body)
        return self.status, json.dumps(self.reply).encode()


def chat_reply(content=TEXT, stop="stop") -> dict:
    return {"model": "served-model", "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": stop}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 4}}


def google_reply(*parts: dict, stop="STOP") -> dict:
    return {"modelVersion": "served-model", "candidates": [{"content": {"role": "model", "parts": list(parts or ({"text": TEXT},))}, "finishReason": stop}],
            "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 4, "thoughtsTokenCount": 5, "totalTokenCount": 12}}


def write(provider: str, stub, tmp_path: Path, model: str = "some/model:1"):
    (tmp_path / "TASK.md").write_text("TASK TEXT")
    return HttpLlmAgent(provider, model, KEY, transport=stub, max_tokens=777).write_controller(tmp_path, "PROMPT")


def test_every_provider_is_covered_here_and_known_everywhere() -> None:
    assert set(ENDPOINTS) == set(NAMES) == set(dict(KEY_ENV)) == {n.removeprefix("http-") for n in _PROVIDERS}
    assert set(ALLOWED_HOSTS) == {urlsplit(u).hostname for u in ENDPOINTS.values()}
    for provider, (var, name) in NAMES.items():
        check_url(ENDPOINTS[provider])
        assert dict(KEY_ENV)[provider] == var
        assert _PROVIDERS[f"http-{provider}"][:3] == (name, urlsplit(ENDPOINTS[provider]).hostname, var)
        assert pick_provider({var: "k"}) == (provider, "k")


@pytest.mark.parametrize("provider", CHAT)
def test_chat_completions_request_and_reply(provider, tmp_path: Path) -> None:
    url, limit, _, _ = CHAT[provider]
    stub = Stub(chat_reply())
    res = write(provider, stub, tmp_path)
    assert stub.url == url and stub.headers == {"Authorization": f"Bearer {KEY}", "content-type": "application/json"}
    assert set(stub.body) == {"model", "messages", limit} and stub.body["model"] == "some/model:1" and stub.body[limit] == 777
    assert [m["role"] for m in stub.body["messages"]] == ["system", "user"]
    assert "PROMPT" in stub.body["messages"][1]["content"] and "TASK TEXT" in stub.body["messages"][1]["content"]
    assert KEY not in json.dumps(stub.body)
    assert res.ok and (tmp_path / "controller.py").read_text() == CODE
    assert (res.input_tokens, res.output_tokens, res.reported_model) == (3, 4, "served-model")


def test_google_request_and_reply(tmp_path: Path) -> None:
    stub = Stub(google_reply({"text": "let me think: ```python\nbad\n```", "thought": True}, {"text": TEXT[:20]}, {"text": TEXT[20:]}))
    res = write("google", stub, tmp_path, "gemini-4-neon")
    assert stub.url == GOOGLE + "gemini-4-neon:generateContent"
    assert stub.headers == {"x-goog-api-key": KEY, "content-type": "application/json"}
    assert set(stub.body) == {"systemInstruction", "contents", "generationConfig"}
    assert "robot controller" in stub.body["systemInstruction"]["parts"][0]["text"]
    [turn] = stub.body["contents"]
    assert turn["role"] == "user" and "TASK TEXT" in turn["parts"][0]["text"]
    assert stub.body["generationConfig"] == {"maxOutputTokens": 777}
    assert res.ok and (tmp_path / "controller.py").read_text() == CODE  # the thought is not part of the answer
    assert (res.input_tokens, res.output_tokens, res.reported_model) == (3, 9, "served-model")  # thinking is output, as it is billed


@pytest.mark.parametrize("model", ["../../v1/x", "a/b:c", "m?key=1", "m#x", "@evil.example/"])
def test_google_model_id_cannot_leave_its_place_in_the_url(model, tmp_path: Path) -> None:
    stub = Stub(google_reply())
    write("google", stub, tmp_path, model)
    parts = urlsplit(stub.url)
    assert stub.url.startswith(GOOGLE) and stub.url.endswith(":generateContent")
    assert parts.path.count("/") == 3 and not parts.query and not parts.fragment


def test_google_without_candidates_is_a_failed_call(tmp_path: Path) -> None:
    res = write("google", Stub({"promptFeedback": {"blockReason": "SAFETY"}, "usageMetadata": {"promptTokenCount": 3}}), tmp_path, "m")
    assert not res.ok and res.failure.problem == "bad_reply" and (res.input_tokens, res.output_tokens) == (3, None)


def test_a_reply_in_chunks_is_read_without_the_thinking(tmp_path: Path) -> None:
    chunks = [{"type": "thinking", "thinking": [{"type": "text", "text": "hm"}]}, {"type": "text", "text": TEXT}]
    assert write("mistral", Stub(chat_reply(chunks)), tmp_path).ok
    assert HttpLlmAgent("mistral", "m", KEY, transport=Stub(chat_reply(chunks))).complete("s", "u") == TEXT


@pytest.mark.parametrize("provider", NEW)
@pytest.mark.parametrize("status,message,kind", [
    (401, "Unauthorized", "auth"), (429, "Too many requests", "usage_limit"), (402, "Payment required", "credit"),
    (500, "Internal error", "outage"), (503, "Unavailable", "outage"), (404, "No such thing", "model"),
])
def test_errors_name_the_provider_and_what_to_do(provider, status, message, kind, tmp_path: Path) -> None:
    c = http_cause(Stub({"error": {"code": status, "message": message}}, status), tmp_path, default_model(provider), provider)
    var, name = NAMES[provider]
    assert c["kind"] == kind and name in c["headline"] and str(status) in c["detail"]
    if kind == "auth":
        assert var in c["fix"]
    if kind == "model":
        assert default_model(provider) in c["fix"]
    if kind == "outage":
        assert _PROVIDERS[f"http-{provider}"][4] in c["fix"]


@pytest.mark.parametrize("provider,message,kind", [
    ("google", "API key not valid. Please pass a valid API key.", "auth"),
    ("xai", "Incorrect API key provided: xa***yz.", "auth"),
    ("deepseek", "Model Not Exist", "model"),
    ("mistral", "Invalid model: mistral-huge", "model"),
])
def test_a_400_is_explained_by_its_text(provider, message, kind, tmp_path: Path) -> None:
    assert http_cause(Stub({"error": {"message": message}}, 400), tmp_path, "m", provider)["kind"] == kind


@pytest.mark.parametrize("where", ["top", "choice"])
def test_openrouter_error_inside_a_200(where, tmp_path: Path) -> None:
    err = {"code": 429, "message": "Rate limit exceeded"}
    body = {"error": err} if where == "top" else {"choices": [{"message": {"content": ""}, "finish_reason": "error", "error": err}]}
    c = http_cause(Stub(body), tmp_path / "a", "m", "openrouter")
    assert c["kind"] == "usage_limit" and "HTTP 429" in c["detail"]
    with pytest.raises(RuntimeError, match="HTTP 429"):
        HttpLlmAgent("openrouter", "m", KEY, transport=Stub(body)).complete("s", "u")


def stopped(provider: str, stop: str, text: str = "") -> dict:
    return google_reply({"text": text}, stop=stop) if provider == "google" else chat_reply(text, stop)


@pytest.mark.parametrize("provider", NAMES)
def test_the_stop_reason_is_kept(provider, tmp_path: Path) -> None:
    body = {"content": [{"type": "text", "text": TEXT}], "stop_reason": "STOPWORD"} if provider == "anthropic" else stopped(provider, "STOPWORD", TEXT)
    res = write(provider, Stub(body), tmp_path)
    assert res.ok and (res.reply.text, res.reply.stop_reason, res.reply.token_limit) == (TEXT, "STOPWORD", 777)


@pytest.mark.parametrize("provider,stop", [("google", "MAX_TOKENS"), ("mistral", "model_length"), *((p, "length") for p in CHAT)])
def test_a_reply_cut_at_the_token_limit_says_so(provider, stop, tmp_path: Path) -> None:
    res = write(provider, Stub(stopped(provider, stop, TEXT[:20])), tmp_path)
    assert res.failure.problem == "token_limit" and res.failure.token_limit == 777 and stop in res.reply.problem


def test_google_that_thought_until_the_limit_says_so(tmp_path: Path) -> None:
    res = write("google", Stub(google_reply({"text": "hm", "thought": True}, stop="MAX_TOKENS")), tmp_path)
    assert "whole 777-token limit on thinking" in res.reply.problem


@pytest.mark.parametrize("body,stop", [
    ({"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}}, "PROHIBITED_CONTENT"),
    ({"candidates": [{"finishReason": "SAFETY"}]}, "SAFETY"),
])
def test_google_that_declined_says_so(body, stop, tmp_path: Path) -> None:
    res = write("google", Stub(body), tmp_path)
    assert res.reply.stop_reason == stop and "declined to answer" in res.reply.problem


@pytest.mark.parametrize("body", [{"error": "boom"}, {"error": {"message": "boom"}}, {"choices": [{"message": {"content": ""}, "error": {"code": "x", "message": "boom"}}]}])
def test_openrouter_error_without_a_status_is_still_an_error(body, tmp_path: Path) -> None:
    res = write("openrouter", Stub(body), tmp_path)
    assert not res.ok and res.failure.http_status == 502 and "boom" in res.log_path.read_text()


@pytest.mark.parametrize("provider", CHAT)
@pytest.mark.parametrize("content", [5, {"a": 1}, [5], [{"type": "text", "text": 5}]])
def test_odd_content_is_an_agent_error_not_a_crash(provider, content, tmp_path: Path) -> None:
    assert write(provider, Stub(chat_reply(content)), tmp_path).failure.problem == "bad_reply"
    with pytest.raises(RuntimeError):
        HttpLlmAgent(provider, "m", KEY, transport=Stub(chat_reply(content))).complete("s", "u")


@pytest.mark.parametrize("candidate", [5, {"content": 5}, {"content": {"parts": [5]}}, {"content": {"parts": [{"text": 5}]}}, {"content": {"parts": {"a": 1}}}])
def test_odd_google_reply_is_an_agent_error_not_a_crash(candidate, tmp_path: Path) -> None:
    assert write("google", Stub({"candidates": [candidate]}), tmp_path).failure.problem == "bad_reply"
    with pytest.raises(RuntimeError):
        HttpLlmAgent("google", "m", KEY, transport=Stub({"candidates": [candidate]})).complete("s", "u")


@pytest.mark.parametrize("provider", NEW)
def test_the_key_stays_out_of_logs_and_errors(provider, tmp_path: Path) -> None:
    stub = Stub({"error": {"message": f"bad key {KEY}"}}, 401)
    assert KEY not in write(provider, stub, tmp_path).log_path.read_text()
    assert KEY not in stub.url
    with pytest.raises(RuntimeError) as exc:
        HttpLlmAgent(provider, "m", KEY, transport=stub).complete("s", "u")
    assert KEY not in str(exc.value) and "[REDACTED]" in str(exc.value)
