from __future__ import annotations

import functools
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Protocol, Sequence

from robocoder import egress, seatbelt
from robocoder.sandbox import (
    _PKG_ROOT, _mask_pkg_under, _symlink_hops, agent_jail_status, python_bwrap_args, resolve_jail_mode, system_bwrap_args,
)

if TYPE_CHECKING:
    from robocoder.agents.stream import StreamLog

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


STDERR_MARK = "\n--- stderr ---"
ROBOCODER_MARK = "--- robocoder:"
TIMEOUT_MARK = "\n--- timed out"
# Stop reasons of the providers, in lower case: a reply cut at its token limit, and a refusal.
LIMIT_STOPS = ("max_tokens", "length", "model_length", "model_context_window_exceeded")
REFUSED_STOPS = ("refusal", "content_filter", "safety", "prohibited_content", "blocklist", "recitation", "spii")
BUILTIN_AGENT_NAMES = ("claude", "agy", "grok", "scripted")


@dataclass(frozen=True)
class AgentFailure:
    """Facts about a failed agent call that its log text alone does not say for sure; robocoder.explain words them."""
    problem: str | None = None  # timeout | not_found | no_jail | whole_key | proxy_set | signed_out | network | bad_reply | token_limit; None: see the codes and the log
    exit_code: int | None = None
    http_status: int | None = None
    limit_s: float | None = None  # the time limit of the call
    blocked_hosts: tuple[str, ...] = ()  # host:port the egress allowlist refused during the call
    token_limit: int | None = None  # the output limit of the call, with problem "token_limit"


@dataclass(frozen=True)
class CliRun:
    ok: bool
    seconds: float
    output: str
    returncode: int | None = None  # None: not started, timed out or killed
    failure: AgentFailure | None = None  # None when ok


@dataclass(frozen=True)
class ModelReply:
    """The answer of a provider, for an agent that calls one itself. A CLI agent leaves its answer in agent.log."""
    text: str
    stop_reason: str | None = None  # the provider's own word
    token_limit: int | None = None
    problem: str | None = None  # why no controller.py could be taken from it


@dataclass(frozen=True)
class AgentCallResult:
    ok: bool
    seconds: float
    log_path: Path
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    reported_model: str | None = None  # model name the CLI itself reported, if any
    failure: AgentFailure | None = None
    progress: dict[str, Any] | None = None  # how far a call that timed out got (robocoder.agents.stream), if its CLI streams events
    web: dict[str, Any] | None = None  # web tool calls of this call (robocoder.webrules.web_use); None when the no-web rule is off
    reply: ModelReply | None = None  # kept for people (robocoder/model_output.py), never graded


class Agent(Protocol):
    name: str
    model: str

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult: ...


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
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


def _shebang_interpreter(path: Path) -> Path | None:
    """The interpreter named by a script's `#!` line (resolved via PATH for `/usr/bin/env x`), or None."""
    try:
        with open(path, "rb") as f:
            first = f.readline(512)
    except OSError:
        return None
    if not first.startswith(b"#!"):
        return None
    parts = first[2:].decode(errors="replace").split()
    if not parts:
        return None
    interp = parts[0]
    if Path(interp).name == "env":
        rest = [a for a in parts[1:] if not a.startswith("-") and "=" not in a]
        found = shutil.which(rest[0]) if rest else None
        return Path(found) if found else None
    return Path(interp)


def _install_root(path: Path, home: Path) -> Path | None:
    """The directory holding a binary's whole install (package, venv, bundled runtime), or None.

    Never returns $HOME itself. Known layouts under $HOME: ~/.local/share/<tool>, ~/.nvm/versions/node/<v>,
    a venv (pyvenv.cfg next to bin/), else the top-level ~/.<dir> (e.g. ~/.npm-global, ~/.cargo) or the
    binary's own directory."""
    for ancestor in (path.parent, *path.parent.parents):
        if ancestor == home or ancestor == Path("/") or not _is_within(ancestor, home):
            break
        if (ancestor / "pyvenv.cfg").is_file():
            return ancestor
    if not _is_within(path, home):
        parts = path.parts
        if len(parts) >= 3 and parts[1] in ("opt", "usr") and not _under_system_dir(path):
            return Path(*parts[:3]) if parts[1] == "opt" else Path(*parts[:4]) if len(parts) > 4 else path.parent
        return None
    rel = path.relative_to(home).parts
    if len(rel) >= 4 and rel[0] == ".local" and rel[1] == "share":
        return home / ".local" / "share" / rel[2]
    if len(rel) >= 5 and rel[0] == ".nvm" and rel[1] == "versions":
        return home.joinpath(*rel[:4])
    if rel[0] == ".grok":
        return path.parent if len(rel) > 2 else None  # never ~/.grok itself: it holds the login and past sessions
    if len(rel) >= 3 and rel[0].startswith("."):
        return home / rel[0]
    return path.parent if path.parent != home else None


_REPO_ROOT = Path(__file__).resolve().parents[2]


def _roots_for(exe_path: Path, real_exe: Path, home: Path) -> list[Path]:
    roots: list[Path] = []
    candidates = [real_exe]
    interp = _shebang_interpreter(real_exe)
    if interp is not None and interp.exists():
        candidates += [interp, interp.resolve()]
    for c in candidates:
        if _under_system_dir(c):
            continue
        root = _install_root(c, home)
        if root is not None and (_REPO_ROOT.is_relative_to(root) or _PKG_ROOT.is_relative_to(root)):
            root = None  # never expose a tree that contains the harness checkout or package (task sources, reference controllers)
        if root is not None and root not in roots:
            roots.append(root)
    return roots


# Subdirectories of a CLI's own (read-write) state dir that hold past sessions: transcripts, tool output and scratch
# checkouts from earlier agent runs. They can contain copies of reference controllers or task sources, so the jail
# overlays them with an empty tmpfs (writable for the current run, discarded afterwards).
HISTORY_DIRS: tuple[str, ...] = (
    "projects", "sessions", "session-env", "shell-snapshots", "backups", "todos", "history", "file-history",
    "brain", "conversations", "scratch", "log", "persistent_terminals", "crashes", "cache", "debug", "paste-cache", "image-cache",
)
# Files in a state dir that index past sessions (they name and quote answer files); replaced by an empty read-only file.
HISTORY_FILES: tuple[str, ...] = ("conversation_summaries.db", "jetbox_summaries_proto.pb", "history.jsonl")


@functools.cache
def _empty_file() -> str:
    fd, path = tempfile.mkstemp(prefix="robocoder-empty-")
    os.close(fd)
    os.chmod(path, 0o444)
    return path


def _history_masks(rw_binds: Sequence[Path]) -> list[str]:
    args: list[str] = []
    for p in rw_binds:
        if p.is_dir():
            for name in HISTORY_DIRS:
                if (p / name).is_dir():
                    args += ["--tmpfs", str(p / name)]
            for name in HISTORY_FILES:
                if (p / name).is_file():
                    args += ["--ro-bind", _empty_file(), str(p / name)]
    return args


def _key_dir() -> Path:
    """Where one half of the OpenRouter key is, or all of it. Closed in every jail, also when a tree above it is open: the other
    half is in the keychain, which some CLIs can read."""
    from robocoder.openrouter import key_path
    return key_path().parent


def _agent_bwrap_cmd(
    cmd: list[str],
    workdir: Path,
    ro_binds: Sequence[Path] = (),
    rw_binds: Sequence[Path] = (),
    egress_sock_dir: str | None = None,
    ro_sources: Mapping[Path, Path] = {},
) -> list[str]:
    workdir = Path(workdir).resolve()
    home = Path.home().resolve()
    exe_path = _resolve_command(cmd[0], workdir)
    real_exe = exe_path.resolve()
    inner_cmd = list(cmd)

    extra_ro: list[tuple[Path, str]] = []
    exe_symlink: tuple[Path, str] | None = None
    py_args: list[str] = []

    if exe_path.parent.name == "bin" and (exe_path.parent.parent / "pyvenv.cfg").is_file():
        py_args, inner_cmd[0] = python_bwrap_args(exe_path)
    elif _is_within(exe_path.resolve(), workdir):
        pass
    elif _under_system_dir(exe_path) and _under_system_dir(real_exe):
        pass
    elif _is_within(exe_path, home) or _is_within(exe_path, Path("/opt")) or _is_within(exe_path, Path("/usr/local")):
        roots = _roots_for(exe_path, real_exe, home)
        for root in roots:
            extra_ro.append((root, str(root)))
        if exe_path != real_exe and exe_path.is_symlink() and any(_is_within(real_exe, r) for r in roots):
            # keep the launcher a symlink so `readlink -f $0` finds its install dir
            if not any(_is_within(exe_path, r) for r in roots):
                exe_symlink = (real_exe, str(exe_path))
        else:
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

    keys = _key_dir().resolve()
    ro_binds, rw_binds = ([p for p in binds if not _is_within(p.resolve(), keys)] for binds in (ro_binds, rw_binds))
    seen_dests: set[str] = set()
    for p in ro_binds:
        src = ro_sources.get(p, p)
        if src.exists():
            dest = str(p)
            if dest not in seen_dests:
                seen_dests.add(dest)
                args += ["--ro-bind", str(src), dest]
                if src.is_dir():
                    args += _mask_pkg_under(src, p)
    for src, dest in extra_ro:
        if src.exists() and dest not in seen_dests and not any(_is_within(Path(dest), Path(d)) for d in seen_dests):
            seen_dests.add(dest)
            args += ["--ro-bind", str(src), dest]
            if src.is_dir():
                args += _mask_pkg_under(src, Path(dest))
    if exe_symlink is not None:
        args += ["--symlink", str(exe_symlink[0]), exe_symlink[1]]
    for p in rw_binds:
        if p.exists():
            dest = str(p)
            if dest not in seen_dests:
                seen_dests.add(dest)
                args += ["--bind", dest, dest]
    args += _history_masks(rw_binds)

    if egress_sock_dir is not None:
        # no network interfaces in the jail; the only way out is the relay -> unix socket -> host allowlist proxy
        relay_py, relay_args = egress.jail_relay_prefix(egress_sock_dir)
        args += ["--unshare-net", *relay_args]
        inner_cmd = [*relay_py, *inner_cmd]
    args += ["--bind", str(workdir), str(workdir)]
    for dest in (*seen_dests, str(workdir)):  # last, because a later mount covers an earlier one
        if _is_within(keys, real := Path(dest).resolve()):
            keys.mkdir(mode=0o700, parents=True, exist_ok=True)  # or a key that is stored during the call could be read
            args += ["--tmpfs", str(Path(dest) / keys.relative_to(real)), "--remount-ro", str(Path(dest) / keys.relative_to(real))]
    args += ["--chdir", str(workdir), "--", *inner_cmd]
    return args


def _agent_seatbelt_cmd(
    cmd: list[str],
    workdir: Path,
    jail_dir: Path,
    ro_binds: Sequence[Path] = (),
    rw_binds: Sequence[Path] = (),
    proxy_port: int | None = None,
    services: Sequence[str] = (),
) -> list[str]:
    """The sandbox-exec command line of the macOS jail, with the policy of _agent_bwrap_cmd. Writes the profile to `jail_dir`,
    which the agent cannot open; its private temp directory is `jail_dir`/tmp."""
    canon = seatbelt.canonical
    workdir, home, exe = canon(workdir), canon(Path.home()), _resolve_command(cmd[0], workdir).absolute()
    real = canon(exe)
    venvs: list[Path] = []
    read = [real]
    interp = _shebang_interpreter(real)
    candidates = [exe, *([interp] if interp is not None and interp.exists() else [])]
    for c in candidates:
        if (c.parent.parent / "pyvenv.cfg").is_file():
            venvs.append(canon(c.parent.parent))
            read.append(canon(Path(sys.base_prefix)))
        app = c.resolve().parts[:3]
        if app[1:2] == ("Applications",) and app[-1].endswith(".app"):
            read.append(canon(Path(*app)))
    read += [canon(r) for r in _roots_for(exe, real, home)] + [canon(c) for c in candidates]
    read += [canon(p) for p in ro_binds if p.exists()]
    links = [link for p in (*candidates, *ro_binds, *rw_binds) if p.exists() for link, _ in _symlink_hops(p.absolute())]
    profile = seatbelt.agent_profile(
        workdir=workdir, tmp=canon(jail_dir / "tmp"), home=home, read=list(dict.fromkeys(read)), links=list(dict.fromkeys(links)),
        state=[canon(p) for p in rw_binds if p.exists()], history_dirs=HISTORY_DIRS, history_files=HISTORY_FILES,
        hidden=[canon(_REPO_ROOT)] if (_REPO_ROOT / "pyproject.toml").is_file() else [], secret=[canon(_key_dir())], venvs=venvs, package=[canon(_PKG_ROOT)],
        proxy_port=proxy_port, services=services, busy_ports=seatbelt.listening_ports() if "loopback" in services else None,
    )
    path = jail_dir / "profile.sb"
    path.write_text(profile, encoding="utf-8", errors="surrogateescape")
    return [seatbelt.SANDBOX_EXEC, "-f", str(path), str(exe), *cmd[1:]]


# Environment a CLI agent inherits: exact names or trailing-* prefixes. Everything else (GH_TOKEN, cloud keys, ...) is dropped.
# Each agent adds its own credentials through run_cli_ex(env_allow=...); NEVER_PASS_ENV is dropped even if an agent asks for it.
BASE_ENV_ALLOW: tuple[str, ...] = (
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "TMPDIR", "LANG", "LC_*", "TZ",
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_CONFIG_DIRS", "XDG_DATA_DIRS",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy", "all_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "REQUESTS_CA_BUNDLE",
)
NEVER_PASS_ENV: tuple[str, ...] = ("OLDPWD",)
NEVER_PASS_PREFIXES: tuple[str, ...] = ("ROBOCODER_HELDOUT_",)


def _env_allowed(name: str, patterns: Sequence[str]) -> bool:
    if name in NEVER_PASS_ENV or name.startswith(NEVER_PASS_PREFIXES):
        return False
    for p in patterns:
        if p in ("", "*"):
            raise ValueError(f"invalid env allow pattern {p!r}")
    return any(name.startswith(p[:-1]) if p.endswith("*") else name == p for p in patterns)


_CREDENTIAL_NAME = re.compile(r"KEY|TOKEN|SECRET|AUTH|PASSWORD|CREDENTIAL|CODE\Z", re.IGNORECASE)


def credential_values(agent: object) -> tuple[str, ...]:
    """Values of the credential variables this CLI agent may read from the environment, to redact them from its log text:
    many have no shape redact() knows. Values under 8 characters are flags, not credentials."""
    allow = getattr(agent, "env_allow", ())
    return tuple(v for k, v in os.environ.items() if len(v) >= 8 and _CREDENTIAL_NAME.search(k) and _env_allowed(k, allow))


def filtered_env(env_allow: Sequence[str], workdir: Path, source: dict[str, str] | None = None) -> dict[str, str]:
    patterns = (*BASE_ENV_ALLOW, *env_allow)
    for p in patterns:
        if p in ("", "*"):
            raise ValueError(f"invalid env allow pattern {p!r}")
    env = {k: v for k, v in (os.environ if source is None else source).items()
           if _env_allowed(k, patterns)}
    env["PWD"] = str(workdir)
    return env


def run_cli_ex(
    cmd: list[str],
    workdir: Path,
    timeout: float,
    *,
    jail: str = "auto",
    ro_binds: Sequence[Path] = (),
    rw_binds: Sequence[Path] = (),
    stdin_text: str | None = None,
    env_allow: Sequence[str] = (),
    egress_hosts: Sequence[str] | None = None,
    mac_services: Sequence[str] = (),
    stream: StreamLog | None = None,
    ro_sources: Mapping[Path, Path] = {},
    env_set: Mapping[str, str] = {},
) -> CliRun:
    """Like run_cli, but also returns the exit code. stdin_text, if given, is written to the agent's stdin. `mac_services` is what
    the CLI needs from macOS beyond files (seatbelt.SERVICES); it has no effect elsewhere. `stream` gets stdout while the CLI runs,
    and its text() is then the stdout in the output. `ro_sources` gives, for an entry of ro_binds, another directory to mount there
    (bwrap only). `env_set` are variables for the CLI, over those it inherits."""
    start = time.monotonic()
    workdir = Path(workdir).resolve()
    effective_jail = resolve_jail_mode(jail)
    if jail == "auto" and effective_jail == "none":
        # fail closed: an unjailed agent can `find /` and read every reference controller and task source
        status = agent_jail_status()
        return CliRun(False, 0.0, f"refusing to run the agent CLI without a filesystem jail: {status['problem']}, and --jail auto will not "
                                  f"silently fall back. {status['fix']}\n"
                                  "Last resort: --jail none runs the agent without isolation, so it can read the whole disk.",
                      failure=AgentFailure("no_jail"))
    # A D-Bus session bus can listen on an abstract socket, which is in reach when the jail shares the network of the host.
    if ("keychain" in mac_services if effective_jail == "seatbelt" else effective_jail == "bwrap" and egress_hosts is None):
        from robocoder.openrouter import whole_key_in_keychain
        if whole_key_in_keychain():
            return CliRun(False, time.monotonic() - start,
                          "refusing to run the agent CLI: an older version of robocoder left your whole OpenRouter key in the keychain, where the "
                          "agent could read it, and it could not be moved. Unlock the keychain and try again, or press Disconnect on the New run page. With "
                          "ROBOCODER_KEYCHAIN=off, delete the item robocoder/openrouter in the keychain yourself.",
                          failure=AgentFailure("whole_key"))
    env = {**filtered_env(env_allow, workdir), **env_set}
    proxy: egress.EgressProxy | None = None
    sock_dir: str | None = None
    jail_dir: str | None = None
    out_f = tempfile.TemporaryFile()
    err_f = tempfile.TemporaryFile()
    in_f = None
    try:
        if egress_hosts is not None:
            clash = sorted(k for k, v in env.items() if k in egress.PROXY_VARS and v)
            if clash:
                return CliRun(False, time.monotonic() - start,
                              f"egress refused: {', '.join(clash)} is set in the environment and robocoder would have to overwrite it "
                              "to enforce the agent's egress allowlist. Unset it, or run with --egress off to keep your proxy.",
                              failure=AgentFailure("proxy_set"))
            if effective_jail == "bwrap":
                sock_dir = egress.make_socket_dir()
                proxy = egress.EgressProxy(egress_hosts, unix_path=os.path.join(sock_dir, "proxy.sock"))
                env.update(egress.proxy_env(egress.RELAY_PORT))
            else:
                proxy = egress.EgressProxy(egress_hosts, tcp=True)
                env.update(egress.proxy_env(proxy.tcp_port))

        if stdin_text is not None:
            in_f = tempfile.TemporaryFile()
            in_f.write(stdin_text.encode())
            in_f.flush()
            in_f.seek(0)
        try:
            spawn_cmd = cmd
            if effective_jail == "bwrap":
                spawn_cmd = _agent_bwrap_cmd(cmd, workdir, ro_binds=ro_binds, rw_binds=rw_binds, egress_sock_dir=sock_dir, ro_sources=ro_sources)
            elif effective_jail == "seatbelt":
                jail_dir = tempfile.mkdtemp(prefix="robocoder-jail-", dir="/tmp")  # short: a unix socket path has at most 104 bytes
                env["TMPDIR"] = env["CLAUDE_CODE_TMPDIR"] = os.path.realpath(os.path.join(jail_dir, "tmp"))
                os.mkdir(env["TMPDIR"])
                spawn_cmd = _agent_seatbelt_cmd(cmd, workdir, Path(jail_dir), ro_binds=ro_binds, rw_binds=rw_binds,
                                                proxy_port=proxy.tcp_port if proxy is not None else None, services=mac_services)
            proc = subprocess.Popen(
                spawn_cmd,
                cwd=workdir,
                env=env,
                stdin=subprocess.DEVNULL if in_f is None else in_f,
                stdout=out_f,
                stderr=err_f,
                start_new_session=True,
            )
        except OSError as exc:
            return CliRun(False, time.monotonic() - start, f"agent command not found or not runnable: {exc}",
                          failure=AgentFailure("not_found"))

        def collect() -> tuple[str, str]:
            out_f.seek(0)
            err_f.seek(0)
            if stream is not None:
                return "", err_f.read().decode(errors="replace")
            return out_f.read().decode(errors="replace"), err_f.read().decode(errors="replace")

        streamed = 0

        def pump(end: float = math.inf) -> None:
            nonlocal streamed
            while time.monotonic() < end and (data := os.pread(out_f.fileno(), 1 << 20, streamed)):  # pread: the CLI writes at the offset of this same open file
                streamed += len(data)
                stream.feed(data)

        def wait() -> None:
            end = time.monotonic() + timeout
            while True:
                try:
                    proc.wait(timeout=max(0.0, min(STREAM_POLL_S, end - time.monotonic())))
                    return
                except subprocess.TimeoutExpired:
                    if streamed < STREAM_LIVE_MAX:
                        pump(end)
                    if time.monotonic() >= end:
                        raise

        timed_out = False
        try:
            if stream is None:
                proc.wait(timeout=timeout)
            else:
                wait()
        except subprocess.TimeoutExpired:
            timed_out = True
        except BaseException:
            _kill_group(proc.pid)
            proc.wait()
            raise
        _kill_group(proc.pid)  # background children must not outlive the call
        if timed_out:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        stdout, stderr = collect()
        if stream is not None:
            if (extra := os.fstat(out_f.fileno()).st_size - streamed - STREAM_BACKLOG) > 0:  # a flood: keep the start and the end
                streamed += extra
                stream.skip(extra)
            pump()
            stream.close()
            stdout = stream.text()
        out = stdout + (STDERR_MARK + "\n" + stderr if stderr else "")
        blocked = tuple(dict.fromkeys(proxy.denied)) if proxy is not None else ()
        if timed_out:
            return CliRun(False, time.monotonic() - start, f"{out}\n--- timed out after {timeout:.0f} s ---", None,
                          AgentFailure("timeout", limit_s=timeout, blocked_hosts=blocked))
        return CliRun(proc.returncode == 0, time.monotonic() - start, out, proc.returncode,
                      None if proc.returncode == 0 else AgentFailure(exit_code=proc.returncode, blocked_hosts=blocked))
    finally:
        if stream is not None:
            stream.close()
        out_f.close()
        err_f.close()
        if in_f is not None:
            in_f.close()
        if proxy is not None:
            proxy.close()
        if sock_dir is not None:
            shutil.rmtree(sock_dir, ignore_errors=True)
        if jail_dir is not None:
            shutil.rmtree(jail_dir, ignore_errors=True)


def run_cli(
    cmd: list[str],
    workdir: Path,
    timeout: float,
    *,
    jail: str = "auto",
    ro_binds: Sequence[Path] = (),
    rw_binds: Sequence[Path] = (),
    stdin_text: str | None = None,
    env_allow: Sequence[str] = (),
    egress_hosts: Sequence[str] | None = None,
) -> tuple[bool, float, str]:
    """Runs a CLI agent in workdir. Returns (ok, seconds, stdout plus stderr text)."""
    run = run_cli_ex(cmd, workdir, timeout, jail=jail, ro_binds=ro_binds, rw_binds=rw_binds, stdin_text=stdin_text,
                     env_allow=env_allow, egress_hosts=egress_hosts)
    return run.ok, run.seconds, run.output


_TAIL_MARKERS_RE = re.compile(r"(?:\n|\A)" + re.escape(ROBOCODER_MARK) + r"[^\n]*(?:\n[ \t]*)*\Z")
_TIMEOUT_SUFFIX_RE = re.compile(r"\n--- timed out after [\d.]+ ?s ---\s*\Z")


def split_agent_log(log: str) -> tuple[str, str, list[str], bool]:
    """Splits an agent.log into (stdout, stderr, robocoder marker lines, timed_out).

    Log layout: stdout [+ STDERR_MARK + "\\n" + stderr] [+ timeout suffix from run_cli_ex] [+ robocoder marker
    lines appended by an adapter]. Only that trailing structure is stripped, so text inside stderr that merely
    looks like a marker is kept. stderr is "" when absent."""
    markers = [line for line in log.splitlines() if line.startswith(ROBOCODER_MARK)]
    body, timed_out = log, False
    while True:
        m = _TAIL_MARKERS_RE.search(body)
        if m:
            body = body[:m.start()]
            continue
        m = _TIMEOUT_SUFFIX_RE.search(body)
        if m and not timed_out:
            body, timed_out = body[:m.start()], True
            continue
        break
    stdout, sep, stderr = body.partition(STDERR_MARK)
    if sep and stderr.startswith("\n"):
        stderr = stderr[1:]
    return stdout, stderr, markers, timed_out


NON_JSON_SCAN_CHARS = 4096
LIMIT_WINDOW_CHARS = 16384
STREAM_POLL_S = 0.2
STREAM_LIVE_MAX = 64 << 20  # bytes of stdout that are read while the CLI runs
STREAM_BACKLOG = 32 << 20  # and after it ended; of more, only the end is read


def is_stream_event(doc: Any) -> bool:
    """An event of `agy --output-format stream-json`."""
    return isinstance(doc, dict) and doc.get("event") in ("init", "step_update", "result")


def is_message_event(doc: Any) -> bool:
    """An event of `grok --output-format streaming-messages-json`, which has the format of Claude Code's stream-json."""
    return isinstance(doc, dict) and doc.get("type") in ("system", "assistant", "user", "result") and isinstance(doc.get("session_id"), str)


def _stream_documents(stdout: str) -> list[dict] | None:
    """The events of an agy or grok stream, each agy `result` event as its payload (the document of --output-format json); None for any
    other text. A line that is not JSON is skipped: the last one is cut when the call is killed."""
    found = False
    docs: list[dict] = []
    for line in stdout.splitlines():
        try:
            doc = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(doc, dict):
            found = found or is_stream_event(doc) or is_message_event(doc) and doc["type"] != "result"  # alone, that is the document of claude
            docs.append(doc["result"] if doc.get("event") == "result" and isinstance(doc.get("result"), dict) else doc)
    return docs if found else None


def result_documents(stdout: str) -> list[dict] | None:
    """JSON object(s) in stdout (one document, or concatenated/line-delimited ones); None when stdout is not JSON.
    For an event stream see _stream_documents."""
    if stream := _stream_documents(stdout):
        return stream
    decoder = json.JSONDecoder()
    text, pos, docs = stdout.strip(), 0, []
    while pos < len(text):
        try:
            doc, pos = decoder.raw_decode(text, pos)
        except ValueError:
            return None
        docs.append(doc)
        while pos < len(text) and text[pos].isspace():
            pos += 1
    flat: list[dict] = []
    for d in docs:
        flat += [i for i in d if isinstance(i, dict)] if isinstance(d, list) else [d] if isinstance(d, dict) else []
    return flat or None


def model_from_output(stdout: str) -> str | None:
    """The model a CLI reports in its JSON output: a top-level "model", else the `modelUsage` key (claude -p
    --output-format json) that produced the most output tokens. None when stdout is not JSON or names no model."""
    docs = result_documents(stdout.split(STDERR_MARK)[0])
    if not docs:
        return None
    for doc in docs:
        m = doc.get("model")
        if isinstance(m, str) and m.strip():
            return m.strip()
    for doc in docs:
        usage = doc.get("modelUsage")
        if isinstance(usage, dict) and usage:
            def out_tokens(item):
                v = item[1].get("outputTokens") if isinstance(item[1], dict) else None
                return v if isinstance(v, (int, float)) else 0
            name = max(usage.items(), key=out_tokens)[0]
            if isinstance(name, str) and name:
                return name
    return None


FAILURE_SUMMARY_CHARS = 500
_CONTROL_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def _document_error(doc: dict) -> str:
    """The error text of one JSON document of a CLI (claude is_error, codex error events, agy status), "" when it is not an error."""
    status = "SUCCESS" if "type" in doc else str(doc.get("status") or "SUCCESS")  # agy; events of other CLIs have a type
    failed = doc.get("is_error") or doc.get("error") or doc.get("type") == "error" or status.upper() != "SUCCESS"
    if failed and isinstance(errors := doc.get("errors"), list) and errors:  # grok, and newer claude versions
        return "; ".join(map(str, errors)).strip()
    value = next((doc[k] for k in ("result", "error", "message", "response") if doc.get(k)), "") if failed else ""
    if isinstance(value, dict) and isinstance(value.get("message"), str):
        value = value["message"]
    return str(value).strip()


def agent_failure_summary(log: str, limit: int = FAILURE_SUMMARY_CHARS) -> str:
    """One short, human-readable reason a CLI call failed, taken from an (already redacted) agent.log.

    The stderr tail and the error documents of JSON stdout (last, so that a long stderr cannot push them out), else the
    tail of non-JSON stdout. "" when the log says nothing."""
    stdout, stderr, _, timed_out = split_agent_log(log)
    docs = result_documents(stdout)
    errors = [t for t in map(_document_error, docs or ()) if t]
    text = "\n".join(x for x in (stderr.strip(), *errors) if x)
    if not text and docs is None:
        text = stdout.strip()
    text = _CONTROL_RE.sub("", text)  # no terminal escapes / control bytes in records, FEEDBACK.md or CLI output
    if len(text) > limit:
        text = "..." + text[-limit:]
    if timed_out:
        text = (text + "\n" if text else "") + "(call timed out)"
    return text
