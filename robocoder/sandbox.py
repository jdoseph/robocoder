from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from functools import cache
from pathlib import Path
from typing import Any, Callable, Sequence

from robocoder.seatbelt import SANDBOX_EXEC

HOST_SCRIPT = Path(__file__).with_name("controller_host.py")
STDERR_TAIL_LINES = 40
START_TIMEOUT = 15.0
ABORT_POLL_S = 0.02  # how often a waiting _receive re-checks the abort (e-stop) callback
MAX_REPLY_BYTES = 1 << 20
JAIL_MODES = ("auto", "bwrap", "seatbelt", "none")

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


@cache
def seatbelt_available() -> bool:
    """Whether sandbox-exec of macOS can start a sandbox here. It cannot inside another sandbox."""
    if sys.platform != "darwin":
        return False
    try:
        cmd = [SANDBOX_EXEC, "-p", "(version 1)(allow default)", "/usr/bin/true"]
        return subprocess.run(cmd, capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def resolve_jail_mode(mode: str = "auto") -> str:
    if mode not in JAIL_MODES:
        raise ValueError(f"unknown jail mode {mode!r}; expected one of {', '.join(JAIL_MODES)}")
    if mode == "none":
        return "none"
    if mode != "seatbelt" and bwrap_available():
        return "bwrap"
    if mode == "bwrap":
        raise RuntimeError("bwrap jail requested but bubblewrap is not available")
    if seatbelt_available():
        return "seatbelt"
    if mode == "seatbelt":
        raise RuntimeError("seatbelt jail requested but sandbox-exec (macOS) is not available")
    return "none"


def agent_jail_status() -> dict[str, Any]:
    """Whether an agent CLI can be isolated here, for people: {ready, name, problem, fix}. It names no path of this computer."""
    mode = resolve_jail_mode("auto")
    if mode != "none":
        return {"ready": True, "name": "macOS sandbox" if mode == "seatbelt" else mode.replace("bwrap", "bubblewrap"), "problem": "", "fix": ""}
    if sys.platform == "darwin":
        name, problem = "macOS sandbox", "the macOS sandbox (sandbox-exec) did not start"
        fix = ("robocoder may itself be running in a sandbox, for example in a terminal inside Claude Code or Codex. "
               "Start robocoder serve from the Terminal app.")
    elif not sys.platform.startswith("linux"):
        name, problem = "", "robocoder has no sandbox for this system"
        fix = "Use Linux or macOS, or choose a provider and enter an API key: those runs start no agent program."
    elif shutil.which("bwrap"):
        name, problem = "bubblewrap", "bubblewrap is installed, but this system does not let it start"
        fix = "Ubuntu 24.04 and later block it by default. The setup guide shows how to allow it. Then restart robocoder."
    else:
        name, problem = "bubblewrap", "bubblewrap, which isolates it, is not installed"
        fix = "Install bubblewrap (on Debian or Ubuntu: sudo apt install bubblewrap), then restart robocoder."
    return {"ready": False, "name": name, "problem": problem, "fix": fix}


def isolation_mode() -> str:
    if bwrap_available():
        return "bwrap+audit_hook"
    return "unshare+audit_hook" if unshare_available() else "audit_hook"


_PKG_ROOT = Path(__file__).resolve().parent


def _mask_pkg_under(host_root: Path, jail_root: Path) -> list[str]:
    """Hide robocoder package dirs with a read-only empty tmpfs when inside a bound host tree."""
    resolved_root = host_root.resolve()
    rels: list[Path] = []
    seen: set[Path] = set()

    def _add(rel: Path) -> None:
        if rel.parts and rel not in seen:
            seen.add(rel)
            rels.append(rel)

    try:
        _add(_PKG_ROOT.resolve().relative_to(resolved_root))
    except ValueError:
        pass

    # Also mask shadowed wheel installs (e.g. pip install . in a venv/base_prefix while importing from a checkout).
    for lib_rel in ("lib", "lib64", "local/lib", "local/lib64"):
        lib_dir = resolved_root / lib_rel
        if not lib_dir.is_dir() or lib_dir.is_symlink():
            continue
        try:
            py_dirs = sorted(p for p in lib_dir.iterdir() if p.name.startswith("python") and p.is_dir() and not p.is_symlink())
        except OSError:
            continue
        for py_dir in py_dirs:
            for pkgs in ("site-packages", "dist-packages"):
                cand = py_dir / pkgs / "robocoder"
                if cand.is_dir() and not cand.is_symlink():
                    _add(cand.relative_to(resolved_root))

    args: list[str] = []
    for rel in rels:
        dest = str(jail_root / rel)
        args += ["--tmpfs", dest, "--remount-ro", dest]
    return args


def system_bwrap_args(etc_paths: Sequence[str]) -> list[str]:
    args: list[str] = ["--ro-bind", "/usr", "/usr", *_mask_pkg_under(Path("/usr"), Path("/usr"))]
    for entry in _ROOT_USR_ENTRIES:
        if os.path.islink(entry):
            args += ["--symlink", os.readlink(entry), entry]
        elif os.path.isdir(entry):
            args += ["--ro-bind", entry, entry, *_mask_pkg_under(Path(entry), Path(entry))]
    for path in etc_paths:
        args += ["--ro-bind-try", path, path]
    args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    return args


def _under_system_usr(path: Path) -> bool:
    parts = path.parts
    return len(parts) >= 2 and f"/{parts[1]}" in ("/usr", *_ROOT_USR_ENTRIES)


def _symlink_hops(path: Path) -> list[tuple[Path, str]]:
    """Every symlink followed when opening absolute `path`, as (link location with a resolved parent, raw target)."""
    hops: list[tuple[Path, str]] = []
    todo = list(reversed(path.parts[1:]))
    here = Path("/")
    while todo:
        part = todo.pop()
        if part == "..":
            here = here.parent
            continue
        here = here / part
        if here.is_symlink():
            if len(hops) >= 40:  # the kernel's own limit: a loop, which cannot be executed anyway
                break
            target = os.readlink(here)
            hops.append((here, target))
            here = Path("/") if target.startswith("/") else here.parent
            todo += [p for p in reversed(Path(target).parts) if p != "/"]
    return hops


def python_bwrap_args(executable: Path) -> tuple[list[str], str]:
    """Maps a Python interpreter (and its venv, if any) into the jail without exposing /workspace.

    Symlinks between the interpreter path and the real file (uv puts one in the directory part) are recreated
    as symlinks, not bound: they give the jail no files beyond the masked binds.
    """
    args: list[str] = []
    bound: list[Path] = []  # host trees visible at their own path, which already contain their links
    first_hop = executable
    venv_real: Path | None = None
    if executable.parent.name == "bin" and (executable.parent.parent / "pyvenv.cfg").is_file():
        venv_dir = executable.parent.parent
        args += ["--ro-bind", str(venv_dir), "/venv", *_mask_pkg_under(venv_dir, Path("/venv"))]
        inner_exe = f"/venv/bin/{executable.name}"
        venv_real = venv_dir.resolve()
        first_hop = venv_real / "bin" / executable.name
        bound.append(venv_real)  # visible at /venv instead
    else:
        inner_exe = str(executable)
    real_exe = executable.resolve()
    if not _under_system_usr(real_exe):
        base = Path(sys.base_prefix).resolve()
        if base != Path("/") and not _under_system_usr(base):
            args += ["--ro-bind", str(base), str(base), *_mask_pkg_under(base, base)]
            bound.append(base)
        else:
            args += ["--ro-bind", str(real_exe), str(real_exe)]
    for link, target in dict.fromkeys(_symlink_hops(first_hop)):
        if not _under_system_usr(link) and not any(link.is_relative_to(tree) for tree in bound):
            args += ["--symlink", target, str(link)]
        elif venv_real is not None and link.is_relative_to(venv_real) and not target.startswith("/"):
            # /venv sits at another depth than the host venv: a relative link that leaves it needs a stand-in there
            on_host = Path(os.path.normpath(link.parent / target))
            in_jail = Path(os.path.normpath(Path("/venv") / link.parent.relative_to(venv_real) / target))
            if not on_host.is_relative_to(venv_real) and in_jail != on_host and not _under_system_usr(in_jail):
                args += ["--symlink", str(on_host), str(in_jail)]
    return args, inner_exe


# Floor of the default per-step wall backstop (CPU limits are the real step limit; this only catches a hang).
WALL_BACKSTOP_FLOOR_S = 2.0
STEP_TIMEOUT_S = 0.5  # CPU seconds per reply, for a task without its own watchdog_s

def _controller_bwrap_cmd(cwd: Path, wall_limit: float, events_fd: int) -> list[str]:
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
        inner_python, "-B", "-P", "-s", "/robocoder/controller_host.py", "controller.py", str(wall_limit), str(events_fd),
    ]


_CLK_TCK = os.sysconf("SC_CLK_TCK")


def _proc_stat(pid: int) -> tuple[int, int] | None:
    """(ppid, cpu ticks incl. reaped children) from /proc/<pid>/stat, or None if gone/unreadable."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
        f = raw[raw.rindex(")") + 2 :].split()
        return int(f[1]), int(f[11]) + int(f[12]) + int(f[13]) + int(f[14])
    except (OSError, ValueError, IndexError):
        return None


def process_tree_cpu(root: int) -> dict[int, float] | None:
    """CPU seconds per pid for `root` and all its descendants (scans /proc; None if /proc is unreadable)."""
    try:
        pids = [int(n) for n in os.listdir("/proc") if n.isdigit()]
    except OSError:
        return None
    stats = {pid: st for pid in pids if (st := _proc_stat(pid)) is not None}
    if root not in stats:
        return None
    tree, grew = {root}, True
    while grew:
        grew = False
        for pid, (ppid, _) in stats.items():
            if ppid in tree and pid not in tree:
                tree.add(pid)
                grew = True
    return {pid: stats[pid][1] / _CLK_TCK for pid in tree}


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
        step_timeout: float = STEP_TIMEOUT_S,
        allow_nonfinite: bool = False,
        abort: Callable[[], bool] | None = None,
        step_wall_backstop: float | None = None,
        wall_scale: float = 1.0,
    ) -> None:
        self.controller_path = Path(controller_path).resolve()
        self.action_dim = action_dim
        self.wall_scale = wall_scale  # stretches the wall-clock limits only; every CPU limit stays as it is
        self.cpu_limit = wall_limit  # input of the child's RLIMIT_CPU
        self.wall_limit = wall_limit * wall_scale
        self.step_timeout = step_timeout
        self.allow_nonfinite = allow_nonfinite  # let a safety envelope see NaN/inf instead of bad_action
        self.abort = abort  # polled while waiting on the controller; True kills the wait at once (e-stop)
        # step/startup limits are CPU seconds of the controller tree; this wall time is only a backstop
        self.step_wall_backstop = step_wall_backstop
        self._cpu_pids: list[int] = []  # tree pids seen at the last scan: a cheap per-request baseline
        self._buffer = b""
        self._tmp: Path | None = None
        self._proc: subprocess.Popen | None = None
        self._pgid: int | None = None
        self._stderr: Any = None
        self._audit_events: list[dict[str, Any]] = []
        self._events_r: int | None = None
        self._events_buf = b""
        self._events_seen = 0  # number of the last valid record read from the event stream
        self._replies = self._marks = 0  # replies taken, and marks the hook wrote before a reply: always equal
        self._events_bad = False
        self._scanned: set[tuple] = set()
        self._events_key = secrets.token_bytes(32)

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
        """Read runtime findings the child's audit hook wrote to the event stream (never via the protocol). See controller_host._send_record."""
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
            tag, _, body = line.partition(b" ")
            want = hashlib.blake2b(body, key=self._events_key, digest_size=16).hexdigest().encode()
            rec = json.loads(body) if hmac.compare_digest(tag, want) else {}
            if rec.get("s") != self._events_seen + 1:
                self._events_bad = True  # not written by the hook, or a record before it is missing
                continue
            self._events_seen += 1
            if "e" in rec:
                self._audit_events.append(rec["e"])
            else:
                self._marks += 1

    def _check_event_stream(self) -> None:
        self._replies += 1
        self._collect_events()
        if self._events_bad or self._marks != self._replies:
            if not any(e.get("code") == "runtime_events_missing" for e in self._audit_events):
                self._audit_events.append({
                    "code": "runtime_events_missing",
                    "severity": "cheat",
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
        # A socket and not a pipe: a pipe can be opened again for reading through /proc/self/fd, and so be drained.
        ours, theirs = socket.socketpair()
        ours.sendall(self._events_key)
        ours.shutdown(socket.SHUT_WR)
        ours.setblocking(False)
        events_r, events_w = ours.detach(), theirs.detach()
        self._events_r = events_r
        if bwrap_available():
            cmd = _controller_bwrap_cmd(cwd, self.cpu_limit, events_w)
            env = {
                "PATH": "/venv/bin:/usr/bin:/bin",
                "PYTHONHASHSEED": "0",
                "OPENBLAS_NUM_THREADS": "1",
                "OMP_NUM_THREADS": "1",
            }
        else:
            cmd = [sys.executable, "-B", "-P", "-s", str(HOST_SCRIPT), "controller.py", str(self.cpu_limit), str(events_w)]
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
            self._raise_if_failed(self._receive(START_TIMEOUT, wall_backstop=START_TIMEOUT))
            # bwrap forks python into a child: record the whole tree now so every later per-request baseline
            # includes it (otherwise its cumulative CPU is charged to the first starved step).
            tree = process_tree_cpu(self._proc.pid)
            if tree is not None:
                self._cpu_pids = list(tree)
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
            except (ProcessLookupError, PermissionError):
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
            self.audit_events  # noqa: B018 - reads what came after the last reply, and the helper modules while they exist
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

    def _cpu_baseline(self) -> dict[int, float]:
        base = {}
        for pid in self._cpu_pids or [self._proc.pid]:
            st = _proc_stat(pid)
            if st is not None:
                base[pid] = st[1] / _CLK_TCK
        return base

    def _cpu_used(self, base: dict[int, float]) -> float | None:
        """CPU seconds the controller tree used since `base`; None when /proc cannot tell."""
        now = process_tree_cpu(self._proc.pid)
        if now is None:
            return None
        self._cpu_pids = list(now)
        # Compare tree TOTALS: a child reaped during the step moves its CPU into the parent's cutime, so a
        # per-pid diff would count it twice. New pids have no baseline and so count fully (conservative).
        return max(0.0, sum(now.values()) - sum(base.values()))

    def _receive(self, step_limit: float, wall_backstop: float | None = None) -> dict[str, Any]:
        fd = self._proc.stdout.fileno()
        started = time.monotonic()
        step_deadline = started + step_limit
        if wall_backstop is None:
            wall_backstop = self.step_wall_backstop if self.step_wall_backstop is not None else max(10 * step_limit, WALL_BACKSTOP_FLOOR_S)
        wall_backstop *= self.wall_scale
        backstop = started + wall_backstop
        base = self._cpu_baseline()
        next_cpu_check = 0.0
        starved = False  # wall step deadline passed but the tree used less than step_limit CPU
        while b"\n" not in self._buffer:
            now = time.monotonic()
            if self.abort is not None and self.abort():
                raise ControllerFailure("aborted", "aborted by emergency stop while waiting for the controller")
            if now >= self._deadline:
                message = f"episode exceeded the {self.wall_limit:g} s wall-clock limit"
                raise ControllerFailure("wall_timeout", message, self._stderr_tail())
            limit = min(backstop if starved else min(step_deadline, backstop), self._deadline)
            if starved and now >= next_cpu_check:
                next_cpu_check = now + 0.1
                used = self._cpu_used(base)
                if used is None or used >= step_limit:
                    raise ControllerFailure("step_timeout", f"controller did not respond within {step_limit:g} s", self._stderr_tail())
            if now >= limit or not select.select([fd], [], [], min(limit - now, ABORT_POLL_S))[0]:
                if now < limit:
                    continue  # a poll slice elapsed with time left: re-check abort and the deadlines
                if time.monotonic() >= self._deadline:
                    message = f"episode exceeded the {self.wall_limit:g} s wall-clock limit"
                    raise ControllerFailure("wall_timeout", message, self._stderr_tail())
                if not starved:
                    used = self._cpu_used(base)
                    if used is not None and used < step_limit and time.monotonic() < backstop:
                        starved = True
                        next_cpu_check = time.monotonic() + 0.1
                        continue
                    message = f"controller did not respond within {step_limit:g} s"
                    if (used is not None and used < step_limit) or (used is None and backstop < step_deadline):  # backstop reached before the step deadline
                        message = f"controller did not respond within the {backstop - started:g} s wall backstop ({step_limit:g} s CPU limit)"
                else:
                    message = f"controller did not respond within the {backstop - started:g} s wall backstop ({step_limit:g} s CPU limit)"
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
        self._check_event_stream()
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
