"""The macOS jail of the agent CLI: a Seatbelt profile (SBPL) for /usr/bin/sandbox-exec, in place of the bwrap jail of Linux.

Pure text generation apart from looking at the paths it names, so it is tested on every platform. Everything is denied unless a
rule allows it. In SBPL the last matching rule wins, so the order of the blocks in agent_profile() is part of the policy.
What it does not do as well as bwrap is listed in docs/ARCHITECTURE.md ("macOS jail").
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable, Sequence

SANDBOX_EXEC = "/usr/bin/sandbox-exec"  # never looked up in PATH
SERVICES = ("keychain", "trustd", "loopback")  # what an adapter can ask for beyond files, see agent_profile()
MAX_HISTORY_ENTRIES = 1500  # sandbox-exec needs about 3 s to load this many, and four times that for twice as many

_SYSTEM_READ = (
    "/usr", "/bin", "/sbin", "/System/Library", "/System/Cryptexes", "/System/Volumes/Preboot/Cryptexes",
    "/Library/Apple", "/Library/Developer/CommandLineTools",
    "/private/etc/ssl", "/private/etc/paths.d", "/private/var/db/timezone", "/private/var/db/dyld", "/private/var/select",
)
_SYSTEM_FILES = (
    "/", "/etc", "/tmp", "/var", "/dev/null", "/dev/zero", "/dev/random", "/dev/urandom", "/dev/fd",
    "/private/etc/hosts", "/private/etc/resolv.conf", "/private/var/run/resolv.conf", "/private/etc/passwd", "/private/etc/group",
    "/private/etc/protocols", "/private/etc/services", "/private/etc/localtime", "/private/etc/shells", "/private/etc/paths",
    "/private/etc/profile", "/private/etc/bashrc", "/private/etc/zshenv", "/private/etc/zprofile", "/private/etc/zshrc",
    "/private/var/db/xcode_select_link", "/Library/Preferences/.GlobalPreferences.plist",
)
# Not all of kern.*: kern.procargs2 holds the arguments and environment of the user's other processes.
_SYSCTL = (
    "kern.argmax", "kern.bootargs", "kern.boottime", "kern.hostname", "kern.iossupportversion", "kern.maxfiles", "kern.maxfilesperproc", "kern.maxproc", "kern.ngroups",
    "kern.osproductversion", "kern.osrelease", "kern.ostype", "kern.osvariant_status", "kern.osversion", "kern.secure_kernel",
    "kern.sysv.semmns", "kern.tcsm_available", "kern.tcsm_enable", "kern.usrstack64", "kern.version", "kern.willshutdown",
    "machdep.ptrauth_enabled", "security.mac.lockdown_mode_state", "sysctl.proc_cputype", "sysctl.proc_native", "sysctl.proc_translated", "vm.loadavg",
)
_SYSCTL_PREFIXES = ("hw.", "machdep.cpu.", "net.routetable.")
_MACH = ("com.apple.system.opendirectoryd.libinfo", "com.apple.system.opendirectoryd.membership", "com.apple.system.notification_center",
         "com.apple.system.logger", "com.apple.logd", "com.apple.bsd.dirhelper")
_TRUSTD = ("com.apple.trustd", "com.apple.trustd.agent")


def quote(text: str | os.PathLike[str]) -> str:
    """An SBPL string. ValueError for what cannot be written safely in one."""
    s = os.fspath(text)
    if any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) < 0xE000 for c in s) or len(os.fsencode(s)) > 1000:
        raise ValueError(f"path cannot be used in a Seatbelt profile: {s!r}")
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _regex(prefix: Path, tail: str) -> str:
    """A regex filter for paths that start with `prefix` followed by the pattern `tail`."""
    quote(prefix)
    if '"' in str(prefix):
        raise ValueError(f"path cannot be used in a Seatbelt regex: {str(prefix)!r}")
    return '(regex #"^' + re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", str(prefix)) + tail + '")'


def canonical(path: Path) -> Path:
    """The path as the kernel names it: links resolved and, on a Mac, in the stored upper and lower case. Seatbelt compares with that."""
    real = os.path.realpath(path)
    if sys.platform == "darwin":
        import fcntl
        try:
            fd = os.open(real, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            return Path(real)
        try:
            return Path(os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0", 1)[0]))
        except OSError:
            pass
        finally:
            os.close(fd)
    return Path(real)


def listening_ports() -> set[int] | None:
    """TCP ports on which some program of this Mac listens now; None when that cannot be found out."""
    try:
        run = subprocess.run(["/usr/sbin/netstat", "-an", "-p", "tcp"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_listening(run.stdout) if run.returncode == 0 else None


def parse_listening(text: str) -> set[int]:
    rows = (line.split() for line in text.splitlines() if "LISTEN" in line)
    return {int(p) for r in rows if len(r) > 3 and (p := r[3].rpartition(".")[2]).isdigit()}


def _rule(action: str, ops: str, filters: Iterable[str]) -> list[str]:
    lines = list(dict.fromkeys(filters))
    return [f"({action} {ops}", *(f"  {f}" for f in lines), ")"] if lines else []


def _sub(p: str | Path) -> str:
    return f"(subpath {quote(p)})"


def _lit(p: str | Path) -> str:
    return f"(literal {quote(p)})"


def _tree(p: Path) -> str:
    return _sub(p) if p.is_dir() else _lit(p)


def _entries(directory: Path) -> list[Path]:
    """What is in a directory. Directories named by a number are opened up: Codex keeps its sessions as sessions/2026/12/29/<file>."""
    out: list[Path] = []
    for name in sorted(os.listdir(directory)):
        e = directory / name
        out += _entries(e) if name.isdigit() and len(name) <= 4 and e.is_dir() and not e.is_symlink() else [e]
    return out


def _history(state: Sequence[Path], dirs: Sequence[str], files: Sequence[str]) -> tuple[list[Path], list[Path]]:
    """What earlier sessions left in the state directories: (entries to close, directories to close for reading only).

    Seatbelt cannot put an empty directory over a full one, so each entry that exists now is closed by name, and the CLI can still
    add its own. A directory with too many entries is closed for reading as a whole: the CLI can write there but not read back."""
    closed = [canonical(root / name) for root in state for name in files if (root / name).is_file()]
    unread: list[Path] = []
    found: list[tuple[int, Path, list[Path]]] = []
    for real in dict.fromkeys(canonical(root / name) for root in state for name in dirs if (root / name).is_dir()):
        try:
            entries = _entries(real)
            for e in entries:
                quote(e)
        except (OSError, ValueError):
            unread.append(real)
        else:
            found.append((len(entries), real, entries))
    for n, real, entries in sorted(found, key=lambda f: f[:2]):  # the small ones first, so that few directories are closed as a whole
        if len(closed) + n > MAX_HISTORY_ENTRIES:
            unread.append(real)
        else:
            closed += entries
    return closed, unread


def agent_profile(
    *,
    workdir: Path,
    tmp: Path,
    home: Path,
    read: Sequence[Path] = (),
    links: Sequence[Path] = (),
    state: Sequence[Path] = (),
    history_dirs: Sequence[str] = (),
    history_files: Sequence[str] = (),
    hidden: Sequence[Path] = (),
    secret: Sequence[Path] = (),
    venvs: Sequence[Path] = (),
    package: Sequence[Path] = (),
    proxy_port: int | None = None,
    services: Sequence[str] = (),
    busy_ports: Iterable[int] | None = None,
) -> str:
    """The profile of one agent call. All paths must be canonical().

    `read`: read-only (the CLI's install and settings); `links`: links on the way to them; `state`: read and write; `hidden`: closed
    although a tree above may be open (the robocoder checkout), except `venvs` in it; `secret`: closed even inside the workdir; `package`: closed everywhere. `proxy_port`: the
    only address the agent can connect to; None is an open network. `services`: "keychain" (the login keychain), "trustd" (certificate
    checks of macOS), "loopback" (listen on this Mac and connect to its own ports, not to the `busy_ports` that others listen on)."""
    if unknown := set(services) - set(SERVICES):
        raise ValueError(f"unknown macOS jail service: {', '.join(sorted(unknown))}")
    keychain = "keychain" in services
    chains = home / "Library" / "Keychains"
    mach = [*_MACH]
    system_files = [*_SYSTEM_FILES]
    sysctl = [*_SYSCTL]
    if keychain:
        sysctl.append("security.mac.sandbox.sentinel")  # without it macOS refuses every change to a keychain
        mach += ["com.apple.SecurityServer", "com.apple.securityd.xpc"]
        system_files += ["/Library/Preferences/com.apple.security.plist", "/Library/Keychains/System.keychain",
                         str(home / "Library" / "Preferences" / "com.apple.security.plist"), str(chains)]
    if "trustd" in services or proxy_port is None:
        mach += _TRUSTD
    if proxy_port is None:
        mach += ["com.apple.SystemConfiguration.configd", "com.apple.SystemConfiguration.DNSConfiguration"]

    out = [
        "(version 1)",
        "(deny default)",
        "(allow process-fork)",
        "(allow process-info* (target same-sandbox))",
        "(allow signal (target same-sandbox))",
        "(allow ipc-posix-sem)",
        '(allow ipc-posix-shm-read* (ipc-posix-name "apple.shm.notification_center"))',
        "(allow pseudo-tty)",
        '(allow file-read* file-write* file-ioctl (literal "/dev/ptmx"))',
        '(allow file-read* file-write* file-ioctl (require-all (regex #"^/dev/ttys[0-9]+$") (extension "com.apple.sandbox.pty")))',
        '(allow file-write-data file-ioctl (literal "/dev/null") (literal "/dev/zero"))',
        '(allow file-read* file-write-data (regex #"^/dev/fd/[0-9]+$"))',
        *_rule("allow", "sysctl-read", [*(f"(sysctl-name {quote(n)})" for n in sysctl), *(f"(sysctl-name-prefix {quote(n)})" for n in _SYSCTL_PREFIXES)]),
        *_rule("allow", "mach-lookup", [f"(global-name {quote(n)})" for n in mach]),
    ]

    # Files. Later rules win: open, then close again, then the directory of this attempt.
    out += _rule("allow", "file-read*", [*(_lit(p) for p in system_files), *(_lit(p) for p in links)])
    out += _rule("allow", "file-read* file-map-executable process-exec*", [*(_sub(p) for p in _SYSTEM_READ), *(_tree(p) for p in read)])
    beside = []  # a CLI replaces its settings file through a new file beside it, and locks it with another
    for p in state:
        if not p.is_dir():
            try:
                beside.append(_regex(p, r"\.([^/]*\.)?(lock|tmp)([.][^/]*|/.*)?$"))
            except ValueError:
                pass  # it can still write the file in place
    out += _rule("allow", "file-read* file-write* file-map-executable process-exec*", [*(_tree(p) for p in state), *beside])
    if keychain:
        out += _rule("allow", "file-read* file-write*", [
            _lit(chains / "login.keychain-db"), _regex(chains, r"/login\.keychain-db\.sb-[^/]*$"), _regex(chains, r"/\.fl[0-9A-F]+$"),
            '(regex #"^/private/var/folders/[^/]+/[^/]+/C/mds(/|$)")', '(regex #"^/private/var/db/mds(/|$)")'])
        out.append('(allow ipc-posix-shm-read* ipc-posix-shm-write* (ipc-posix-name "com.apple.AppleDatabaseChanged"))')  # how writers tell the others
    past, unread = _history(state, history_dirs, history_files)
    everything = "file-read* file-write* file-map-executable process-exec*"
    out += _rule("deny", "file-read* file-write*", [_sub(p) for p in past])
    out += _rule("deny", "file-read-data file-write-unlink", [_sub(p) for p in unread])
    out += _rule("deny", everything, [_sub(p) for p in hidden])
    out += _rule("allow", "file-read* file-map-executable process-exec*", [_sub(p) for p in venvs])
    out += _rule("deny", everything, ['(regex #"/(site|dist)-packages/robocoder(/|$)")', *(_sub(p) for p in package)])
    out += _rule("allow", everything, [_sub(workdir), _sub(tmp)])
    out += _rule("deny", everything, [_sub(p) for p in secret])
    parents = [a for p in (*read, *links, *state, *venvs, workdir, tmp, *([chains] if keychain else [])) for a in p.parents]
    out += _rule("allow", "file-read-metadata", [_lit(p) for p in (*parents, "/System", "/Library", "/private/etc", "/private/var/db")])
    # A closed path must not become readable by moving a directory above it to another name.
    out += _rule("deny", "file-write-unlink", [_lit(a) for p in (*past, *unread, *hidden, *package, *secret) for a in p.parents
                                              if any(a.is_relative_to(s) for s in (*state, *([workdir] if p in secret else [])))])

    # Network. No DNS either, unless it is open: the proxy looks names up.
    out += [f"(allow network-bind (local unix-socket {_sub(tmp)}))", f"(allow network-outbound (remote unix-socket {_sub(tmp)}))"]
    if proxy_port is None:
        out += ['(allow network-outbound (remote ip) (literal "/private/var/run/mDNSResponder"))',
                "(allow network-bind (local ip))", "(allow network-inbound (local ip))"]
    else:
        if "loopback" in services and busy_ports is not None:
            out += ['(allow network-bind (local ip "localhost:*"))', '(allow network-inbound (local ip "localhost:*"))',
                    '(allow network-outbound (remote tcp "localhost:*"))']
            out += _rule("deny", "network-outbound", [f'(remote ip "localhost:{int(p)}")' for p in sorted(set(busy_ports))])
        out += [f'(allow network-outbound (remote tcp "localhost:{int(proxy_port)}"))']
    return "\n".join(out) + "\n"
