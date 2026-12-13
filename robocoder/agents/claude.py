from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from robocoder.agents.base import AgentCallResult, run_cli

USAGE_INPUT_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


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


def claude_binds() -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    home = Path.home()
    ro = (home / ".local" / "share" / "claude",)
    rw = (home / ".claude", home / ".claude.json", home / ".config" / "claude")
    return ro, rw


@dataclass
class ClaudeAgent:
    model: str = "default"
    timeout: float = 600.0
    name: str = "claude"
    jail: str = "auto"

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        cmd = [
            "claude", "-p", prompt,
            "--permission-mode", "acceptEdits",
            "--allowedTools", "Read,Edit,Write,Glob,Grep",
            "--max-turns", "30",
            "--output-format", "json",
        ]
        if self.model != "default":
            cmd += ["--model", self.model]
        ro_binds, rw_binds = claude_binds()
        ok, seconds, out = run_cli(cmd, workdir, self.timeout, jail=self.jail, ro_binds=ro_binds, rw_binds=rw_binds)
        log_path = workdir / "agent.log"
        log_path.write_text(out)
        return AgentCallResult(ok, seconds, log_path, *parse_result(out))
