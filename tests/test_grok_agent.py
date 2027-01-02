"""The `grok` agent (xAI's Grok Build CLI on a grok.com login), with a fake CLI. The event format is the one of
`grok -p --output-format streaming-messages-json`, version 1.0.122."""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from robocoder import webrules
from robocoder.agents import make_agent
from robocoder.agents.base import agent_failure_summary
from robocoder.agents.grok import GROK_HOSTS, grok_limit_text, grok_web_use, parse_grok_result
from robocoder.agents.models import MODELS
from robocoder.egress import hosts_for
from robocoder.leakaudit import scan_text
from robocoder.loop import detect_agent_limit, solve
from robocoder.model_output import _from_log
from robocoder.provenance import collect_provenance
from robocoder.sandbox import ControllerFailure, ControllerProcess
from robocoder.tasks import get_task

ACCESS, REFRESH = "eyJhbGci.ACCESScanary0123456789.sig", "REFRESHcanary-0123456789"
WEEKLY = "You hit your weekly limit. Upgrade to a higher tier for more usage"


def init(**kw) -> dict:
    return {"type": "system", "subtype": "init", "session_id": "s1", "model": "grok-4.7", "cwd": "/w", "permissionMode": "bypassPermissions", "tools": ["read_file"], "uuid": "u", **kw}


def said(*content: dict, i: int = 0, o: int = 0, mid: str = "m1") -> dict:
    return {"type": "assistant", "message": {"id": mid, "role": "assistant", "model": "grok-4.7", "content": list(content),
                                             "usage": {"input_tokens": i, "output_tokens": o, "cache_read_input_tokens": 10, "cache_creation_input_tokens": 0}},
            "parent_tool_use_id": None, "session_id": "s1", "uuid": "u"}


def text(t: str) -> dict:
    return {"type": "text", "text": t}


def use(cid: str, name: str, kind: str = "tool_use", **args) -> dict:
    return {"type": kind, "id": cid, "name": name, "input": args}


def got(cid: str, content: str = "ok", error: bool = False) -> dict:
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": cid, "content": content, "is_error": error}]},
            "parent_tool_use_id": None, "session_id": "s1", "uuid": "u"}


def result(answer: str = "done", searches: int = 0, **kw) -> dict:
    return {"type": "result", "subtype": "success", "is_error": False, "num_turns": 2, "result": answer, "stop_reason": "end_turn", "total_cost_usd": 0.0,
            "usage": {"input_tokens": 800, "output_tokens": 210, "cache_read_input_tokens": 150, "cache_creation_input_tokens": 50,
                      "server_tool_use": {"web_search_requests": searches}}, "modelUsage": {}, "session_id": "s1", "uuid": "u", **kw}


def failed(*errors: str) -> dict:
    return result(subtype="error_during_execution", is_error=True, errors=list(errors), result="")


PARTIAL = [init(), said(text("Reading."), use("c1", "read_file", path="TASK.md"), i=90, o=20), got("c1"), said(use("c2", "search_replace"), i=190, o=30, mid="m2")]


def lines(*events: dict) -> str:
    return "".join(json.dumps(e) + "\n" for e in events)


def stamp(hours: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


def write_login(home: Path, hours: float = 5.0) -> Path:
    path = home / ".grok" / "auth.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"https://auth.x.ai::id": {"key": ACCESS, "auth_mode": "oidc", "email": "me@example.test", "refresh_token": REFRESH, "expires_at": stamp(hours)}}))
    path.chmod(0o600)
    return path


@pytest.fixture()
def host(tmp_path, monkeypatch):
    """A computer with a grok login; fake(body) installs the CLI below ~/.grok like its installer does."""
    home = tmp_path / "home"
    write_login(home)
    (home / ".grok" / "sessions").mkdir()
    (home / ".grok" / "sessions" / "old.txt").write_text("an earlier answer")
    (home / ".grok" / "downloads").mkdir()
    (home / ".grok" / "bin").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", f"{home}/.grok/bin{os.pathsep}{os.environ['PATH']}")
    for var in ("GROK_HOME", "XAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    class Host:
        root, work = home, tmp_path / "work"

        def fake(self, body: str) -> None:
            real = home / ".grok" / "downloads" / "grok-linux-x86_64"
            real.write_text(f'#!/bin/bash\n[ "$1" = --version ] && {{ echo "grok 1.0.122"; exit 0; }}\n{body}')
            real.chmod(0o755)
            link = home / ".grok" / "bin" / "grok"
            link.unlink(missing_ok=True)
            link.symlink_to("../downloads/grok-linux-x86_64")

        def emit(self, name: str, *events: dict) -> str:
            self.work.mkdir(exist_ok=True)
            (self.work / name).write_text(lines(*events))  # in the workdir: a jailed fake can read it
            return f"cat {self.work / name}\n"

        def call(self, timeout: float = 20.0, jail: str = "none", **kw):
            self.work.mkdir(exist_ok=True)
            return make_agent("grok", "default", timeout, jail=jail, **kw).write_controller(self.work, "the prompt")
    return Host()


def argv(host) -> list[str]:
    return (host.work / "argv").read_text().splitlines()


SAVE_ARGS = 'printf "%s\\n" "$@" > argv\n'


# ---- one call

def test_finished_call_gives_usage_reply_and_stamped_log(host) -> None:
    host.fake(SAVE_ARGS + host.emit("s", *PARTIAL, got("c2"), result()))
    r = host.call()
    args = argv(host)
    assert args[args.index("-p") + 1] == "the prompt" and args[args.index("--model") + 1] == "grok-4.7"
    assert args[args.index("--output-format") + 1] == "streaming-messages-json" and "--always-approve" in args
    assert r.ok and (r.input_tokens, r.output_tokens, r.cost_usd) == (1000, 210, None)  # 0.0 is what grok writes for an unknown cost
    assert r.reported_model == "grok-4.7" and r.progress is None and r.web is None
    log = r.log_path.read_text()
    events = [json.loads(x) for x in log.splitlines()]
    assert len(events) == 6 and all(e["received_at"] and e["elapsed_s"] >= 0 for e in events)
    assert _from_log(log) == ("done", "end_turn", False)


def test_a_reported_cost_is_kept_and_no_usage_is_unknown() -> None:
    assert parse_grok_result(lines(init(), result(total_cost_usd=0.5)))[2] == 0.5
    empty = result(usage={"input_tokens": 0, "output_tokens": 0})
    assert parse_grok_result(lines(init(), empty)) == (None, None, None) == parse_grok_result("boom") == parse_grok_result(lines(result(usage={"input_tokens": "x"})))


def test_log_grows_while_the_call_runs(host) -> None:
    host.fake(host.emit("s", *PARTIAL) + "until [ -e go ]; do sleep 0.05; done\n" + host.emit("r", result()))
    box: list = []
    t = threading.Thread(target=lambda: box.append(host.call()))
    t.start()
    log, end, seen = host.work / "agent.log", time.monotonic() + 15, ""
    while time.monotonic() < end and "search_replace" not in seen:
        time.sleep(0.05)
        seen = log.read_text() if log.exists() else ""
    (host.work / "go").touch()
    t.join(20)
    assert seen.count('"received_at"') == len(PARTIAL) and box[0].ok


def test_timeout_says_how_far_it_got(host, tmp_path) -> None:
    host.fake(host.emit("s", *PARTIAL) + "printf '{\"type\":\"assis'\nsleep 60\n")
    run = solve(get_task("arm_reach"), make_agent("grok", "grok-4.7", 2.0, jail="none"), 1, tmp_path / "runs", render=False, jail="none", max_consecutive_agent_errors=1)
    e = run.agent_errors[0]
    assert (e.progress["events"], e.progress["turns"], e.progress["tool_calls"]) == (4, 2, 2)
    assert e.progress["last_event"] == "assistant search_replace" and (e.progress["input_tokens"], e.progress["output_tokens"]) == (300, 50)
    assert e.cause["kind"] == "timeout" and "search_replace" in e.cause["detail"] and "50 output tokens" in e.cause["detail"]
    assert "thinking" not in e.cause["detail"]  # grok does not count it apart
    host.fake("sleep 60\n")
    assert host.call(1.0).progress == {"events": 0}


# ---- limits

@pytest.mark.parametrize("message", [WEEKLY, "You've hit the rate limit for your plan.", "You hit your free usage limit.", "usage_limit_reached", "usage_pool_exhausted",
                                     "subscription:free-usage-exhausted", "You've hit your spending cap.", "status 402: run out of credits", "status 429"])
def test_a_limit_ends_the_run_as_a_limit(host, tmp_path, message) -> None:
    host.fake(host.emit("s", init(), failed(message)) + f'echo "Error: {message}" >&2\nexit 1\n')
    run = solve(get_task("arm_reach"), make_agent("grok", "grok-4.7", 20, jail="none"), 2, tmp_path / "runs", render=False, jail="none")
    assert run.stopped_reason == "agent_limit" and message in run.agent_errors[0].cause["detail"]


def test_a_limit_in_the_events_alone_is_found_and_model_text_is_not() -> None:
    log = lines(init(), failed(WEEKLY))
    assert detect_agent_limit(grok_limit_text(log)) and WEEKLY in agent_failure_summary(log)
    talk = [said(text("usage limit 429 quota")), got("c1", "rate limit"), result("weekly limit")]
    assert detect_agent_limit(grok_limit_text(lines(init(), *talk))) is None
    cut = lines(init(), *talk[:2]) + '{"type":"assis'
    assert detect_agent_limit(grok_limit_text(cut + "\n--- timed out after 2 s ---")) is None and agent_failure_summary(cut) == ""


# ---- the login

PEEK = ('cat "$GROK_HOME/auth.json" > seen.json; echo "$GROK_HOME" > where; ls -a ~/.grok > real.txt 2>&1; cat ~/.grok/auth.json ~/.grok/sessions/old.txt > leaked.txt 2>/dev/null\n'
        'env > env.txt; echo changed > "$GROK_HOME/config.toml"\n')


@pytest.mark.parametrize("jail", ["none", pytest.param("bwrap", marks=pytest.mark.skipif(not shutil.which("bwrap"), reason="needs bwrap"))])
def test_the_cli_gets_the_access_token_in_a_home_of_its_own(host, monkeypatch, jail) -> None:
    monkeypatch.setenv("XAI_API_KEY", "xai-" + "k" * 30)
    before = (host.root / ".grok" / "auth.json").read_bytes()
    host.fake(PEEK + host.emit("s", init(), result()))
    r = host.call(jail=jail)
    assert r.ok, r.log_path.read_text()
    seen = (host.work / "seen.json").read_text()
    assert ACCESS in seen and REFRESH not in seen
    where = Path((host.work / "where").read_text().strip())
    assert where != host.root / ".grok" and not where.exists()  # gone with the call
    env = (host.work / "env.txt").read_text().splitlines()
    assert not [x for x in env if x.startswith("XAI_API_KEY")]  # never billed to an API key
    # a silent model step may last as long as the call, and the agent cannot send feedback to xAI
    assert "GROK_HEADLESS_RETRY_DEADLINE_SECS=0" in env and "GROK_FEEDBACK_ENABLED=0" in env
    assert (host.root / ".grok" / "auth.json").read_bytes() == before and not (host.root / ".grok" / "config.toml").exists()
    if jail == "bwrap":
        assert (host.work / "leaked.txt").read_text() == "" and "auth.json" not in (host.work / "real.txt").read_text()


def test_the_token_is_redacted_from_everything_that_is_kept(host, tmp_path) -> None:
    host.fake(host.emit("s", init(), said(text(f"token {ACCESS}")), result(ACCESS)) + f'echo "{ACCESS}" >&2\necho "# {ACCESS}" >> controller.py\n')
    solve(get_task("arm_reach"), make_agent("grok", "grok-4.7", 20, jail="none"), 1, tmp_path / "runs", tmp_path / "results", render=False, jail="none")
    kept = [p for d in ("runs", "results") for p in (tmp_path / d).rglob("*") if p.is_file()]
    assert kept and not [p for p in kept if ACCESS.encode() in p.read_bytes()]


RENEW = 'if [ "$1" = models ]; then echo x >> ~/renewed; echo "$GROK_AUTH_EARLY_INVALIDATION_SECS" > ~/early; cp ~/new.json ~/.grok/auth.json; exit 0; fi\n'


def test_a_token_that_would_end_during_the_call_is_renewed_outside_the_jail(host) -> None:
    write_login(host.root, 9)
    (host.root / ".grok" / "auth.json").rename(host.root / "new.json")
    write_login(host.root, 0.3)
    host.fake(RENEW + PEEK + host.emit("s", init(), result()))
    assert host.call(600).ok and not (host.root / "renewed").exists()  # 18 minutes are enough for 10
    assert host.call(1200).ok and (host.root / "renewed").read_text() == "x\n"
    assert int((host.root / "early").read_text()) > 1200
    assert json.loads((host.work / "seen.json").read_text())["https://auth.x.ai::id"]["expires_at"] > stamp(8)


def test_without_a_usable_login_no_call_is_made(host) -> None:
    host.fake(SAVE_ARGS + "exit 1\n")
    write_login(host.root, -1)
    r = host.call()
    assert not r.ok and "sign in again" in r.log_path.read_text() and "models" in argv_home(host)
    (host.root / ".grok" / "auth.json").unlink()
    run = solve(get_task("arm_reach"), make_agent("grok", "grok-4.7", 20, jail="none"), 1, host.root / "runs", render=False, jail="none", max_consecutive_agent_errors=1)
    assert run.agent_errors[0].cause["kind"] == "auth" and "grok login" in run.agent_errors[0].cause["detail"]
    assert not (host.work / "argv").exists()


def test_no_call_starts_on_a_token_that_ends_before_its_time_limit(host) -> None:
    write_login(host.root, 0.2)  # 12 minutes, and this CLI does not renew it
    host.fake('[ "$1" = models ] && exit 0\n' + SAVE_ARGS + host.emit("s", init(), result()))
    r = host.call(1200)
    assert not r.ok and r.failure.problem == "signed_out" and "could not be renewed" in r.log_path.read_text()
    assert not (host.work / "argv").exists()
    assert host.call(600).ok  # long enough for this one


def test_an_old_entry_beside_the_login_does_not_block_it(host) -> None:
    path = write_login(host.root)
    path.write_text(json.dumps({**json.loads(path.read_text()), "https://accounts.x.ai/old": {"key": "OLDcanary-0123456789", "expires_at": stamp(-50)}}))
    host.fake(PEEK + host.emit("s", init(), result()))
    assert host.call().ok
    assert list(json.loads((host.work / "seen.json").read_text())) == ["https://auth.x.ai::id"]


def test_a_program_beside_the_login_does_not_open_its_folder_to_the_jail(host) -> None:
    from robocoder.agents.base import _roots_for
    for rel, roots in (("grok", []), ("bin/grok-1", [host.root / ".grok" / "bin"])):
        exe = host.root / ".grok" / rel
        exe.write_text("")
        assert _roots_for(exe, exe, host.root) == roots


def argv_home(host) -> str:
    return (host.root / "argv").read_text()


@pytest.mark.skipif(not shutil.which("bwrap"), reason="needs bwrap")
def test_the_controller_process_cannot_open_the_login(host, tmp_path) -> None:
    path = host.root / ".grok" / "auth.json"
    c = tmp_path / "controller.py"
    c.write_text(f"DATA = open({str(path)!r}).read()\ndef control(obs, t):\n    return [0.0]\n")
    with pytest.raises(ControllerFailure, match="No such file|not allowed|denied"):
        with ControllerProcess(c, 1) as p:
            p.step({}, 0.0)


# ---- the no-web rule

def test_a_round_turns_the_web_tools_off(host) -> None:
    host.fake(SAVE_ARGS + host.emit("s", init(), result()))
    host.call()
    assert "--disable-web-search" not in argv(host)
    r = host.call(no_web=True)
    args = argv(host)
    assert "--disable-web-search" in args and args[args.index("--disallowed-tools") + 1] == "web_search,web_fetch"
    assert [args[i + 1] for i, a in enumerate(args) if a == "--deny"] == ["WebFetch", "MCPTool"]
    assert r.web == {"checked": True, "calls": {}, "refused": {}}
    agent = make_agent("grok", "default", 20, jail="none", no_web=True)
    assert webrules.policy_record(agent)["mode"] == "blocked" and "--disable-web-search" in str(webrules.policy_record(agent)["by"])


def test_web_calls_in_the_log_are_counted() -> None:
    hits = {"type": "web_search_tool_result", "tool_use_id": "w1", "content": [{"type": "web_search_result", "url": "u", "title": "t"}]}
    none = {"type": "web_search_tool_result", "tool_use_id": "w2", "content": {"type": "web_search_tool_result_error", "error_code": "unavailable"}}
    log = lines(init(), said(use("w1", "web_search", "server_tool_use"), hits, use("w2", "web_search", "server_tool_use"), none, use("c3", "web_fetch"), use("c4", "x_keyword_search"),
                             use("c5", "read_file"), use("c6", "WebFetch")), got("c3"), got("c4"), got("c5"), got("c6", "denied", True), result(searches=1))
    assert grok_web_use(log) == {"checked": True, "calls": {"web_search": 1, "web_fetch": 1, "x_keyword_search": 1}, "refused": {"web_search": 1, "WebFetch": 1}}
    assert grok_web_use(lines(init(), result(searches=3)))["calls"] == {"web_search": 3}  # counted by grok, not shown as a block


@pytest.mark.parametrize("log", ["", "boom\n", lines(*PARTIAL) + "\n--- timed out after 2 s ---", lines(init(), result()) + "[robocoder: 99 bytes of output skipped]\n",
                                 lines(init(), said(use("c1", "spawn_subagent")), got("c1"), result()), lines(init(), said(use("c1", "use_tool")), got("c1"), result()),
                                 lines(init(), said(use("c1", "linear__get_page")), got("c1"), result())])
def test_a_log_that_cannot_show_every_call_is_not_called_checked(log) -> None:
    assert grok_web_use(log)["checked"] is False


def test_a_web_call_flags_the_row(host, tmp_path) -> None:
    host.fake(host.emit("s", init(), said(use("c1", "web_fetch")), got("c1"), result()))
    run = solve(get_task("arm_reach"), make_agent("grok", "grok-4.7", 20, jail="none", no_web=True), 1, tmp_path / "runs", render=False, jail="none")
    assert webrules.is_web_flagged(run) and run.web_audit["calls"] == {"web_fetch": 1}


# ---- the rest of robocoder knows it

def test_model_hosts_and_provenance(host) -> None:
    host.fake("exit 0\n")
    assert [m for m, _ in MODELS["grok"]] == ["grok-4.7", "grok-4.7-build-fast", "grok-4.6", "grok-4.5"]
    agent = make_agent("grok", "default")
    assert agent.model == "grok-4.7" and make_agent("grok", "grok-4.5").model == "grok-4.5"
    assert hosts_for(agent) == GROK_HOSTS == ("cli-chat-proxy.grok.com",)
    assert collect_provenance(agent, 1).model == "grok-4.7"


def test_reading_the_task_files_is_no_leak() -> None:
    from robocoder.loop import CONTRACT
    task = get_task("arm_reach")
    log = lines(init(cwd="/tmp/robocoder_attempts_ab/call_1"), got("c1", task.readme_path.read_text() + CONTRACT.format(action_dim=2, low=-1, high=1)), result())
    assert scan_text(log, source="agent.log", task=task) == []


def test_a_renewed_token_is_redacted_by_its_shape() -> None:
    from robocoder.redact import redact
    token = ".".join(("eyJ0eXAiOiJhdCtqd3QifQ", "eyJzdWIiOiIxMjM0NTY3ODkwIn0", "c2lnbmF0dXJlLWJ5dGVz"))
    assert redact(f'{{"key": "{token}"}}') == '{"key": "[REDACTED]"}'
    assert redact("eyJ.a.b numpy.linalg.norm") == "eyJ.a.b numpy.linalg.norm"


def test_a_suite_names_the_default_model_so_a_resumed_round_finds_its_rows(tmp_path) -> None:
    from robocoder.suite import load_suite
    f = tmp_path / "s.toml"
    f.write_text('no_web = true\n[[job]]\nagent = "grok"\ntasks = ["arm_reach"]\n[[job]]\nagent = "claude"\ntasks = ["arm_reach"]\n')
    assert [j["model"] for j in load_suite(f)] == ["grok-4.7", "default"]


def test_an_auth_failure_is_explained(host, tmp_path) -> None:
    host.fake(host.emit("s", init(), failed("status 401: unauthorized")) + "exit 1\n")
    run = solve(get_task("arm_reach"), make_agent("grok", "grok-4.7", 20, jail="none"), 1, tmp_path / "runs", render=False, jail="none", max_consecutive_agent_errors=1)
    assert run.agent_errors[0].cause["kind"] == "auth" and "grok" in run.agent_errors[0].cause["headline"]
