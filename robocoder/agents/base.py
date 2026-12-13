from __future__ import annotations

import os
import signal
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


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run_cli(cmd: list[str], workdir: Path, timeout: float) -> tuple[bool, float, str]:
    """Runs a CLI agent in workdir. Returns (ok, seconds, stdout plus stderr text)."""
    start = time.monotonic()
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=workdir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        return False, time.monotonic() - start, f"agent command not found: {exc}"

    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        _kill_group(proc.pid)
        ok = proc.returncode == 0
        out = stdout + ("\n--- stderr ---\n" + stderr if stderr else "")
    except subprocess.TimeoutExpired:
        _kill_group(proc.pid)
        try:
            stdout, _ = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            stdout = ""
        text = stdout.decode(errors="replace") if isinstance(stdout, bytes) else (stdout or "")
        ok, out = False, f"{text}\n--- timed out after {timeout:.0f} s ---"
    except BaseException:
        _kill_group(proc.pid)
        proc.wait()
        raise
    return ok, time.monotonic() - start, out
