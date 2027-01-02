"""Agent egress control: an allowlisting HTTP CONNECT proxy plus an in-jail relay.

Under `--jail bwrap` the agent CLI runs in a network namespace with no interfaces. The only way out is the relay
below: a loopback TCP listener inside the jail that forwards bytes to a unix socket (bind-mounted from the host)
served by `EgressProxy`, which only tunnels CONNECT requests to allowlisted `host[:port]` entries (default port 443).
Under `--jail seatbelt` (macOS) the proxy listens on host loopback and the profile lets the agent connect to that port only.
Without a jail the proxy listens on host loopback and is only advertised through HTTPS_PROXY (advisory: a CLI that
ignores the variable is not blocked); provenance records which of the two applied. Stdlib only: this file is also run
inside the jail as the relay (`python egress.py RELAY_SOCKET -- cmd ...`).
"""
from __future__ import annotations

import os
import socket
import socketserver
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Sequence

RELAY_PORT = 3128
JAIL_SOCKET_DIR = "/run/robocoder-egress"
JAIL_RELAY_PATH = "/robocoder/egress.py"
_MAX_HEADER = 16384
HEADER_DEADLINE = 30.0  # total seconds to receive the CONNECT request head
IDLE_TIMEOUT = 300.0  # seconds a tunnel may stay silent in both directions before the proxy drops it
MAX_TUNNELS = 32  # concurrent tunnels per proxy (one proxy per agent call); more get 503
MAX_TUNNEL_BYTES = 2 * 1024**3  # bytes relayed per tunnel (both directions) before it is cut

# Model API hosts per built-in adapter. TOML agents declare `[egress] hosts = [...]`.
# TODO: verify against a real run of each CLI (auth/telemetry hosts differ by login method).
DEFAULT_HOSTS: dict[str, tuple[str, ...]] = {
    "claude": ("api.anthropic.com",),
    "agy": ("generativelanguage.googleapis.com", "cloudcode-pa.googleapis.com", "daily-cloudcode-pa.googleapis.com",
            "oauth2.googleapis.com", "www.googleapis.com", "accounts.google.com"),
    "grok": ("cli-chat-proxy.grok.com",),  # not auth.x.ai: the jail has no refresh token (agents/grok.py)
}


def normalize_entry(entry: str) -> tuple[str, int]:
    host, sep, port = entry.strip().lower().rpartition(":")
    if not sep or not port.isdigit() or "]" in port:
        host, port = entry.strip().lower(), "443"
    return host.strip("[]").rstrip("."), int(port)


class EgressProxy:
    """Allowlist CONNECT proxy. `unix_path` serves the jail relay; `tcp=True` serves host loopback (advisory mode)."""

    def __init__(self, hosts: Sequence[str], unix_path: str | None = None, tcp: bool = False, *,
                 idle_timeout: float = IDLE_TIMEOUT, max_tunnels: int = MAX_TUNNELS, max_bytes: int = MAX_TUNNEL_BYTES) -> None:
        self.idle_timeout = idle_timeout
        self.max_tunnels = max_tunnels
        self.max_bytes = max_bytes
        self.active_tunnels = 0
        self.allowed = {normalize_entry(h) for h in hosts if h.strip()}
        self.denied: list[str] = []
        self.allowed_hits: list[str] = []
        self._lock = threading.Lock()
        self._servers: list[socketserver.BaseServer] = []
        self.tcp_port: int | None = None
        proxy = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                proxy._serve(self.request)

        class UServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        class TServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
            daemon_threads = True
            allow_reuse_address = True

        if unix_path:
            self._servers.append(UServer(unix_path, Handler))
            os.chmod(unix_path, 0o600)
        if tcp:
            srv = TServer(("127.0.0.1", 0), Handler)
            self.tcp_port = srv.server_address[1]
            self._servers.append(srv)
        for s in self._servers:
            threading.Thread(target=s.serve_forever, daemon=True).start()

    def close(self) -> None:
        for s in self._servers:
            s.shutdown()
            s.server_close()

    def _serve(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(30)
            buf = b""
            deadline = time.monotonic() + HEADER_DEADLINE
            while b"\r\n\r\n" not in buf and len(buf) < _MAX_HEADER:
                if time.monotonic() > deadline:
                    return  # slow-loris: the whole request line must arrive within HEADER_DEADLINE
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf += chunk
            head, _, rest = buf.partition(b"\r\n\r\n")
            parts = head.split(b"\r\n", 1)[0].decode("latin-1").split()
            if len(parts) != 3 or parts[0].upper() != "CONNECT":
                self._reply(conn, "405 Method Not Allowed")
                return
            target = parts[1]
            host, sep, port = target.rpartition(":")
            if not sep or not (port.isascii() and port.isdigit()) or len(port) > 5 or int(port) > 65535:
                self._reply(conn, "400 Bad Request")
                return
            key = (host.strip("[]").lower().rstrip("."), int(port))
            if key not in self.allowed:
                with self._lock:
                    self.denied.append(f"{key[0]}:{key[1]}")
                self._reply(conn, "403 Forbidden (host not in agent egress allowlist)")
                return
            with self._lock:
                if self.active_tunnels >= self.max_tunnels:
                    full = True
                else:
                    full = False
                    self.active_tunnels += 1
            if full:
                self._reply(conn, "503 Service Unavailable (too many concurrent tunnels)")
                return
            try:
                try:
                    up = socket.create_connection(key, timeout=15)
                except OSError:
                    self._reply(conn, "502 Bad Gateway")
                    return
                with self._lock:
                    self.allowed_hits.append(f"{key[0]}:{key[1]}")
                try:
                    conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                    if rest:
                        up.sendall(rest)
                except OSError:
                    up.close()
                    raise
                _pipe(conn, up, idle=self.idle_timeout, max_bytes=self.max_bytes)
            finally:
                with self._lock:
                    self.active_tunnels -= 1
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def _reply(conn: socket.socket, status: str) -> None:
        body = status.encode()
        conn.sendall(b"HTTP/1.1 " + body + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")


def _pipe(a: socket.socket, b: socket.socket, idle: float | None = None, max_bytes: int | None = None) -> None:
    """Copies both directions until both sides close, `idle` seconds pass with no data either way, or max_bytes are relayed.

    Two pump threads (no select(): it breaks on fds >= 1024, and one blocked sendall must not stall the other direction)."""
    state = {"last": time.monotonic(), "moved": 0, "stop": False}
    tick = 1.0 if idle is None else max(0.05, min(1.0, idle / 4))

    def pump(src: socket.socket, dst: socket.socket) -> None:
        src.settimeout(tick)
        try:
            while not state["stop"]:
                try:
                    data = src.recv(65536)
                except socket.timeout:
                    if idle is not None and time.monotonic() - state["last"] > idle:
                        state["stop"] = True
                    continue
                if not data:
                    try:
                        dst.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    return
                state["last"] = time.monotonic()
                view = memoryview(data)
                while view and not state["stop"]:
                    try:
                        sent = dst.send(view)
                    except socket.timeout:
                        if idle is not None and time.monotonic() - state["last"] > idle:
                            state["stop"] = True
                        continue
                    if sent == 0:
                        state["stop"] = True
                        return
                    state["last"] = time.monotonic()
                    state["moved"] += sent
                    view = view[sent:]
                if max_bytes is not None and state["moved"] >= max_bytes:
                    state["stop"] = True
        except OSError:
            state["stop"] = True

    t = threading.Thread(target=pump, args=(b, a), daemon=True)
    t.start()
    pump(a, b)
    t.join()
    for s in (a, b):
        try:
            s.close()
        except OSError:
            pass


def make_socket_dir() -> str:
    return tempfile.mkdtemp(prefix="robocoder-egress-")


# ------------------------------------------------------------------ policy / provenance


def hosts_for(agent: Any) -> tuple[str, ...] | None:
    """Allowlist for an agent, or None when egress is not restricted (--egress off). No declared hosts gives () = deny all."""
    if getattr(agent, "egress", "allowlist") == "off":
        return None
    name = getattr(agent, "name", "")
    cfg = getattr(agent, "config", None)
    if cfg is not None:
        return tuple(getattr(cfg, "egress_hosts", ()) or ())  # () = nothing allowed: fail closed, never open
    return DEFAULT_HOSTS.get(name, ())


ENFORCEMENT = {"bwrap": "netns", "seatbelt": "seatbelt"}  # jails that leave the proxy as the only way out


def policy_record(agent: Any, effective_jail: str) -> dict[str, Any]:
    """What provenance stores: mode, enforcement ('netns' under bwrap, 'seatbelt' on macOS, else advisory 'env-only') and the hosts."""
    if getattr(agent, "name", "") == "scripted":
        return {"mode": "none", "reason": "scripted agent makes no network calls"}
    if getattr(agent, "egress", "allowlist") == "off":
        return {"mode": "off", "reason": "--egress off"}
    hosts = hosts_for(agent) or ()
    rec: dict[str, Any] = {"mode": "allowlist", "enforcement": ENFORCEMENT.get(effective_jail, "env-only"), "hosts": sorted(hosts)}
    if not hosts:
        rec["reason"] = "agent declares no egress hosts: all network access denied (add [egress] hosts or use --egress off)"
    return rec


PROXY_VARS = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy")


def proxy_env(port: int) -> dict[str, str]:
    url = f"http://127.0.0.1:{port}"
    return {"HTTPS_PROXY": url, "HTTP_PROXY": url, "https_proxy": url, "http_proxy": url,
            "ALL_PROXY": url, "all_proxy": url, "NO_PROXY": "", "no_proxy": ""}


# ------------------------------------------------------------------ in-jail relay


def jail_relay_prefix(sock_dir: str) -> tuple[list[str], list[str]]:
    """(argv prefix, bwrap args) that run the agent command behind the in-jail relay (system python3 from /usr)."""
    sock = f"{JAIL_SOCKET_DIR}/proxy.sock"
    bwrap_args = ["--ro-bind", str(Path(__file__).resolve()), JAIL_RELAY_PATH, "--bind", sock_dir, JAIL_SOCKET_DIR]
    return ["/usr/bin/python3", "-S", JAIL_RELAY_PATH, sock, "--"], bwrap_args


def run_relay(sock_path: str, cmd: list[str]) -> None:
    """Binds 127.0.0.1:RELAY_PORT, forks a child that forwards each connection to the unix socket, execs cmd in the parent."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", RELAY_PORT))
    srv.listen(64)

    def handle(c: socket.socket) -> None:
        u = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            u.connect(sock_path)
        except OSError:
            u.close()
            c.close()
            return
        _pipe(c, u)
        c.close()

    if os.fork() == 0:  # relay child: dies with the jail (pid namespace) or when the harness kills the process group
        try:
            import ctypes
            ctypes.CDLL(None).prctl(1, 9)  # PR_SET_PDEATHSIG, SIGKILL
        except Exception:
            pass
        while True:
            c, _ = srv.accept()
            threading.Thread(target=handle, args=(c,), daemon=True).start()
    srv.close()
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    argv = sys.argv[1:]
    if len(argv) < 3 or argv[1] != "--":
        sys.exit("usage: egress.py RELAY_SOCKET -- cmd ...")
    run_relay(argv[0], argv[2:])
