from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence

from robocoder.sandbox import python_bwrap_args, resolve_jail_mode, system_bwrap_args

_AGENT_ETC = (
    "/etc/ld.so.cache",
    "/etc/ld.so.conf",
    "/etc/ld.so.conf.d",
    "/etc/localtime",
    "/etc/timezone",
    "/etc/resolv.conf",
    "/etc/hosts",
    "/etc/nsswitch.conf",
    "/etc/passwd",
    "/etc/group",
    "/etc/ssl",
    "/etc/ca-certificates",
    "/etc/ca-certificates.conf",
    "/etc/pki",
)
_SYSTEM_TOP_DIRS = ("/usr", "/bin", "/lib", "/lib64", "/lib32", "/sbin")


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


def _under_system_dir(path: Path) -> bool:
    parts = path.parts
    return len(parts) >= 2 and f"/{parts[1]}" in _SYSTEM_TOP_DIRS


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _resolve_command(cmd0: str, workdir: Path) -> Path:
    found = shutil.which(cmd0)
    if found is None and os.sep in cmd0:
        candidate = workdir / cmd0
        if candidate.exists():
            found = str(candidate)
    if found is None:
        raise FileNotFoundError(cmd0)
    return Path(found)


def _agent_bwrap_cmd(
    cmd: list[str],
    workdir: Path,
    ro_binds: Sequence[Path] = (),
    rw_binds: Sequence[Path] = (),
) -> list[str]:
    workdir = Path(workdir).resolve()
    home = Path.home().resolve()
    exe_path = _resolve_command(cmd[0], workdir)
    real_exe = exe_path.resolve()
    inner_cmd = list(cmd)

    extra_ro: list[tuple[Path, str]] = []
    py_args: list[str] = []

    if exe_path.parent.name == "bin" and (exe_path.parent.parent / "pyvenv.cfg").is_file():
        py_args, inner_cmd[0] = python_bwrap_args(exe_path)
    elif _is_within(exe_path.resolve(), workdir):
        pass
    elif _under_system_dir(exe_path) and _under_system_dir(real_exe):
        pass
    elif _is_within(exe_path, home) or _is_within(exe_path, Path("/opt")) or _is_within(exe_path, Path("/usr/local")):
        extra_ro.append((exe_path, str(exe_path)))
        if real_exe != exe_path and not _under_system_dir(real_exe):
            extra_ro.append((real_exe, str(real_exe)))
    else:
        dest = f"/run/robocoder-agent/{exe_path.name}"
        extra_ro.append((exe_path, dest))
        inner_cmd[0] = dest

    args: list[str] = [
        "bwrap",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-user",
        "--die-with-parent",
        "--new-session",
        *system_bwrap_args(_AGENT_ETC),
        "--tmpfs", str(home),
        *py_args,
    ]

    seen_dests: set[str] = set()
    for p in ro_binds:
        if p.exists():
            dest = str(p)
            if dest not in seen_dests:
                seen_dests.add(dest)
                args += ["--ro-bind", dest, dest]
    for src, dest in extra_ro:
        if src.exists() and dest not in seen_dests and not any(_is_within(Path(dest), Path(d)) for d in seen_dests):
            seen_dests.add(dest)
            args += ["--ro-bind", str(src), dest]
    for p in rw_binds:
        if p.exists():
            dest = str(p)
            if dest not in seen_dests:
                seen_dests.add(dest)
                args += ["--bind", dest, dest]

    args += ["--bind", str(workdir), str(workdir), "--chdir", str(workdir), "--", *inner_cmd]
    return args


def run_cli(
    cmd: list[str],
    workdir: Path,
    timeout: float,
    *,
    jail: str = "auto",
    ro_binds: Sequence[Path] = (),
    rw_binds: Sequence[Path] = (),
) -> tuple[bool, float, str]:
    """Runs a CLI agent in workdir. Returns (ok, seconds, stdout plus stderr text)."""
    start = time.monotonic()
    workdir = Path(workdir).resolve()
    effective_jail = resolve_jail_mode(jail)
    env = os.environ.copy()
    env["PWD"] = str(workdir)
    env.pop("OLDPWD", None)

    try:
        spawn_cmd = _agent_bwrap_cmd(cmd, workdir, ro_binds=ro_binds, rw_binds=rw_binds) if effective_jail == "bwrap" else cmd
        proc = subprocess.Popen(
            spawn_cmd,
            cwd=workdir,
            env=env,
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
