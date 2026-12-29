"""#147: a task draft whose reply was used up by thinking, or cut at the token limit, says so. Stub transports, no network."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from robocoder import cli
from robocoder.agents import http_llm
from robocoder.specdraft import DRAFT_MAX_TOKENS, KEY_ENV
from robocoder.webapi import spec_draft_response

KEY = "FAKEKEY.for-tests-only.0123456789"
SPEC = json.dumps({"rig": "arm_reach", "goal": "reach", "target": [0.5, 0.0, 0.3], "tolerance": 0.03, "time_limit": 5.0})
PROVIDERS = [p for p, _ in KEY_ENV]
LIMIT_FIELD = {"anthropic": "max_tokens", "mistral": "max_tokens", "deepseek": "max_tokens", "openrouter": "max_tokens"}


def cut_reply(provider: str, text: str = "") -> dict:
    """The provider's answer when the model thought and then reached the token limit, after writing `text`."""
    if provider == "anthropic":
        content = [{"type": "thinking", "thinking": "", "signature": "x"}, *([{"type": "text", "text": text}] if text else [])]
        return {"content": content, "stop_reason": "max_tokens", "usage": {"input_tokens": 9, "output_tokens": DRAFT_MAX_TOKENS}}
    if provider == "google":
        parts = [{"text": "hm", "thought": True}, *([{"text": text}] if text else [])]
        return {"candidates": [{"content": {"parts": parts}, "finishReason": "MAX_TOKENS"}], "usageMetadata": {"thoughtsTokenCount": 9}}
    return {"choices": [{"message": {"content": text or None}, "finish_reason": "length"}],
            "usage": {"completion_tokens": 9, "completion_tokens_details": {"reasoning_tokens": 9}}}


class Stub:
    def __init__(self, reply: dict) -> None:
        self.reply, self.calls = reply, []

    def __call__(self, url, headers, body, timeout):
        self.calls.append((json.loads(body), timeout))
        return 200, json.dumps(self.reply).encode()


def draft_cli(provider: str, stub: Stub, monkeypatch, tmp_path: Path, capsys) -> tuple[int, str]:
    monkeypatch.chdir(tmp_path)
    for p, var in KEY_ENV:
        monkeypatch.setenv(var, KEY) if p == provider else monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(http_llm, "urllib_transport", stub)
    code = cli.main(["spec", "draft", "reach out", "--drafter", provider, "--yes", "--out", "s.json"])
    return code, capsys.readouterr().err


def draft_web(provider: str, stub: Stub) -> tuple[int, str]:
    status, reply = spec_draft_response({"goal": "reach out", "drafter": provider}, [KEY], stub)
    return status, reply["error"]


@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_reply_that_is_only_thinking_is_a_clear_error_and_no_draft(provider, monkeypatch, tmp_path: Path, capsys) -> None:
    want = f"the model used its whole {DRAFT_MAX_TOKENS}-token limit on thinking and wrote no text"
    stub = Stub(cut_reply(provider))
    code, err = draft_cli(provider, stub, monkeypatch, tmp_path, capsys)
    assert code == 2 and "draft failed" in err and want in err
    assert list(tmp_path.iterdir()) == []
    status, error = draft_web(provider, stub)
    assert status == 502 and want in error
    assert len(stub.calls) == 2  # one each: the same limit would be used up again


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("text", [SPEC[:40], SPEC + "\nThis task asks the arm to"])
def test_a_draft_cut_at_the_limit_is_not_used(provider, text, monkeypatch, tmp_path: Path, capsys) -> None:
    stub = Stub(cut_reply(provider, text))
    code, err = draft_cli(provider, stub, monkeypatch, tmp_path, capsys)
    assert code == 2 and f"cut at the {DRAFT_MAX_TOKENS}-token limit" in err
    assert list(tmp_path.iterdir()) == []
    status, error = draft_web(provider, stub)
    assert status == 502 and f"cut at the {DRAFT_MAX_TOKENS}-token limit" in error
    assert len(stub.calls) == 2


@pytest.mark.parametrize("provider", PROVIDERS)
def test_every_drafter_has_the_tokens_and_the_time_to_think(provider, monkeypatch, tmp_path: Path, capsys) -> None:
    stub = Stub(cut_reply(provider))
    draft_cli(provider, stub, monkeypatch, tmp_path, capsys)
    draft_web(provider, stub)
    for body, timeout in stub.calls:
        sent = body["generationConfig"]["maxOutputTokens"] if provider == "google" else body[LIMIT_FIELD.get(provider, "max_completion_tokens")]
        assert sent == DRAFT_MAX_TOKENS >= 8192
        # At least the speed the solve path allows for (http_llm.MAX_TOKENS in TIMEOUT_S), or the call ends before its limit.
        assert timeout >= sent * http_llm.TIMEOUT_S / http_llm.MAX_TOKENS


def test_a_stop_reason_cannot_leak_the_key(monkeypatch, tmp_path: Path, capsys) -> None:
    stub = Stub({"content": [], "stop_reason": f"odd {KEY}"})
    code, err = draft_cli("anthropic", stub, monkeypatch, tmp_path, capsys)
    assert code == 2 and "the reply was empty" in err and KEY not in err
