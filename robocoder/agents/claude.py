from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from robocoder.egress import hosts_for
from robocoder.webrules import CLAUDE_WEB_TOOLS, web_use
from robocoder.agents.base import (
    LIMIT_WINDOW_CHARS, NON_JSON_SCAN_CHARS, AgentCallResult, model_from_output, result_documents, run_cli_ex, split_agent_log,
)

USAGE_INPUT_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
API_ERROR_KEYS = ("api_error_status", "api_error_type", "api_error")


def parse_result(stdout: str) -> tuple[int | None, int | None, float | None]:
    """Extracts (input_tokens, output_tokens, cost_usd) from `claude -p --output-format json` output."""
    try:
        result = json.loads(stdout.split("\n--- stderr ---")[0])
        usage = result["usage"]
        inputs = sum(int(usage.get(k) or 0) for k in USAGE_INPUT_KEYS)
        cost = result.get("total_cost_usd")
        return inputs, int(usage.get("output_tokens") or 0), float(cost) if cost is not None else None
    except (ValueError, KeyError, TypeError, AttributeError):
        return None, None, None


def claude_limit_text(log: str) -> str:
    """The part of a claude log that may be scanned for limit signatures: error results, stderr, robocoder markers.

    The result text of a non-error result is the model's own prose and is never scanned. Non-JSON stdout means
    the CLI died before emitting a result, so its tail is an error message and is scanned, except after a timeout,
    where partial stdout is ambiguous prose (only stderr and robocoder markers count)."""
    stdout, stderr, markers, timed_out = split_agent_log(log)
    docs = result_documents(stdout)
    parts: list[str] = []
    if docs is None:
        if not timed_out:
            parts.append(stdout[-NON_JSON_SCAN_CHARS:])
    else:
        for doc in docs:
            if doc.get("is_error"):
                parts.append(str(doc.get("result", "")))
                # codes such as "usage_limit_reached": spaces instead of "_" so the word-bounded limit patterns match
                parts += [str(doc[k]).replace("_", " ") for k in API_ERROR_KEYS if doc.get(k)]
            if doc.get("error"):
                parts.append(json.dumps(doc["error"]) if isinstance(doc["error"], (dict, list)) else str(doc["error"]))
    parts += [stderr] + markers
    return "\n".join(parts)[-LIMIT_WINDOW_CHARS:]


def claude_web_use(log: str) -> dict:
    """Web tool calls in the output of `claude -p --output-format json`. Searches are counted per model in modelUsage, because
    a search runs in a request of its own; a refused call is in permission_denials. Without a result (a timeout) nothing is known."""
    docs = [d for d in result_documents(split_agent_log(log)[0]) or [] if isinstance(d.get("usage"), dict)]
    calls, refused = dict.fromkeys(CLAUDE_WEB_TOOLS, 0), dict.fromkeys(CLAUDE_WEB_TOOLS, 0)

    def num(d: object, key: str) -> int:
        v = d.get(key) if isinstance(d, dict) else None
        return v if isinstance(v, int) else 0

    for doc in docs:
        server, models, denials = doc["usage"].get("server_tool_use"), doc.get("modelUsage"), doc.get("permission_denials")
        searches = sum(num(m, "webSearchRequests") for m in models.values()) if isinstance(models, dict) else 0
        calls["WebSearch"] += max(searches, num(server, "web_search_requests"))
        calls["WebFetch"] += num(server, "web_fetch_requests")
        for d in denials if isinstance(denials, list) else ():
            if isinstance(d, dict) and d.get("tool_name") in CLAUDE_WEB_TOOLS:
                refused[d["tool_name"]] += 1
    return web_use(calls, refused, bool(docs))


def claude_binds() -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    home = Path.home()
    ro = (home / ".local" / "share" / "claude",)
    if sys.platform == "darwin":
        ro += (Path("/Library/Application Support/ClaudeCode"),)  # settings managed by an organization
    rw = (home / ".claude", home / ".claude.json", home / ".config" / "claude")
    return ro, rw


# Extra environment the claude CLI may read (OAuth token, API key, base URL, model overrides).
CLAUDE_ENV_ALLOW: tuple[str, ...] = (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR",
)


CLAUDE_MAC_SERVICES = ("keychain",)  # on a Mac the login is in the keychain, not in ~/.claude


@dataclass
class ClaudeAgent:
    model: str = "default"
    timeout: float = 600.0
    name: str = "claude"
    jail: str = "auto"
    egress: str = "allowlist"  # or "off" (--egress off)
    no_web: bool = False  # robocoder.webrules
    env_allow: ClassVar[tuple[str, ...]] = CLAUDE_ENV_ALLOW

    def limit_text(self, log: str) -> str:
        return claude_limit_text(log)

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        cmd = [
            "claude", "-p", prompt,
            "--permission-mode", "acceptEdits",
            "--allowedTools", "Read,Edit,Write,Glob,Grep",
            "--max-turns", "30",
            "--output-format", "json",
        ]
        if self.no_web:
            cmd += ["--disallowedTools", ",".join(CLAUDE_WEB_TOOLS)]
        if self.model != "default":
            cmd += ["--model", self.model]
        ro_binds, rw_binds = claude_binds()
        run = run_cli_ex(cmd, workdir, self.timeout, jail=self.jail, ro_binds=ro_binds, rw_binds=rw_binds,
                         egress_hosts=hosts_for(self), env_allow=CLAUDE_ENV_ALLOW, mac_services=CLAUDE_MAC_SERVICES)
        log_path = workdir / "agent.log"
        log_path.write_text(run.output)
        return AgentCallResult(run.ok, run.seconds, log_path, *parse_result(run.output), reported_model=model_from_output(run.output),
                               failure=run.failure, web=claude_web_use(run.output) if self.no_web else None)
