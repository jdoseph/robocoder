from __future__ import annotations

import json
import math
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from functools import cache
from pathlib import Path
from typing import Any

HOST_SCRIPT = Path(__file__).with_name("controller_host.py")
STDERR_TAIL_LINES = 40
START_TIMEOUT = 15.0
MAX_REPLY_BYTES = 1 << 20


@cache
def unshare_available() -> bool:
    try:
        return subprocess.run(["unshare", "-rn", "true"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def isolation_mode() -> str:
    return "unshare+audit_hook" if unshare_available() else "audit_hook"


class ControllerFailure(Exception):
    def __init__(self, reason: str, message: str, traceback_tail: str = "") -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.traceback_tail = traceback_tail


class ControllerProcess:
    def __init__(
        self, controller_path: Path, action_dim: int, wall_limit: float = 30.0, step_timeout: float = 0.5
    ) -> None:
        self.controller_path = Path(controller_path).resolve()
        self.action_dim = action_dim
        self.wall_limit = wall_limit
        self.step_timeout = step_timeout
        self._buffer = b""
        self._tmp: Path | None = None
        self._proc: subprocess.Popen | None = None
        self._pgid: int | None = None
        self._stderr: Any = None

    def __enter__(self) -> ControllerProcess:
        self._tmp = Path(tempfile.mkdtemp(prefix="robocoder_"))
        cwd = self._tmp / "cwd"
        cwd.mkdir()
        shutil.copy(self.controller_path, cwd / "controller.py")
        self._stderr = open(self._tmp / "stderr.log", "w+b")
        cmd = [sys.executable, "-B", "-P", "-s", str(HOST_SCRIPT), "controller.py", str(self.wall_limit)]
        if unshare_available():
            cmd = ["unshare", "-rn", *cmd]
        env = {
            "PATH": os.environ.get("PATH", ""),
            "PYTHONHASHSEED": "0",
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
        }
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self._stderr,
                cwd=cwd,
                env=env,
                start_new_session=True,
            )
            self._pgid = self._proc.pid
            self._deadline = time.monotonic() + self.wall_limit
            self._raise_if_failed(self._receive(START_TIMEOUT))
        except BaseException:
            self.__exit__()
            raise
        return self

    def _kill_group(self) -> None:
        if self._pgid is not None:
            try:
                os.killpg(self._pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self._pgid = None

    def __exit__(self, *exc: object) -> None:
        """Kill the child process group and clean up; __enter__ also calls this when startup fails."""
        if self._proc is not None:
            self._kill_group()
            self._proc.wait()
            self._proc.stdin.close()
            self._proc.stdout.close()
        if self._stderr is not None:
            self._stderr.close()
        if self._tmp is not None:
            shutil.rmtree(self._tmp, ignore_errors=True)

    def reset(self, seed: int) -> None:
        self._raise_if_failed(self._request({"op": "reset", "seed": seed}))

    def step(self, obs: dict[str, Any], t: float) -> list[float]:
        reply = self._request({"op": "step", "obs": obs, "t": t})
        self._raise_if_failed(reply)
        return self._validate(reply.get("action"))

    def _validate(self, action: Any) -> list[float]:
        try:
            ok = (
                isinstance(action, list)
                and len(action) == self.action_dim
                and all(isinstance(a, (int, float)) and not isinstance(a, bool) and math.isfinite(a) for a in action)
            )
        except OverflowError:
            ok = False
        if not ok:
            raise ControllerFailure(
                "bad_action",
                f"control() returned {json.dumps(action)[:100]}; expected a list of {self.action_dim} finite numbers",
            )
        return [float(a) for a in action]

    def _request(self, msg: dict[str, Any]) -> dict[str, Any]:
        try:
            self._proc.stdin.write((json.dumps(msg) + "\n").encode())
            self._proc.stdin.flush()
        except BrokenPipeError:
            raise self._died() from None
        return self._receive(self.step_timeout)

    def _receive(self, step_limit: float) -> dict[str, Any]:
        fd = self._proc.stdout.fileno()
        step_deadline = time.monotonic() + step_limit
        while b"\n" not in self._buffer:
            now = time.monotonic()
            limit = min(step_deadline, self._deadline)
            if now >= limit or not select.select([fd], [], [], limit - now)[0]:
                if time.monotonic() >= self._deadline:
                    message = f"episode exceeded the {self.wall_limit:g} s wall-clock limit"
                    raise ControllerFailure("wall_timeout", message, self._stderr_tail())
                message = f"controller did not respond within {step_limit:g} s"
                raise ControllerFailure("step_timeout", message, self._stderr_tail())
            chunk = os.read(fd, 65536)
            if not chunk:
                raise self._died()
            self._buffer += chunk
            if len(self._buffer) > MAX_REPLY_BYTES and b"\n" not in self._buffer:
                raise ControllerFailure("controller_exception", "controller sent an oversized reply", self._stderr_tail())
        line, _, self._buffer = self._buffer.partition(b"\n")
        try:
            reply = json.loads(line)
        except ValueError:
            reply = None
        if not isinstance(reply, dict) or not isinstance(reply.get("ok"), bool):
            raise ControllerFailure("controller_exception", "controller sent a malformed reply", self._stderr_tail())
        return reply

    def _raise_if_failed(self, reply: dict[str, Any]) -> None:
        if not reply["ok"]:
            raise ControllerFailure(str(reply.get("reason", "controller_exception")), str(reply.get("message", "")), self._stderr_tail())

    def _died(self) -> ControllerFailure:
        try:
            code = self._proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            self._kill_group()
            self._proc.wait()
            return ControllerFailure("controller_exception", "controller closed its output channel but kept running", self._stderr_tail())
        self._kill_group()
        tail = self._stderr_tail()
        if code == -signal.SIGXCPU:
            return ControllerFailure("wall_timeout", "controller exceeded its CPU time limit", tail)
        if "MemoryError" in tail or "Cannot allocate memory" in tail:
            return ControllerFailure("memory_limit", "controller exceeded the 1 GiB memory limit", tail)
        return ControllerFailure("controller_exception", f"controller process exited unexpectedly (code {code})", tail)

    def _stderr_tail(self) -> str:
        self._stderr.flush()
        self._stderr.seek(0)
        lines = self._stderr.read().decode(errors="replace").splitlines()
        return "\n".join(lines[-STDERR_TAIL_LINES:])
