from __future__ import annotations

import json
import math
import os
import secrets
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from functools import cache
from pathlib import Path
from typing import Any, Callable, Sequence

HOST_SCRIPT = Path(__file__).with_name("controller_host.py")
STDERR_TAIL_LINES = 40
START_TIMEOUT = 15.0
ABORT_POLL_S = 0.02  # how often a waiting _receive re-checks the abort (e-stop) callback
MAX_REPLY_BYTES = 1 << 20
JAIL_MODES = ("auto", "bwrap", "none")

_ROOT_USR_ENTRIES = ("/bin", "/lib", "/lib64", "/lib32", "/sbin")
_CONTROLLER_ETC = (
    "/etc/ld.so.cache",
    "/etc/ld.so.conf",
    "/etc/ld.so.conf.d",
    "/etc/localtime",
    "/etc/timezone",
)


@cache
def bwrap_available() -> bool:
    try:
        cmd = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "true"]
        return subprocess.run(cmd, capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@cache
def unshare_available() -> bool:
    try:
        return subprocess.run(["unshare", "-rn", "true"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def resolve_jail_mode(mode: str = "auto") -> str:
    if mode not in JAIL_MODES:
        raise ValueError(f"unknown jail mode {mode!r}; expected one of {', '.join(JAIL_MODES)}")
    if mode == "none":
        return "none"
    if bwrap_available():
        return "bwrap"
    if mode == "bwrap":
        raise RuntimeError("bwrap jail requested but bubblewrap is not available")
    return "none"


def isolation_mode() -> str:
    if bwrap_available():
        return "bwrap+audit_hook"
    return "unshare+audit_hook" if unshare_available() else "audit_hook"


def system_bwrap_args(etc_paths: Sequence[str]) -> list[str]:
    args: list[str] = ["--ro-bind", "/usr", "/usr"]
    for entry in _ROOT_USR_ENTRIES:
        if os.path.islink(entry):
            args += ["--symlink", os.readlink(entry), entry]
        elif os.path.isdir(entry):
            args += ["--ro-bind", entry, entry]
    for path in etc_paths:
        args += ["--ro-bind-try", path, path]
    args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    return args


def _under_system_usr(path: Path) -> bool:
    parts = path.parts
    return len(parts) >= 2 and f"/{parts[1]}" in ("/usr", *_ROOT_USR_ENTRIES)


def python_bwrap_args(executable: Path) -> tuple[list[str], str]:
    """Maps a Python interpreter (and its venv, if any) into the jail without exposing /workspace."""
    args: list[str] = []
    if executable.parent.name == "bin" and (executable.parent.parent / "pyvenv.cfg").is_file():
        venv_dir = executable.parent.parent
        args += ["--ro-bind", str(venv_dir), "/venv"]
        inner_exe = f"/venv/bin/{executable.name}"
    else:
        inner_exe = str(executable)
    real_exe = executable.resolve()
    if not _under_system_usr(real_exe):
        base = Path(sys.base_prefix).resolve()
        if base != Path("/") and not _under_system_usr(base):
            args += ["--ro-bind", str(base), str(base)]
        else:
            args += ["--ro-bind", str(real_exe), str(real_exe)]
    return args, inner_exe


def _controller_bwrap_cmd(cwd: Path, wall_limit: float, events_fd: int, nonce: str) -> list[str]:
    py_args, inner_python = python_bwrap_args(Path(sys.executable))
    return [
        "bwrap",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        *system_bwrap_args(_CONTROLLER_ETC),
        *py_args,
        "--ro-bind", str(HOST_SCRIPT.resolve()), "/robocoder/controller_host.py",
        "--bind", str(cwd), "/work",
        "--chdir", "/work",
        "--",
        inner_python, "-B", "-P", "-s", "/robocoder/controller_host.py", "controller.py", str(wall_limit), str(events_fd), nonce,
    ]


def _to_float(a: int | float) -> float:
    try:
        return float(a)
    except OverflowError:  # an int beyond float range: keep the sign, treat as infinite
        return math.inf if a > 0 else -math.inf


class ControllerFailure(Exception):
    def __init__(
        self,
        reason: str,
        message: str,
        traceback_tail: str = "",
        audit_events: Sequence[dict[str, Any]] = (),
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.traceback_tail = traceback_tail
        self.audit_events = list(audit_events)


class ControllerProcess:
    def __init__(
        self,
        controller_path: Path,
        action_dim: int,
        wall_limit: float = 30.0,
        step_timeout: float = 0.5,
        allow_nonfinite: bool = False,
        abort: Callable[[], bool] | None = None,
    ) -> None:
        self.controller_path = Path(controller_path).resolve()
        self.action_dim = action_dim
        self.wall_limit = wall_limit
        self.step_timeout = step_timeout
        self.allow_nonfinite = allow_nonfinite  # let a safety envelope see NaN/inf instead of bad_action
        self.abort = abort  # polled while waiting on the controller; True kills the wait at once (e-stop)
        self._buffer = b""
        self._tmp: Path | None = None
        self._proc: subprocess.Popen | None = None
        self._pgid: int | None = None
        self._stderr: Any = None
        self._audit_events: list[dict[str, Any]] = []
        self._events_r: int | None = None
        self._events_buf = b""
        self._events_seen = 0  # last valid event sequence number read from the private events pipe
        self._events_bad = False
        self._scanned: set[tuple] = set()
        self._nonce = secrets.token_hex(16)

    @property
    def audit_events(self) -> list[dict[str, Any]]:
        self._collect_events()
        self._scan_workdir()
        return self._audit_events

    def _scan_workdir(self) -> None:
        """Statically scan every other .py file the controller left in its workdir (helper modules it wrote and imported)."""
        if self._tmp is None:
            return
        from robocoder.anticheat import scan_source

        cwd = self._tmp / "cwd"
        try:
            files = sorted(p for p in cwd.rglob("*.py") if p.is_file() and p != cwd / "controller.py")
        except OSError:
            return
        for path in files[:20]:
            try:
                stat = path.stat()
                key = (str(path), stat.st_mtime_ns, stat.st_size)
                if key in self._scanned or stat.st_size > (1 << 22):
                    continue
                self._scanned.add(key)
                result = scan_source(path.read_text(errors="replace"))
            except OSError:
                continue
            rel = path.relative_to(cwd)
            for f in result.findings:
                self._audit_events.append({**f, "message": f"in {rel}: {f['message']}", "source": "static"})

    def _collect_events(self) -> None:
        """Read runtime findings the child's audit hook wrote to the private events pipe (never via the protocol)."""
        if self._events_r is None:
            return
        while True:
            try:
                chunk = os.read(self._events_r, 65536)
            except BlockingIOError:
                break
            except OSError:
                break
            if not chunk:
                break
            self._events_buf += chunk
        while b"\n" in self._events_buf:
            line, _, self._events_buf = self._events_buf.partition(b"\n")
            try:
                rec = json.loads(line)
                ok = rec["n"] == self._nonce and rec["s"] == self._events_seen + 1 and isinstance(rec["e"], dict)
            except (ValueError, KeyError, TypeError):
                ok = False
            if not ok:
                self._events_bad = True
                continue
            self._events_seen += 1
            self._audit_events.append(rec["e"])

    def _check_event_stream(self, reply: dict[str, Any]) -> None:
        self._collect_events()
        if self._events_bad or reply.get("events_seq") != self._events_seen:
            if not any(e.get("code") == "runtime_events_missing" for e in self._audit_events):
                self._audit_events.append({
                    "code": "runtime_events_missing",
                    "severity": "suspicious",
                    "line": None,
                    "message": "runtime anti-cheat event stream is missing, garbled or out of sequence",
                    "source": "runtime",
                })

    def __enter__(self) -> ControllerProcess:
        self._tmp = Path(tempfile.mkdtemp(prefix="robocoder_"))
        cwd = self._tmp / "cwd"
        cwd.mkdir()
        shutil.copy(self.controller_path, cwd / "controller.py")
        self._stderr = open(self._tmp / "stderr.log", "w+b")
        events_r, events_w = os.pipe()
        os.set_blocking(events_r, False)
        self._events_r = events_r
        if bwrap_available():
            cmd = _controller_bwrap_cmd(cwd, self.wall_limit, events_w, self._nonce)
            env = {
                "PATH": "/venv/bin:/usr/bin:/bin",
                "PYTHONHASHSEED": "0",
                "OPENBLAS_NUM_THREADS": "1",
                "OMP_NUM_THREADS": "1",
            }
        else:
            cmd = [sys.executable, "-B", "-P", "-s", str(HOST_SCRIPT), "controller.py", str(self.wall_limit), str(events_w), self._nonce]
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
                pass_fds=(events_w,),
            )
            os.close(events_w)
            events_w = -1
            self._pgid = self._proc.pid
            self._deadline = time.monotonic() + self.wall_limit
            self._raise_if_failed(self._receive(START_TIMEOUT))
        except BaseException:
            if events_w >= 0:
                os.close(events_w)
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
        if self._events_r is not None:
            self._collect_events()
            os.close(self._events_r)
            self._events_r = None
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
        def finite(a: Any) -> bool:
            return self.allow_nonfinite or math.isfinite(a)

        try:
            ok = (
                isinstance(action, list)
                and len(action) == self.action_dim
                and all(isinstance(a, (int, float)) and not isinstance(a, bool) and finite(a) for a in action)
            )
        except OverflowError:
            ok = False
        if not ok:
            raise ControllerFailure(
                "bad_action",
                f"control() returned {json.dumps(action)[:100]}; expected a list of {self.action_dim} finite numbers",
            )
        return [_to_float(a) for a in action]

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
            if self.abort is not None and self.abort():
                raise ControllerFailure("aborted", "aborted by emergency stop while waiting for the controller")
            if now >= limit or not select.select([fd], [], [], min(limit - now, ABORT_POLL_S))[0]:
                if now < limit:
                    continue  # a poll slice elapsed with time left: re-check abort and the deadlines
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
            raise ControllerFailure("controller_exception", "controller sent a malformed reply", self._stderr_tail(), self.audit_events)
        self._check_event_stream(reply)
        return reply

    def _raise_if_failed(self, reply: dict[str, Any]) -> None:
        if not reply["ok"]:
            raise ControllerFailure(
                str(reply.get("reason", "controller_exception")),
                str(reply.get("message", "")),
                self._stderr_tail(),
                self.audit_events,
            )

    def _died(self) -> ControllerFailure:
        try:
            code = self._proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            self._kill_group()
            self._proc.wait()
            return ControllerFailure("controller_exception", "controller closed its output channel but kept running", self._stderr_tail())
        self._kill_group()
        tail = self._stderr_tail()
        if code in (-signal.SIGXCPU, 128 + signal.SIGXCPU):
            return ControllerFailure("wall_timeout", "controller exceeded its CPU time limit", tail, self.audit_events)
        if "MemoryError" in tail or "Cannot allocate memory" in tail:
            return ControllerFailure("memory_limit", "controller exceeded the 1 GiB memory limit", tail, self.audit_events)
        return ControllerFailure("controller_exception", f"controller process exited unexpectedly (code {code})", tail, self.audit_events)

    def _stderr_tail(self) -> str:
        self._stderr.flush()
        self._stderr.seek(0)
        lines = self._stderr.read().decode(errors="replace").splitlines()
        return "\n".join(lines[-STDERR_TAIL_LINES:])
