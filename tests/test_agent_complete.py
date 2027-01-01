"""TG5: complete_text() asks an agent for text only: no tools, empty jailed workdir, egress allowlist. Fake CLIs, no network."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

import robocoder.agents.complete as complete
from robocoder import egress
from robocoder.agents import load_all, make_agent
from robocoder.agents.complete import complete_text
from robocoder.agents.http_llm import TIMEOUT_S, HttpLlmAgent
from robocoder.sandbox import bwrap_available
from robocoder.specdraft import DraftError

CANARY = "sk-test-CANARY-0000"
CODING_FLAGS = ("--dangerously-skip-permissions", "--permission-mode", "--add-dir", "--mode", "--force", "yolo", "acceptEdits")
needs_bwrap = pytest.mark.skipif(not bwrap_available(), reason="bwrap not available")

# Reports what the CLI saw as its own text answer, in the CLI's JSON envelope.
PROBE = '''#!/usr/bin/python3
import json, os, socket, sys
seen = {"argv": sys.argv[1:], "stdin": sys.stdin.read(), "cwd": os.getcwd(), "files": os.listdir("."),
        "secret_visible": os.path.exists(%(secret)r), "nics": [n for _, n in socket.if_nameindex()],
        "gh_token": "GH_TOKEN" in os.environ}
host, port = os.environ["HTTPS_PROXY"].rpartition("/")[2].split(":")
s = socket.create_connection((host, int(port)), timeout=10)
s.sendall(b"CONNECT evil.example:443 HTTP/1.1\\r\\n\\r\\n")
seen["evil"] = s.recv(200).decode().split("\\r\\n")[0]
text = json.dumps(seen)
print(json.dumps({"type": "result", "is_error": False, "result": text} if %(name)r == "claude" else {"status": "SUCCESS", "response": text}))
'''


@pytest.fixture
def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Installs a fake CLI first on PATH, with a private HOME so the real CLI state is never bound."""
    bindir, home = tmp_path / "bin", tmp_path / "home"
    bindir.mkdir()
    home.mkdir()
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(home))
    for var in egress.PROXY_VARS:
        monkeypatch.delenv(var, raising=False)

    def install(name: str, script: str) -> None:
        (bindir / name).write_text(script)
        (bindir / name).chmod(0o755)

    return install


def _print(doc: object, code: int = 0, stderr: str = "") -> str:
    return f"#!/usr/bin/python3\nimport sys\nprint({json.dumps(doc)!r})\nsys.stderr.write({stderr!r})\nsys.exit({code})\n"


def _spy(monkeypatch: pytest.MonkeyPatch) -> dict:
    seen: dict = {}
    real = complete.run_cli_ex

    def spy(cmd, workdir, timeout, **kw):
        seen.update(kw, cmd=cmd, workdir=Path(workdir), timeout=timeout, before=os.listdir(workdir))
        return real(cmd, workdir, timeout, **kw)

    monkeypatch.setattr(complete, "run_cli_ex", spy)
    return seen


@needs_bwrap
@pytest.mark.parametrize("name", ["claude", "agy"])
def test_cli_gets_no_tools_an_empty_jail_and_the_allowlist(name, fake_cli, tmp_path, monkeypatch) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("x")
    monkeypatch.setenv("GH_TOKEN", "gh")
    fake_cli(name, PROBE % {"secret": str(secret), "name": name})
    spy = _spy(monkeypatch)
    seen = json.loads(complete_text(make_agent(name, "some-model"), "SYSTEM TEXT", "--dangerously-looking goal"))

    argv = seen["argv"]
    assert not [f for f in CODING_FLAGS if f in argv]
    assert argv[argv.index("--output-format") + 1] == "json" and argv[argv.index("--model") + 1] == "some-model"
    if name == "claude":
        assert argv[argv.index("--max-turns") + 1] == "1"
        assert argv[argv.index("--allowedTools") + 1] == "" and argv[argv.index("--tools") + 1] == ""
        assert "--strict-mcp-config" in argv
        assert argv[argv.index("--system-prompt") + 1] == "SYSTEM TEXT"
        assert seen["stdin"] == "--dangerously-looking goal"  # never argv, where it could parse as a flag
    else:
        prompt = argv[argv.index("-p") + 1]
        assert prompt.startswith("SYSTEM TEXT") and prompt.endswith("--dangerously-looking goal")
        assert "--sandbox" in argv

    assert seen["files"] == [] and spy["before"] == [] and not spy["workdir"].exists()
    assert not seen["secret_visible"] and not seen["gh_token"]
    assert seen["nics"] == ["lo"] and " 403 " in seen["evil"]
    assert spy["egress_hosts"] == egress.DEFAULT_HOSTS[name]
    assert spy["jail"] == "auto" and spy["timeout"] == 60.0


def test_no_bwrap_fails_closed(fake_cli, monkeypatch) -> None:
    import robocoder.sandbox as sandbox
    monkeypatch.setattr(sandbox, "bwrap_available", lambda: False)
    fake_cli("claude", _print({"type": "result", "result": "UNJAILED"}))
    with pytest.raises(RuntimeError, match="without a filesystem jail"):
        complete_text(make_agent("claude", "default"), "s", "u")


@pytest.mark.parametrize("name,doc,code", [
    ("claude", {"type": "result", "is_error": True, "result": "boom"}, 0),
    ("claude", {"type": "result", "is_error": False, "result": "boom"}, 1),
    ("claude", {"type": "result", "subtype": "error_max_turns", "is_error": False}, 0),
    ("claude", {"type": "result", "is_error": False, "result": "  "}, 0),
    ("claude", "not an object", 0),
    ("agy", {"status": "ERROR", "response": "boom"}, 0),
    ("agy", {"status": "SUCCESS", "response": None}, 0),
])
def test_cli_failures_are_errors_not_replies(name, doc, code, fake_cli) -> None:
    fake_cli(name, _print(doc, code))
    with pytest.raises(RuntimeError, match=name):
        complete_text(make_agent(name, "default", jail="none"), "s", "u")


def test_cli_timeout_is_enforced(fake_cli) -> None:
    fake_cli("agy", "#!/bin/sh\nsleep 30\n")
    start = time.monotonic()
    with pytest.raises(RuntimeError, match="timed out"):
        complete_text(make_agent("agy", "default", jail="none"), "s", "u", timeout=0.5)
    assert time.monotonic() - start < 15


def test_cli_key_from_the_environment_is_redacted(fake_cli, monkeypatch) -> None:
    key = "plainCANARY123456"  # not an sk- shape: only an explicit secret catches it
    monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    agent = make_agent("claude", "default", jail="none")
    fake_cli("claude", _print({"type": "result", "result": "x"}, 1, stderr=f"bad key {key}"))
    with pytest.raises(RuntimeError) as err:
        complete_text(agent, "s", "u")
    assert "bad key" in str(err.value) and key not in str(err.value)
    fake_cli("claude", _print({"type": "result", "result": f"reply {key}"}))
    assert complete_text(agent, "s", "u") == "reply [REDACTED]"


@pytest.mark.parametrize("name", ["gemini", "codex", "aider", "cursor", "scripted"])
def test_coding_agents_are_refused_without_running(name, monkeypatch) -> None:
    assert name == "scripted" or name in load_all()[0]
    monkeypatch.setattr(complete, "run_cli_ex", lambda *a, **k: pytest.fail("must not start a process"))
    with pytest.raises(DraftError, match=name):
        complete_text(make_agent(name, "default"), "s", "u")


def test_http_agent_delegates_with_the_timeout() -> None:
    seen: dict = {}

    def transport(url, headers, body, timeout):
        seen.update(body=json.loads(body), timeout=timeout)
        return 200, json.dumps({"content": [{"type": "text", "text": f"hello {CANARY}"}]}).encode()

    agent = HttpLlmAgent("anthropic", "m", CANARY, transport=transport)
    assert complete_text(agent, "SYS", "USER", timeout=7.0) == "hello [REDACTED]"
    assert seen["body"]["system"] == "SYS" and seen["body"]["messages"][0]["content"] == "USER"
    assert seen["timeout"] == 7.0
    assert agent._timeout == TIMEOUT_S  # the caller's agent is not changed


@pytest.mark.parametrize("fail", ["status", "raise"])
def test_http_key_never_leaks(fail, capfd, caplog) -> None:
    def transport(url, headers, body, timeout):
        if fail == "raise":
            raise OSError(f"boom {headers['x-api-key']}")
        return 401, f"bad key {headers['x-api-key']}".encode()

    with pytest.raises(RuntimeError) as err:
        complete_text(HttpLlmAgent("anthropic", "m", CANARY, transport=transport), "s", "u")
    out, errout = capfd.readouterr()
    assert "[REDACTED]" in str(err.value)
    assert CANARY not in str(err.value) + out + errout + caplog.text


@pytest.mark.parametrize("provider,body", [
    ("anthropic", {"content": []}),
    ("openai", {"choices": [{"message": {"content": None, "refusal": "no"}}]}),
])
def test_empty_http_reply_is_an_error(provider, body) -> None:
    agent = HttpLlmAgent(provider, "m", CANARY, transport=lambda *a: (200, json.dumps(body).encode()))
    with pytest.raises(RuntimeError, match="no text reply"):
        complete_text(agent, "s", "u")


@pytest.mark.parametrize("bad", ["\0", "\ud800"])
@pytest.mark.parametrize("name", ["claude", "agy"])
def test_text_a_cli_cannot_receive_is_refused(name, bad, fake_cli) -> None:
    fake_cli(name, _print({"type": "result", "result": "x", "status": "SUCCESS", "response": "x"}))
    for system, user in (("s", f"u{bad}"), (f"s{bad}", "u")):
        with pytest.raises(DraftError, match="prompt"):
            complete_text(make_agent(name, "default", jail="none"), system, user)


def test_every_passed_credential_is_redacted_but_settings_are_not(fake_cli, monkeypatch) -> None:
    monkeypatch.setenv("AGY_PASSWORD", "hunter2-hunter2")
    monkeypatch.setenv("AGY_ACCESS_CODE", "plain-code-123")
    monkeypatch.setenv("AGY_MODEL", "some-model-name")
    fake_cli("agy", _print({"status": "SUCCESS", "response": "hunter2-hunter2 plain-code-123 some-model-name"}))
    assert complete_text(make_agent("agy", "default", jail="none"), "s", "u") == "[REDACTED] [REDACTED] some-model-name"


def test_agy_complete_omits_nested_sandbox_under_seatbelt(monkeypatch) -> None:
    """Under macOS seatbelt, agy cannot nest its own --sandbox (same rule as AgyAgent.write_controller)."""
    from robocoder.agents.base import CliRun

    cmds: list[list[str]] = []

    def fake_run(cmd, workdir, timeout, **kw):
        cmds.append(list(cmd))
        return CliRun(True, 0.0, json.dumps({"status": "SUCCESS", "response": "ok"}), 0)

    monkeypatch.setattr(complete, "run_cli_ex", fake_run)
    monkeypatch.setattr(complete, "resolve_jail_mode", lambda mode: "seatbelt")
    assert complete_text(make_agent("agy", "default", jail="auto"), "s", "u") == "ok"
    assert "--sandbox" not in cmds[-1]

    monkeypatch.setattr(complete, "resolve_jail_mode", lambda mode: "bwrap")
    assert complete_text(make_agent("agy", "default", jail="auto"), "s", "u") == "ok"
    assert "--sandbox" in cmds[-1]
