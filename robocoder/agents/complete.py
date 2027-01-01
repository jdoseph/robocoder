"""One text completion from an existing agent adapter, with no tools (TASKGEN TG5).

The user text is untrusted, and the CLIs have their login state mounted, so nothing here runs in coding mode: the CLI is
asked for text only, in an empty temporary workdir, under the agent's own `jail` and `egress` settings (by default bwrap, or
sandbox-exec on macOS, refused when missing, and the adapter's host allowlist)."""
from __future__ import annotations

import copy
import os
import re
import tempfile
from pathlib import Path
from typing import Callable

from robocoder.agents.agy import AGY_ENV_ALLOW, AGY_MAC_SERVICES, AgyAgent, agy_binds
from robocoder.agents.base import _env_allowed, agent_failure_summary, result_documents, run_cli_ex, split_agent_log
from robocoder.agents.claude import CLAUDE_ENV_ALLOW, CLAUDE_MAC_SERVICES, ClaudeAgent, claude_binds
from robocoder.agents.http_llm import HttpLlmAgent
from robocoder.egress import hosts_for
from robocoder.redact import redact
from robocoder.sandbox import resolve_jail_mode
from robocoder.specdraft import DraftError

# Of the variables an adapter passes to its CLI, only these are settings; any other value is treated as a credential.
_SETTING_NAME = re.compile(r"MODEL|URL|DIR|_USE_")
MIN_SECRET_CHARS = 8  # shorter values (flags such as AGY_X=1) would redact ordinary text


def _claude_reply(doc: dict) -> object:
    return doc.get("result") if doc.get("type") == "result" and not doc.get("is_error") else None


def _agy_reply(doc: dict) -> object:
    return doc.get("response") if str(doc.get("status", "")).upper() == "SUCCESS" else None


def _run(agent: ClaudeAgent | AgyAgent, cmd: list[str], stdin_text: str | None, timeout: float,
         binds: tuple[tuple[Path, ...], tuple[Path, ...]], env_allow: tuple[str, ...], reply_of: Callable[[dict], object]) -> str:
    if agent.model != "default":
        cmd += ["--model", agent.model]
    secrets = [v for k, v in os.environ.items()
               if len(v) >= MIN_SECRET_CHARS and not _SETTING_NAME.search(k) and _env_allowed(k, env_allow)]
    with tempfile.TemporaryDirectory(prefix="robocoder-complete-") as workdir:
        run = run_cli_ex(cmd, Path(workdir), timeout, jail=agent.jail, ro_binds=binds[0], rw_binds=binds[1],
                         stdin_text=stdin_text, env_allow=env_allow, egress_hosts=hosts_for(agent),
                         mac_services=CLAUDE_MAC_SERVICES if isinstance(agent, ClaudeAgent) else AGY_MAC_SERVICES)
    log = redact(run.output, secrets)
    if run.ok:
        for doc in reversed(result_documents(split_agent_log(log)[0]) or []):
            reply = reply_of(doc)
            if isinstance(reply, str) and reply.strip():
                return reply
    raise RuntimeError(f"{agent.name} gave no text reply: {agent_failure_summary(log) or 'no usable result in its output'}")


def complete_text(agent: object, system: str, user: str, timeout: float = 60.0) -> str:
    """The agent's plain-text reply. DraftError: no text-only mode, or unsendable text. RuntimeError (redacted): the call failed."""
    try:
        bad = b"\0" in (system + user).encode()
    except UnicodeEncodeError:  # lone surrogate, possible in JSON input
        bad = True
    if bad:
        raise DraftError("the prompt contains characters that cannot be sent (NUL or a lone surrogate)")
    if isinstance(agent, HttpLlmAgent):
        agent = copy.copy(agent)  # same key and transport; only this call gets the timeout
        agent._timeout = timeout
        return redact(agent.complete(system, user), agent.secrets)
    if isinstance(agent, ClaudeAgent):
        # --allowedTools "" only pre-approves nothing; --tools "" and --strict-mcp-config are what remove the tools.
        # The user text goes through stdin: as an argument, text starting with "-" would be read as a flag.
        cmd = ["claude", "-p", "--system-prompt", system, "--max-turns", "1", "--allowedTools", "", "--tools", "",
               "--strict-mcp-config", "--output-format", "json"]
        return _run(agent, cmd, user, timeout, claude_binds(), CLAUDE_ENV_ALLOW, _claude_reply)
    if isinstance(agent, AgyAgent):
        # Headless agy denies every tool call that is not pre-approved; --sandbox restricts its terminal as well,
        # except under macOS seatbelt where a nested sandbox-exec cannot start (matching AgyAgent.write_controller).
        own = [] if resolve_jail_mode(agent.jail) == "seatbelt" else ["--sandbox"]
        cmd = ["agy", "-p", f"{system}\n\n{user}", *own, "--output-format", "json"]
        return _run(agent, cmd, None, timeout, agy_binds(), AGY_ENV_ALLOW, _agy_reply)
    raise DraftError(f"agent {getattr(agent, 'name', type(agent).__name__)!r} cannot draft text: it has no text-only (no-tool) "
                     "mode. Use claude, agy or an API key.")
