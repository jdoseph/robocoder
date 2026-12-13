from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from robocoder.agents.base import AgentCallResult, run_cli


def agy_binds() -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    home = Path.home()
    ro = (home / ".gemini" / "config", home / ".config" / "antigravity")
    rw = (home / ".gemini" / "antigravity-cli",)
    return ro, rw


@dataclass
class AgyAgent:
    model: str = "default"
    timeout: float = 600.0
    name: str = "agy"
    jail: str = "auto"

    # Headless agy auto-denies every unapproved tool call and ends the turn unedited;
    # --sandbox restricts its terminal so auto-approval stays inside the attempt workdir.
    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        cmd = ["agy", "-p", prompt, "--mode", "accept-edits", "--add-dir", str(workdir), "--sandbox", "--dangerously-skip-permissions"]
        if self.model != "default":
            cmd += ["--model", self.model]
        ro_binds, rw_binds = agy_binds()
        ok, seconds, out = run_cli(cmd, workdir, self.timeout, jail=self.jail, ro_binds=ro_binds, rw_binds=rw_binds)
        log_path = workdir / "agent.log"
        log_path.write_text(out)
        return AgentCallResult(ok, seconds, log_path)
