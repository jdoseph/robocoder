from __future__ import annotations

import json
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from robocoder import webrules
from robocoder.egress import hosts_for
from robocoder.sandbox import resolve_jail_mode
from robocoder.agents.base import (
    LIMIT_WINDOW_CHARS, NON_JSON_SCAN_CHARS, AgentCallResult, credential_values, model_from_output, result_documents, run_cli_ex, split_agent_log,
)
from robocoder.agents.stream import StreamLog, agy_web_use, stream_progress, write_log


def parse_agy_result(log: str) -> tuple[int | None, int | None, float | None]:
    """(input_tokens, output_tokens, cost_usd) from the output of `agy --output-format stream-json` (or json).

    agy's usage has total_tokens == input_tokens + output_tokens (12329 + 279 == 12608), so cache_read_tokens is
    already inside input_tokens and is not added; thinking_tokens is reported separately and not counted.
    agy reports no dollar cost, so cost is always None (unknown), never estimated from prices."""
    docs = result_documents(split_agent_log(log)[0])
    for doc in reversed(docs or []):
        usage = doc.get("usage")
        if not isinstance(usage, dict):
            continue
        try:
            return int(usage["input_tokens"]), int(usage["output_tokens"]), None
        except (KeyError, TypeError, ValueError):
            return None, None, None
    return None, None, None


def agy_limit_text(log: str) -> str:
    """The part of an agy log that may be scanned for limit signatures.

    agy runs with --output-format stream-json. A SUCCESS result's response and the step events are the model's own prose and are
    never scanned; a result with any other status scans its response/error/message. A line between events that is not one is an error message. Non-JSON stdout means the CLI died before its
    final document, so its tail is an error message and is scanned, except after a timeout, where partial
    stdout is ambiguous prose (only stderr and robocoder markers count). stderr and markers are always scanned."""
    stdout, stderr, markers, timed_out = split_agent_log(log)
    docs = result_documents(stdout)
    parts: list[str] = []
    if docs is None:
        if not timed_out:
            parts.append(stdout[-NON_JSON_SCAN_CHARS:])
    else:
        if not timed_out and any("event" in d for d in docs):
            parts += [x[-NON_JSON_SCAN_CHARS:] for x in stdout.splitlines() if x.strip() and not x.lstrip().startswith("{")]
        for doc in docs:
            if str(doc.get("status", "")).upper() == "SUCCESS":
                continue
            parts += [str(doc[k]) for k in ("response", "error", "message") if isinstance(doc.get(k), str)]
            for k in ("error", "message"):
                if isinstance(doc.get(k), (dict, list)):
                    parts.append(json.dumps(doc[k]))
    parts += [stderr] + markers
    return "\n".join(parts)[-LIMIT_WINDOW_CHARS:]


def agy_binds() -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    home = Path.home()
    ro = (home / ".gemini" / "config", home / ".config" / "antigravity")
    if sys.platform == "darwin":
        ro += (home / "Library" / "Application Support" / "antigravity",)
    rw = (home / ".gemini" / "antigravity-cli",)
    return ro, rw


# Extra environment agy may read (auth code, Gemini/Google keys).
AGY_ENV_ALLOW: tuple[str, ...] = ("AGY_*", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI")


# Its login is in the keychain, Go checks certificates through trustd, and it starts a language server on a random local port.
AGY_MAC_SERVICES = ("keychain", "trustd", "loopback")


@dataclass
class AgyAgent:
    model: str = "default"
    timeout: float = 600.0
    name: str = "agy"
    jail: str = "auto"
    egress: str = "allowlist"  # or "off" (--egress off)
    no_web: bool = False  # robocoder.webrules
    env_allow: ClassVar[tuple[str, ...]] = AGY_ENV_ALLOW
    usage_command: ClassVar[tuple[str, ...]] = ("agy", "usage")  # robocoder.quota

    def limit_text(self, log: str) -> str:
        return agy_limit_text(log)

    # Headless agy auto-denies every unapproved tool call and ends the turn unedited;
    # --sandbox restricts its terminal so auto-approval stays inside the attempt workdir.
    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        # On macOS that would be a second sandbox-exec, which cannot start inside our jail; there the jail is what contains the terminal.
        jail = resolve_jail_mode(self.jail)
        own = [] if jail == "seatbelt" else ["--sandbox"]
        cmd = ["agy", "-p", prompt, "--mode", "accept-edits", "--add-dir", str(workdir), *own, "--dangerously-skip-permissions",
               "--output-format", "stream-json"]
        if self.model != "default":
            cmd += ["--model", self.model]
        ro_binds, rw_binds = agy_binds()
        config: tempfile.TemporaryDirectory | None = None
        if self.no_web:
            cmd += ["--settings", webrules.agy_settings(workdir)]
            if jail == "bwrap":  # user-wide and read-only, so the agent cannot change it
                config = tempfile.TemporaryDirectory(prefix="robocoder-agy-config-")
                webrules.agy_config_copy(ro_binds[0], Path(config.name))
            else:
                (workdir / ".agents").mkdir(exist_ok=True)
                (workdir / ".agents" / "hooks.json").write_text(webrules.agy_hooks(), encoding="utf-8")
        log_path = workdir / "agent.log"
        log_path.unlink(missing_ok=True)
        stream = StreamLog(log_path, credential_values(self))
        try:
            run = run_cli_ex(cmd, workdir, self.timeout, jail=self.jail, ro_binds=ro_binds, rw_binds=rw_binds,
                             egress_hosts=hosts_for(self), env_allow=AGY_ENV_ALLOW, mac_services=AGY_MAC_SERVICES, stream=stream,
                             ro_sources={ro_binds[0]: Path(config.name)} if config else {})
        finally:
            stream.close()
            if config is not None:
                config.cleanup()
        write_log(log_path, run.output)
        late = run.failure is not None and run.failure.problem == "timeout"
        return AgentCallResult(run.ok, run.seconds, log_path, *parse_agy_result(run.output), reported_model=model_from_output(run.output),
                               failure=run.failure, progress=stream_progress(run.output) if late else None,
                               web=agy_web_use(run.output) if self.no_web else None)
