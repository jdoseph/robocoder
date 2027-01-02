"""The `grok` agent: xAI's Grok Build CLI on the user's grok.com login, without an API key.

Event format: `grok -p --output-format streaming-messages-json` (~/.grok/docs/user-guide/14-headless-mode.md, 1.0.122): a `system`
init line, whole `assistant` and `user` messages as they come, and a `result` line.

Login: ~/.grok/auth.json holds an access token of 6 hours and a refresh token. If the CLI renewed them in the
jail and could not save the new ones, the user could be signed out. So each call gets a GROK_HOME of its own with the access token
only, and a token that would end during the call is renewed before it, by the CLI itself, outside the jail. ~/.grok is not in the jail."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, ClassVar

from robocoder.agents.base import (
    LIMIT_WINDOW_CHARS, NON_JSON_SCAN_CHARS, STDERR_MARK, AgentCallResult, AgentFailure, filtered_env, is_message_event, model_from_output,
    result_documents, run_cli_ex, split_agent_log,
)
from robocoder.agents.claude import USAGE_INPUT_KEYS
from robocoder.agents.stream import SKIPPED, StreamLog, write_log
from robocoder.egress import DEFAULT_HOSTS, hosts_for
from robocoder.webrules import GROK_NO_WEB_ARGS, GROK_WEB_TOOLS, web_use

GROK_HOSTS = DEFAULT_HOSTS["grok"]
GROK_ENV_ALLOW: tuple[str, ...] = ("GROK_HOME",)  # not XAI_API_KEY: without a login the CLI would bill the API account
GROK_MAC_SERVICES = ("trustd",)
# No updates, telemetry or feedback from a run, and no helpers whose tool calls the log would not show. The CLI would also give up
# after 300 s without output from the model; here only the time limit of the call counts.
GROK_ENV = {"GROK_DISABLE_AUTOUPDATER": "1", "DISABLE_TELEMETRY": "1", "GROK_FEEDBACK_ENABLED": "0", "GROK_HEADLESS_RETRY_DEADLINE_SECS": "0", "GROK_MEMORY": "0", "GROK_SUBAGENTS": "0", "GROK_WORKFLOWS": "0"}
RENEW_SPARE_S = 300  # a token must outlast the time limit of the call by this much
RENEW_TIMEOUT_S = 60.0
_HIDDEN_CALLS = ("spawn_subagent", "task", "use_tool", "workflow")  # what these do is not in the events


def login_file() -> Path:
    return Path(os.environ.get("GROK_HOME") or Path.home() / ".grok") / "auth.json"


def _read_login() -> dict[str, dict[str, Any]]:
    try:
        doc = json.loads(login_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in doc.items() if isinstance(v, dict) and v.get("key")} if isinstance(doc, dict) else {}


def _lasting(login: dict[str, dict[str, Any]], need: float) -> dict[str, dict[str, Any]]:
    """The entries whose token is valid for `need` more seconds; one that gives no end counts. An old entry can lie beside the login."""
    kept = {}
    for name, entry in login.items():
        try:
            end = datetime.fromisoformat(str(entry.get("expires_at")))
        except ValueError:
            kept[name] = entry
            continue
        if (end if end.tzinfo else end.replace(tzinfo=timezone.utc)) - datetime.now(timezone.utc) >= timedelta(seconds=need):
            kept[name] = entry
    return kept


def _renew(need: float) -> None:
    """Has the CLI renew its token in the real ~/.grok, with its own locking. `grok models` calls no model."""
    env = {**filtered_env(GROK_ENV_ALLOW, Path.home()), **GROK_ENV, "GROK_AUTH_EARLY_INVALIDATION_SECS": str(int(need))}
    try:
        subprocess.run(["grok", "models"], env=env, cwd=Path.home(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=RENEW_TIMEOUT_S, start_new_session=True)
    except (OSError, subprocess.TimeoutExpired):
        pass


def login_for_call(timeout: float) -> tuple[dict[str, dict[str, Any]], str]:
    """(the login without its refresh token, "") or ({}, why there is none)."""
    login = _read_login()
    usable = _lasting(login, timeout + RENEW_SPARE_S)
    if login and not usable:
        _renew(timeout + 2 * RENEW_SPARE_S)
        login = _read_login()
        usable = _lasting(login, timeout)
    if not login:
        return {}, "grok is not logged in. Run `grok login` in a terminal."
    if not usable:
        return {}, "The login of grok has expired, or ends before the time limit of the call, and could not be renewed. Run `grok login` in a terminal to sign in again."
    return {k: {f: v for f, v in entry.items() if f != "refresh_token"} for k, entry in usable.items()}, ""


def parse_grok_result(log: str) -> tuple[int | None, int | None, float | None]:
    """(input_tokens, output_tokens, cost_usd) from the result event. Grok writes zeros for what it does not know."""
    for doc in reversed(result_documents(split_agent_log(log)[0]) or []):
        usage = doc.get("usage")
        if doc.get("type") != "result" or not isinstance(usage, dict):
            continue
        try:
            inputs, output = sum(int(usage.get(k) or 0) for k in USAGE_INPUT_KEYS), int(usage.get("output_tokens") or 0)
            return (inputs, output, float(doc.get("total_cost_usd") or 0) or None) if inputs or output else (None, None, None)
        except (TypeError, ValueError):
            break
    return None, None, None


def grok_limit_text(log: str) -> str:
    """The part of a grok log that may be scanned for limit signatures: failed results, error objects, lines that are no events,
    stderr and robocoder markers. Model and tool text is never scanned, nor is stdout that is not JSON after a timeout."""
    stdout, stderr, markers, timed_out = split_agent_log(log)
    docs = result_documents(stdout)
    parts: list[str] = []
    if not timed_out:
        parts += [stdout[-NON_JSON_SCAN_CHARS:]] if docs is None else [x[-NON_JSON_SCAN_CHARS:] for x in stdout.splitlines() if x.strip() and not x.lstrip().startswith("{")]
    for doc in docs or ():
        if doc.get("type") == "error" or doc.get("type") == "result" and doc.get("is_error"):
            parts += [v if isinstance(v, str) else json.dumps(v) for v in (doc.get(k) for k in ("errors", "error", "message")) if v]
    # "usage_limit_reached": spaces, so that the word-bounded patterns match
    return "\n".join([*parts, stderr, *markers]).replace("_", " ")[-LIMIT_WINDOW_CHARS:]


def _events(log: str) -> list[dict[str, Any]]:
    events = []
    for line in split_agent_log(log)[0].splitlines():
        try:
            doc = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if is_message_event(doc):
            events.append(doc)
    return events


def _blocks(event: dict[str, Any]) -> list[dict[str, Any]]:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _tool_names(event: dict[str, Any]) -> list[str]:
    return [str(b.get("name")) for b in _blocks(event) if b.get("type") in ("tool_use", "server_tool_use")]


def grok_progress(log: str) -> dict[str, Any]:
    """Like stream.stream_progress. Grok does not count thinking apart in each message, so there is no such number."""
    events = _events(log)
    if not events:
        return {"events": 0}
    last, replies = events[-1], [e for e in events if e["type"] == "assistant"]
    usage = {str(e["message"].get("id")): e["message"].get("usage") for e in replies if isinstance(e.get("message"), dict)}

    def tokens(*keys: str) -> int:
        return sum(v for u in usage.values() if isinstance(u, dict) for k in keys if isinstance(v := u.get(k), int))

    label = re.sub(r"[^\x20-\x7e]", "?", " ".join([last["type"], *_tool_names(last)]))[:80]
    return {"events": len(events), "last_event": label, "last_event_at": last.get("received_at"), "last_event_s": last.get("elapsed_s"),
            "turns": len(usage), "tool_calls": sum(len(_tool_names(e)) for e in replies),
            "input_tokens": tokens(*USAGE_INPUT_KEYS), "output_tokens": tokens("output_tokens")}


def grok_web_use(log: str) -> dict[str, Any]:
    """Web tool calls in the events of a call. One that ended in an error gave the agent nothing and counts as refused. A search
    that xAI runs is shown with its message, so a call without a result event is not checked: the message it was cut in is missing."""
    events = _events(log)
    names: dict[str, str] = {}
    hidden, errors, counted = False, set(), 0
    for n, event in enumerate(events):
        for m, block in enumerate(_blocks(event)):
            kind, name = block.get("type"), str(block.get("name"))
            if kind in ("tool_use", "server_tool_use"):
                hidden = hidden or name in _HIDDEN_CALLS or "__" in name  # server__tool: an MCP tool
                if re.fullmatch(GROK_WEB_TOOLS, name):
                    names[str(block.get("id") or (n, m))] = name[:80]
            elif block.get("is_error") or isinstance(block.get("content"), dict) and "error" in str(block["content"].get("type")):
                errors.add(str(block.get("tool_use_id")))
        usage = event.get("usage") if event["type"] == "result" else None
        server = usage.get("server_tool_use") if isinstance(usage, dict) else None
        count = server.get("web_search_requests") if isinstance(server, dict) else None
        counted = max(counted, count) if isinstance(count, int) else counted
    calls: dict[str, int] = {}
    refused: dict[str, int] = {}
    for cid, name in names.items():
        into = refused if cid in errors else calls
        into[name] = into.get(name, 0) + 1
    if counted > calls.get("web_search", 0):
        calls["web_search"] = counted
    done = any(e["type"] == "result" for e in events)
    return web_use(calls, refused, done and not hidden and not SKIPPED.search(split_agent_log(log)[0]))


@dataclass
class GrokAgent:
    model: str = "grok-4.7"
    timeout: float = 600.0
    name: str = "grok"
    jail: str = "auto"
    egress: str = "allowlist"  # or "off" (--egress off)
    no_web: bool = False  # robocoder.webrules
    env_allow: ClassVar[tuple[str, ...]] = GROK_ENV_ALLOW
    limit_patterns: ClassVar[tuple[str, ...]] = (r"usage[ -](?:pool |balance )?exhausted", r"spending[ -](?:limit|cap)", r"out of credits")

    @property
    def secrets(self) -> tuple[str, ...]:
        """To redact them from what a run keeps. A token renewed later in the run has the shape that redact() knows."""
        return tuple(str(e[k]) for e in _read_login().values() for k in ("key", "refresh_token") if len(str(e.get(k) or "")) >= 8)

    def limit_text(self, log: str) -> str:
        return grok_limit_text(log)

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        log_path = workdir / "agent.log"
        log_path.unlink(missing_ok=True)
        login, problem = login_for_call(self.timeout)
        if problem:
            write_log(log_path, f"{STDERR_MARK}\n{problem}")
            return AgentCallResult(False, 0.0, log_path, failure=AgentFailure("signed_out"), web=web_use({}, {}) if self.no_web else None)
        # Headless grok refuses every tool call that needs approval; the jail is what contains its tools.
        cmd = ["grok", "-p", prompt, "--model", self.model, "--cwd", str(workdir), "--always-approve", "--no-subagents", "--no-plan", "--no-memory",
               "--output-format", "streaming-messages-json", *(GROK_NO_WEB_ARGS if self.no_web else ())]
        stream = StreamLog(log_path, (*self.secrets, *(str(e["key"]) for e in login.values())))
        try:
            with tempfile.TemporaryDirectory(prefix="robocoder-grok-", dir="/tmp", ignore_cleanup_errors=True) as tmp:  # 0700, and short: the CLI can put a unix socket there
                home = Path(tmp).resolve()
                with open(os.open(home / "auth.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
                    json.dump(login, f)
                run = run_cli_ex(cmd, workdir, self.timeout, jail=self.jail, rw_binds=(home,), egress_hosts=hosts_for(self), env_allow=GROK_ENV_ALLOW,
                                 env_set={**GROK_ENV, "GROK_HOME": str(home)}, mac_services=GROK_MAC_SERVICES, stream=stream)
        finally:
            stream.close()
        write_log(log_path, run.output)
        late = run.failure is not None and run.failure.problem == "timeout"
        return AgentCallResult(run.ok, run.seconds, log_path, *parse_grok_result(run.output), reported_model=model_from_output(run.output),
                               failure=run.failure, progress=grok_progress(run.output) if late else None, web=grok_web_use(run.output) if self.no_web else None)
