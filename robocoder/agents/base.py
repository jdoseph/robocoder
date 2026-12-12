from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class AgentCallResult:
    ok: bool
    seconds: float
    log_path: Path
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None


class Agent(Protocol):
    name: str
    model: str

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult: ...


def run_cli(cmd: list[str], workdir: Path, timeout: float) -> tuple[bool, float, str]:
    """Runs a CLI agent in workdir. Returns (ok, seconds, stdout plus stderr text)."""
    start = time.monotonic()
    try:
        proc = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True, timeout=timeout)
        ok = proc.returncode == 0
        out = proc.stdout + ("\n--- stderr ---\n" + proc.stderr if proc.stderr else "")
    except subprocess.TimeoutExpired as exc:
        text = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        ok, out = False, f"{text}\n--- timed out after {timeout:.0f} s ---"
    except FileNotFoundError as exc:
        ok, out = False, f"agent command not found: {exc}"
    return ok, time.monotonic() - start, out
