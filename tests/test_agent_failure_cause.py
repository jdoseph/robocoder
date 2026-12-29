"""A failed agent call says why in plain words: the cause is captured per agent type, classified, stored and sent to the page."""
from __future__ import annotations

import json
import socket
import stat
import urllib.error
from dataclasses import asdict
from pathlib import Path

import pytest

from robocoder.agents.claude import ClaudeAgent
from robocoder.agents.generic import GenericAgent, load_all
from robocoder.agents.http_llm import HttpLlmAgent
from robocoder.chain import result_digest
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import RunResult

KEY = "sk-ant-api03-CANARYCANARYCANARY0123456789abcdef"


def anthropic(status: int, etype: str, message: str):
    raw = json.dumps({"type": "error", "error": {"type": etype, "message": message}, "request_id": "req_1"}).encode()
    return lambda url, headers, body, timeout: (status, raw)


def raising(exc: BaseException):
    def transport(url, headers, body, timeout):
        raise exc
    return transport


def run_agent(agent, tmp_path: Path, **kw) -> RunResult:
    return solve(get_task("cartpole_balance"), agent, max_attempts=1, out_dir=tmp_path / "o", results_dir=tmp_path / "res",
                 render=False, max_consecutive_agent_errors=1, **kw)


def http_cause(transport, tmp_path: Path, model: str = "haiku", provider: str = "anthropic") -> dict:
    [err] = run_agent(HttpLlmAgent(provider, model, KEY, transport=transport), tmp_path).agent_errors
    assert "agent_failed" not in err.cause["headline"] and "HTTP" not in err.cause["headline"]
    assert KEY not in json.dumps(asdict(err)) and "CANARY" not in json.dumps(asdict(err))
    return err.cause


# --- HTTP agents


def test_josephs_case_short_model_name(tmp_path: Path) -> None:
    c = http_cause(anthropic(404, "not_found_error", "model: haiku"), tmp_path)
    assert c["kind"] == "model" and 'Anthropic does not know the model "haiku"' in c["headline"]
    assert "claude-haiku-5-5" in c["fix"]
    assert "HTTP 404" in c["detail"] and "not_found_error" in c["detail"] and "model: haiku" in c["detail"]


def test_invalid_key_names_the_setting_and_never_shows_the_key(tmp_path: Path) -> None:
    c = http_cause(anthropic(401, "authentication_error", f"invalid x-api-key {KEY}"), tmp_path)
    assert c["kind"] == "auth" and c["short"] == "the agent couldn't authenticate"
    assert "API key" in c["headline"] and "ANTHROPIC_API_KEY" in c["fix"] and "New run" in c["fix"]
    assert "authentication_error" in c["detail"] and "[REDACTED]" in c["detail"]


@pytest.mark.parametrize("status,etype,message,kind", [
    (400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API.", "credit"),
    (400, "invalid_request_error", "max_tokens: 8192 > 4096", "unknown"),
    (403, "permission_error", "Your API key does not have permission to use the specified resource.", "auth"),
    (429, "rate_limit_error", "This request would exceed your rate limit", "usage_limit"),
    (500, "api_error", "Internal server error", "outage"),
    (529, "overloaded_error", "Overloaded", "outage"),
])
def test_http_status_classes(status, etype, message, kind, tmp_path: Path) -> None:
    c = http_cause(anthropic(status, etype, message), tmp_path)
    assert c["kind"] == kind and message in c["detail"] and str(status) in c["detail"]
    assert c["headline"] and c["fix"] and c["short"]


def test_openai_model_and_quota(tmp_path: Path) -> None:
    def reply(status, code, message):
        return lambda *a: (status, json.dumps({"error": {"message": message, "type": "invalid_request_error", "code": code}}).encode())
    c = http_cause(reply(404, "model_not_found", "The model `gpt-x` does not exist"), tmp_path / "a", "gpt-x", "openai")
    assert c["kind"] == "model" and "OpenAI" in c["headline"]
    c = http_cause(reply(429, "insufficient_quota", "You exceeded your current quota"), tmp_path / "b", "gpt-5", "openai")
    assert c["kind"] == "credit"


def test_http_network_and_timeout_name_host_and_limit(tmp_path: Path) -> None:
    c = http_cause(raising(urllib.error.URLError(socket.gaierror(-2, "Name or service not known"))), tmp_path / "a")
    assert c["kind"] == "network" and "api.anthropic.com" in c["headline"] and "Name or service not known" in c["detail"]
    for i, exc in enumerate((TimeoutError("The read operation timed out"), urllib.error.URLError(TimeoutError("timed out")))):
        c = http_cause(raising(exc), tmp_path / f"t{i}")
        assert c["kind"] == "timeout" and "300 s" in c["headline"]


def test_http_reply_without_a_controller(tmp_path: Path) -> None:
    ok = json.dumps({"content": [{"type": "text", "text": "Sorry, I cannot."}], "usage": {}}).encode()
    c = http_cause(lambda *a: (200, ok), tmp_path)
    assert c["kind"] == "bad_reply" and "Sorry, I cannot." in c["detail"]


# --- CLI agents (fake executables, no jail, no network)


def fake_cli(tmp_path: Path, monkeypatch, name: str, body: str) -> None:
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{d}:/usr/bin:/bin")


def cli_cause(agent, tmp_path: Path) -> dict:
    [err] = run_agent(agent, tmp_path, jail="none").agent_errors
    assert err.cause is not None
    return err.cause


@pytest.mark.parametrize("body,kind,in_fix", [
    ("""echo '{"is_error": true, "result": "Invalid API key · Please run /login"}'; echo 'some warning' >&2; exit 1""", "auth", "ANTHROPIC_API_KEY"),
    ("echo 'Not logged in' >&2; exit 1", "auth", "log in"),
    ("""echo '{"is_error": true, "result": "There'"'"'s an issue with the selected model (nope). It may not exist or you may not have access to it."}'; exit 1""", "model", "model"),
    ("echo 'usage limit reached, resets 5pm' >&2; exit 1", "usage_limit", "reset"),
    ("echo 'API Error: getaddrinfo ENOTFOUND api.anthropic.com' >&2; exit 1", "network", "connection"),
    ("echo 'API Error: 529 Overloaded' >&2; exit 1", "outage", "again"),
    ("echo 'segfault in frobnicator' >&2; exit 7", "unknown", "details"),
])
def test_claude_cli_causes(body, kind, in_fix, tmp_path: Path, monkeypatch) -> None:
    fake_cli(tmp_path, monkeypatch, "claude", body)
    c = cli_cause(ClaudeAgent("nope", timeout=20, jail="none", egress="off"), tmp_path)
    assert c["kind"] == kind and in_fix in c["fix"]
    assert f"exit code {body[-1]}" in c["detail"]


def test_unknown_cli_failure_shows_the_raw_lines(tmp_path: Path, monkeypatch) -> None:
    fake_cli(tmp_path, monkeypatch, "claude", f"echo 'frobnicator broke {KEY}' >&2; exit 7")
    c = cli_cause(ClaudeAgent(timeout=20, jail="none", egress="off"), tmp_path)
    assert c["headline"].startswith("The agent call failed") and "frobnicator broke [REDACTED]" in c["detail"]


def test_cli_timeout_names_the_limit_and_how_to_raise_it(tmp_path: Path, monkeypatch) -> None:
    fake_cli(tmp_path, monkeypatch, "claude", "echo 'invalid api key' >&2; exec sleep 30")
    c = cli_cause(ClaudeAgent(timeout=1, jail="none", egress="off"), tmp_path)
    assert c["kind"] == "timeout" and "1 s" in c["headline"] and "--timeout" in c["fix"]


def test_cli_not_installed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    configs, _ = load_all()
    c = cli_cause(GenericAgent(configs["codex"], timeout=5, jail="none", egress="off"), tmp_path)
    assert c["kind"] == "cli_missing" and "codex" in c["headline"] and "developers.openai.com/codex" in c["fix"]


def test_codex_error_event_is_read_despite_stderr_noise(tmp_path: Path, monkeypatch) -> None:
    fake_cli(tmp_path, monkeypatch, "codex", """echo '{"type":"error","message":"unexpected status 401 Unauthorized"}'; echo 'Reading prompt from stdin...' >&2; exit 1""")
    configs, _ = load_all()
    c = cli_cause(GenericAgent(configs["codex"], timeout=20, jail="none", egress="off"), tmp_path)
    assert c["kind"] == "auth" and "OPENAI_API_KEY" in c["fix"] and "401 Unauthorized" in c["detail"]


def test_blocked_host_is_named_when_the_egress_allowlist_refused_it(tmp_path: Path, monkeypatch) -> None:
    fake_cli(tmp_path, monkeypatch, "codex", """exec python3 -c "
import os, socket, sys
h, p = os.environ['HTTPS_PROXY'].rsplit('/', 1)[-1].split(':')
s = socket.create_connection((h, int(p))); s.sendall(b'CONNECT blocked.example:443 HTTP/1.1\\r\\n\\r\\n')
sys.stderr.write('fetch failed: ' + s.recv(200).decode()); sys.exit(1)"
""")
    configs, _ = load_all()
    c = cli_cause(GenericAgent(configs["codex"], timeout=20, jail="none"), tmp_path)
    assert c["kind"] == "network" and "blocked.example" in c["headline"] and "--egress off" in c["fix"]


# --- stored row, old rows, events


def test_cause_is_stored_and_rows_without_it_keep_their_digest(tmp_path: Path) -> None:
    run = run_agent(HttpLlmAgent("anthropic", "haiku", KEY, transport=anthropic(404, "not_found_error", "model: haiku")), tmp_path)
    [saved] = (tmp_path / "res").glob("*.json")
    raw = json.loads(saved.read_text())
    assert raw["agent_errors"][0]["cause"] == run.agent_errors[0].cause
    back = RunResult.from_json(saved.read_text())
    assert back == run and result_digest(back) == result_digest(run)
    # a row from before this field: loads, is written back without it, and its digest has no trace of it
    del raw["agent_errors"][0]["cause"]
    legacy = RunResult.from_json(json.dumps(raw))
    assert legacy.agent_errors[0].cause is None
    assert "cause" not in json.loads(legacy.to_json())["agent_errors"][0]


def test_digest_of_an_old_row_is_unchanged(tmp_path: Path, monkeypatch) -> None:
    from robocoder import chain
    seen = []
    real = chain.canonical
    monkeypatch.setattr(chain, "canonical", lambda o: seen.append(o) or real(o))
    run = run_agent(HttpLlmAgent("anthropic", "haiku", KEY, transport=anthropic(500, "api_error", "x")), tmp_path)
    import dataclasses
    old = dataclasses.replace(run, agent_errors=[dataclasses.replace(run.agent_errors[0], cause=None)])
    seen.clear()
    chain.result_digest(old)
    assert "cause" not in seen[-1]["agent_errors"][0]


def test_cause_must_be_an_object(tmp_path: Path) -> None:
    run = run_agent(HttpLlmAgent("anthropic", "haiku", KEY, transport=anthropic(500, "api_error", "x")), tmp_path)
    d = json.loads(run.to_json())
    d["agent_errors"][0]["cause"] = "text"
    with pytest.raises(ValueError, match="cause"):
        RunResult.from_json(json.dumps(d))


def test_a_key_from_the_environment_is_redacted_even_without_a_known_shape(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaCANARY0123456789")
    fake_cli(tmp_path, monkeypatch, "agy", 'echo "API key not valid: $GEMINI_API_KEY" >&2; exit 1')
    from robocoder.agents.agy import AgyAgent
    [err] = run_agent(AgyAgent(timeout=20, jail="none", egress="off"), tmp_path, jail="none").agent_errors
    assert err.cause["kind"] == "auth" and "GEMINI_API_KEY" in err.cause["fix"]
    assert "AIzaCANARY" not in json.dumps(asdict(err))


@pytest.mark.parametrize("cli,var", [("claude", "CLAUDE_CODE_OAUTH_TOKEN"), ("claude", "ANTHROPIC_AUTH_TOKEN"), ("agy", "GOOGLE_API_KEY"), ("agy", "AGY_AUTH_CODE")])
def test_every_credential_a_cli_may_read_is_redacted(cli, var, tmp_path: Path, monkeypatch) -> None:
    from robocoder.agents.agy import AgyAgent
    monkeypatch.setenv(var, "opaqueCANARY0123456789")
    fake_cli(tmp_path, monkeypatch, cli, f'echo "bad credential ${var}" >&2; exit 1')
    agent = (ClaudeAgent if cli == "claude" else AgyAgent)(timeout=20, jail="none", egress="off")
    [err] = run_agent(agent, tmp_path, jail="none").agent_errors
    assert "bad credential [REDACTED]" in err.cause["detail"] and "opaqueCANARY" not in json.dumps(asdict(err))


@pytest.mark.parametrize("text,kind", [
    ("Your access token could not be refreshed because your refresh token was already used. Please log out and sign in again.", "auth"),
    ("[404 Not Found] models/gemini-9 is not found for API version v1beta", "model"),
])
def test_more_cli_wordings(text, kind) -> None:
    from robocoder.explain import explain_agent_error
    assert explain_agent_error(ClaudeAgent(), "agent_failed", None, text)["kind"] == kind


def test_a_finished_item_of_a_json_log_is_not_an_error_text() -> None:
    from robocoder.agents.base import STDERR_MARK, agent_failure_summary
    log = '{"type":"item.completed","status":"completed","result":"I looked at the rate limit code"}' + STDERR_MARK + "\nfetch failed"
    assert agent_failure_summary(log) == "fetch failed"
    assert agent_failure_summary('{"status":"ERROR","response":"no such model"}') == "no such model"  # agy
