"""Detecting the coding CLIs (robocoder/cliagents.py) with stub programs on a PATH of the test's own. No real CLI is started."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from robocoder import cliagents
from robocoder.agents.generic import agents_dir, load_all
from robocoder.agents.models import MODELS
from robocoder.egress import hosts_for
from robocoder.runs import AGENT_BODY_KEYS
from robocoder.serve import make_server
from tests.fake_llm import FakeTransport
from tests.test_serve import post, req

TOKEN = "tok-CLICANARY-0123456789"
IDS = ["claude", "codex", "agy", "grok", "gemini", "cursor", "aider"]


@pytest.fixture()
def host(tmp_path, monkeypatch):
    """An empty computer: put(name, script) installs a program; every start is logged in calls()."""
    bindir, home, log = tmp_path / "bin", tmp_path / "home", tmp_path / "calls"
    bindir.mkdir()
    home.mkdir()
    log.touch()
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("HOME", str(home))
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "SSH_CONNECTION", "SSH_TTY", "CODEX_API_KEY", "GROK_HOME", "CURSOR_API_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY",
                "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI", "CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(cliagents.sys, "platform", "linux")

    class Host:
        def __init__(self):
            self.home = home

        def put(self, name: str, script: str) -> None:
            path = bindir / name
            path.write_text(f'#!/bin/sh\necho "{name} $*" >> {log}\n{script}\n')
            path.chmod(0o755)

        def calls(self) -> list[str]:
            return log.read_text().splitlines()
    return Host()


def claude(status: str, version: str = "2.1.357 (Claude Code)") -> str:
    return f'case "$*" in --version) echo "{version}";; "auth status") {status};; "auth login") {{ sleep 0.4; touch "$HOME/in"; }};; esac'


IN = f"""echo '{{"loggedIn": true, "email": "me@example.test", "token": "{TOKEN}"}}'"""
OUT = """echo '{"loggedIn": false}'; exit 1"""


def rows(detector) -> dict[str, dict]:
    return {r["id"]: r for r in detector.payload()["agents"]}


@pytest.fixture()
def mk(tmp_path):
    servers = []

    def make(**kw):
        (tmp_path / "root" / "web").mkdir(parents=True, exist_ok=True)
        s = make_server(root=tmp_path / "root", port=0, transport=FakeTransport(), render=False, **kw)
        threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        servers.append(s)
        return s
    yield make
    for s in servers:
        s.shutdown()
        s.server_close()


def test_nothing_installed_gives_one_install_line_each(host):
    got = rows(cliagents.Detector())
    assert list(got) == IDS
    for r in got.values():
        assert (r["state"], r["status"], r["version"], r["can_login"]) == ("not_installed", "not installed", None, False)
        assert r["install_command"] and "\n" not in r["install_command"]
    assert host.calls() == []


def test_signed_in_signed_out_and_unknown(host):
    host.put("claude", claude(IN))
    host.put("codex", 'case "$*" in --version) echo "codex-cli 0.150.1";; "login status") echo "Not logged in" >&2; exit 1;; esac')
    host.put("agy", 'case "$*" in --version) echo 1.6.5;; "login --status") exit 2;; esac')
    host.put("cursor-agent", "echo 2026.12.23-045d656")
    got = rows(cliagents.Detector())
    assert (got["claude"]["state"], got["claude"]["status"], got["claude"]["version"]) == ("ready", "signed in, ready", "2.1.357")
    assert (got["codex"]["state"], got["codex"]["status"], got["codex"]["login_command"]) == ("signed_out", "installed, not signed in", "codex login")
    assert (got["agy"]["state"], got["agy"]["status"]) == ("unknown", "installed, sign-in could not be checked")
    assert got["cursor"]["state"] == "unknown" and got["cursor"]["version"] == "2026.12.23-045d656"
    assert sorted(host.calls()) == ["agy --version", "agy login --status", "claude --version", "claude auth status", "codex --version", "codex login status",
                                    "cursor-agent --version"]


def test_nothing_a_cli_prints_is_passed_on(host):
    host.put("claude", claude(IN))
    host.put("codex", f'echo "{TOKEN} me@example.test"')
    text = json.dumps(cliagents.Detector().payload())
    assert TOKEN not in text and "example.test" not in text and str(host.home) not in text and str(Path(host.home).parent) not in text


@pytest.mark.parametrize("version, creds, state", [("2.1.40", False, "signed_out"), ("2.1.40", True, "ready"), ("weird", False, "signed_out")])
def test_an_old_claude_is_not_asked_because_it_would_take_the_words_as_a_prompt(host, version, creds, state):
    host.put("claude", claude(IN, version))
    if creds:
        (host.home / ".claude").mkdir()
        (host.home / ".claude" / ".credentials.json").write_text(TOKEN)
    assert rows(cliagents.Detector())["claude"]["state"] == state
    assert host.calls() == ["claude --version"]


def test_gemini_and_aider_are_found_by_file_or_variable_name(host, monkeypatch):
    host.put("gemini", "echo 0.73.0")
    host.put("aider", "echo aider 0.90.0")
    got = rows(cliagents.Detector())
    assert (got["gemini"]["state"], got["gemini"]["can_login"], got["gemini"]["login_command"]) == ("signed_out", False, "gemini")
    assert (got["aider"]["state"], got["aider"]["status"], got["aider"]["login_command"]) == ("signed_out", "installed, no API key set", None)
    assert "OPENROUTER_API_KEY" in got["aider"]["login_hint"]
    (host.home / ".gemini").mkdir()
    (host.home / ".gemini" / "oauth_creds.json").write_text(TOKEN)
    monkeypatch.setenv("OPENROUTER_API_KEY", TOKEN)
    payload = cliagents.Detector().payload()
    assert {r["id"]: r["state"] for r in payload["agents"]} | {"gemini": "ready", "aider": "ready"} == {r["id"]: r["state"] for r in payload["agents"]}
    assert TOKEN not in json.dumps(payload)


def test_grok_is_signed_in_when_it_has_a_login_file(host, monkeypatch):
    host.put("grok", 'echo "grok 1.0.122 (abc)"')
    got = rows(cliagents.Detector())["grok"]
    assert (got["state"], got["version"], got["login_command"], got["name"]) == ("signed_out", "1.0.122", "grok login", "Grok Build")
    monkeypatch.setenv("XAI_API_KEY", TOKEN)  # a run never uses it
    assert rows(cliagents.Detector())["grok"]["state"] == "signed_out"
    for home in (host.home / ".grok", host.home / "elsewhere"):
        home.mkdir()
        (home / "auth.json").write_text(TOKEN)
        payload = cliagents.Detector().payload()
        assert [r["state"] for r in payload["agents"] if r["id"] == "grok"] == ["ready"] and TOKEN not in json.dumps(payload)
        (home / "auth.json").unlink()
        monkeypatch.setenv("GROK_HOME", str(host.home / "elsewhere"))
    assert set(host.calls()) == {"grok --version"}


def test_a_cli_that_hangs_is_stopped(host, monkeypatch):
    monkeypatch.setattr(cliagents, "PROBE_TIMEOUT_S", 0.5)
    host.put("agy", 'case "$*" in --version) echo 1.6.5;; *) exec /bin/sleep 30;; esac')
    t = time.monotonic()
    assert rows(cliagents.Detector())["agy"]["state"] == "unknown"
    assert time.monotonic() - t < 10


def test_only_allowed_variables_reach_a_cli(host, monkeypatch, tmp_path):
    monkeypatch.setenv("GH_TOKEN", TOKEN)
    host.put("agy", f'/usr/bin/env > {tmp_path}/env.txt')
    rows(cliagents.Detector())
    assert "HOME=" in (tmp_path / "env.txt").read_text() and TOKEN not in (tmp_path / "env.txt").read_text()


def test_results_are_kept_for_a_short_time_and_check_again_refreshes(host, mk):
    srv = mk()
    get = lambda: {r["id"]: r["state"] for r in json.loads(req(srv, "GET", "/api/cli-agents")[2])["agents"]}
    assert get()["claude"] == "not_installed"
    host.put("claude", claude(IN))
    assert get()["claude"] == "not_installed"
    status, _, data = post(srv, path="/api/cli-agents/refresh")
    assert status == 200 and json.loads(data)["agents"][0]["state"] == "ready"
    assert get()["claude"] == "ready" and len(host.calls()) == 2


def test_sign_in_starts_the_fixed_command_once_and_the_card_turns_ready(host, mk, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    host.put("sleep", 'exec /bin/sleep "$@"')
    host.put("touch", 'exec /usr/bin/touch "$@"')
    host.put("claude", claude(f'if [ -e "$HOME/in" ]; then {IN}; else {OUT}; fi'))
    srv = mk()
    first = json.loads(req(srv, "GET", "/api/cli-agents")[2])["agents"][0]
    assert (first["state"], first["can_login"], first["signing_in"], first["login_command"]) == ("signed_out", True, False, "claude auth login")
    assert post(srv, path="/api/cli-agents/claude/login")[0] == 202
    assert post(srv, path="/api/cli-agents/claude/login")[0] == 409
    assert json.loads(req(srv, "GET", "/api/cli-agents")[2])["agents"][0]["signing_in"] is True
    end = time.time() + 20
    while (row := json.loads(req(srv, "GET", "/api/cli-agents")[2])["agents"][0])["state"] != "ready":
        assert time.time() < end
        time.sleep(0.05)
    assert row["signing_in"] is False and host.calls().count("claude auth login") == 1
    assert post(srv, path="/api/cli-agents/claude/login")[0] == 409  # already signed in: the login is left alone
    assert host.calls().count("claude auth login") == 1


@pytest.mark.parametrize("env", [{}, {"DISPLAY": ":0", "SSH_CONNECTION": "1 2 3 4"}])
def test_without_a_browser_here_the_command_is_shown_instead(host, mk, monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    host.put("claude", claude(OUT))
    srv = mk()
    assert json.loads(req(srv, "GET", "/api/cli-agents")[2])["agents"][0]["can_login"] is False
    assert post(srv, path="/api/cli-agents/claude/login")[0] == 409
    assert "claude auth login" not in host.calls()


def test_the_browser_cannot_pass_a_command_and_the_guards_hold(host, mk, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    host.put("claude", claude(OUT))
    host.put("evil", "true")
    srv = mk()
    for path in ("/api/cli-agents/evil/login", "/api/cli-agents/claude;evil/login", "/api/cli-agents/../login"):
        assert post(srv, path=path)[0] == 404
    for path in ("/api/cli-agents/refresh", "/api/cli-agents/claude/login"):
        assert post(srv, path=path, body=b'{"command": "evil"}')[0] == 400
        assert post(srv, path=path, csrf="x")[0] == 403 and post(srv, path=path, origin="http://evil.test")[0] == 403
        assert req(srv, "GET", path)[0] == 404
    assert not [c for c in host.calls() if c.startswith("evil") or "login" in c]


def test_non_loopback_servers_look_at_nothing(host, mk):
    host.put("claude", claude(IN))
    srv = mk(allow_non_loopback=True)
    assert req(srv, "GET", "/api/cli-agents")[0] == 403
    assert post(srv, path="/api/cli-agents/refresh")[0] == 403 and post(srv, path="/api/cli-agents/claude/login")[0] == 403
    assert host.calls() == []


def test_every_card_can_be_run_and_has_network_hosts(tmp_path):
    from robocoder.agents import make_agent
    from robocoder.runs import RunManager
    assert set(IDS) | {"scripted"} == set(AGENT_BODY_KEYS)
    for name in IDS:
        assert RunManager(tmp_path).validate({"task_id": "arm_reach", "agent": name}).model == MODELS[name][0][0]
        assert MODELS[name][0][0] == ("grok-4.7" if name == "grok" else "default")
        assert hosts_for(make_agent(name, "default"))  # without hosts the jail gives the CLI no network at all
    assert set(IDS) - {"claude", "agy", "grok"} == set(load_all(agents_dir())[0])


def test_a_toml_agent_that_was_removed_or_changed_has_no_card_and_cannot_run(host, mk, monkeypatch, tmp_path):
    own = tmp_path / "agents"
    own.mkdir()
    (own / "codex.toml").write_text('name = "codex"\ndescription = "x"\ndocs_url = "https://x.test"\ncommand = ["other", "{prompt}"]\n')
    monkeypatch.setenv("ROBOCODER_AGENTS_DIR", str(own))
    assert list(rows(cliagents.Detector())) == ["claude", "agy", "grok"]
    srv = mk()
    status, _, data = post(srv, body=json.dumps({"task_id": "cartpole_balance", "agent": "gemini"}).encode())
    assert (status, json.loads(data)) == (400, {"error": "unknown agent"})
    assert os.environ["PATH"]  # nothing else was started
    assert host.calls() == []


def test_a_helper_that_outlives_the_cli_does_not_hold_up_the_answer(host, monkeypatch):
    """The helper has a session of its own, so it survives the kill, and it keeps the CLI's stdout open."""
    monkeypatch.setattr(cliagents, "PROBE_TIMEOUT_S", 0.5)
    host.put("agy", 'case "$*" in --version) echo 1.6.5;; *) /usr/bin/setsid /bin/sleep 8 & exec /bin/sleep 8;; esac')
    t = time.monotonic()
    row = rows(cliagents.Detector())["agy"]
    assert (row["state"], row["version"]) == ("unknown", "1.6.5") and time.monotonic() - t < 5


def test_an_old_claude_on_a_mac_may_have_its_login_in_the_keychain(host, monkeypatch):
    monkeypatch.setattr(cliagents.sys, "platform", "darwin")
    host.put("claude", claude(IN, "2.1.40"))
    assert rows(cliagents.Detector())["claude"]["state"] == "unknown"
