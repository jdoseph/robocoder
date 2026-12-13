from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from robocoder.agents.base import AgentCallResult, run_cli


@dataclass
class AgyAgent:
    model: str = "default"
    timeout: float = 600.0
    name: str = "agy"

    # Headless agy auto-denies every unapproved tool call and ends the turn unedited;
    # --sandbox restricts its terminal so auto-approval stays inside the attempt workdir.
    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        cmd = ["agy", "-p", prompt, "--mode", "accept-edits", "--add-dir", str(workdir), "--sandbox", "--dangerously-skip-permissions"]
        if self.model != "default":
            cmd += ["--model", self.model]
        ok, seconds, out = run_cli(cmd, workdir, self.timeout)
        log_path = workdir / "agent.log"
        log_path.write_text(out)
        return AgentCallResult(ok, seconds, log_path)
