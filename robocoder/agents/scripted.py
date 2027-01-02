from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from robocoder.agents.base import AgentCallResult


@dataclass
class ScriptedAgent:
    """Floor baseline. The stub controller the loop provides already returns the zero action, so this leaves it untouched."""

    model: str = "default"
    name: str = "scripted"
    jail: str = "auto"
    egress: str = "allowlist"
    no_web: bool = False

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        log_path = workdir / "agent.log"
        log_path.write_text("scripted: kept the zero-action stub controller\n")
        return AgentCallResult(True, 0.0, log_path)
