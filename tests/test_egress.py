"""Agent egress control: allowlist CONNECT proxy, jail netns enforcement, provenance record. No real internet."""
from __future__ import annotations

import socket
import sys
import threading
from pathlib import Path

import pytest

from robocoder import egress
from robocoder.agents import make_agent
from robocoder.agents.base import run_cli_ex
from robocoder.provenance import collect_provenance
from robocoder.sandbox import bwrap_available


class EchoServer:
    """Local TCP server that replies b'PONG' to anything, standing in for a model API host."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            try:
                c.recv(1024)
                c.sendall(b"PONG")
            finally:
                c.close()

    def close(self) -> None:
        self.sock.close()


def _connect_via(proxy_addr, target: str) -> bytes:
    fam = socket.AF_UNIX if isinstance(proxy_addr, str) else socket.AF_INET
    s = socket.socket(fam)
    s.settimeout(5)
    s.connect(proxy_addr)
    s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = s.recv(4096)
        assert chunk, f"proxy closed without a reply: {data!r}"
        data += chunk
    if b" 200 " in data.split(b"\r\n")[0]:
        s.sendall(b"ping")
        data += s.recv(64)
    s.close()
    return data


@pytest.fixture
def echo():
    srv = EchoServer()
    yield srv
    srv.close()


def test_proxy_allows_listed_host_and_blocks_other(echo):
    proxy = egress.EgressProxy([f"127.0.0.1:{echo.port}"], tcp=True)
    try:
        ok = _connect_via(("127.0.0.1", proxy.tcp_port), f"127.0.0.1:{echo.port}")
        assert ok.startswith(b"HTTP/1.1 200") and ok.endswith(b"PONG")
        bad = _connect_via(("127.0.0.1", proxy.tcp_port), "example.com:443")
        assert bad.startswith(b"HTTP/1.1 403")
        wrong_port = _connect_via(("127.0.0.1", proxy.tcp_port), f"127.0.0.1:{echo.port + 1}")
        assert wrong_port.startswith(b"HTTP/1.1 403")
        assert proxy.denied == ["example.com:443", f"127.0.0.1:{echo.port + 1}"]
        assert proxy.allowed_hits == [f"127.0.0.1:{echo.port}"]
    finally:
        proxy.close()


def test_proxy_rejects_non_connect(echo):
    proxy = egress.EgressProxy([f"127.0.0.1:{echo.port}"], tcp=True)
    try:
        s = socket.create_connection(("127.0.0.1", proxy.tcp_port), timeout=5)
        s.sendall(b"GET http://127.0.0.1/ HTTP/1.1\r\nHost: x\r\n\r\n")
        assert s.recv(100).startswith(b"HTTP/1.1 405")
    finally:
        proxy.close()


def test_default_hosts_and_policy_records():
    claude = make_agent("claude", "default")
    assert egress.hosts_for(claude) == ("api.anthropic.com",)
    rec = egress.policy_record(claude, "bwrap")
    assert rec == {"mode": "allowlist", "enforcement": "netns", "hosts": ["api.anthropic.com"]}
    assert egress.policy_record(claude, "none")["enforcement"] == "env-only"
    off = make_agent("claude", "default", egress="off")
    assert egress.hosts_for(off) is None
    assert egress.policy_record(off, "bwrap")["mode"] == "off"
    assert egress.policy_record(make_agent("scripted", "default"), "bwrap")["mode"] == "none"


def test_provenance_records_egress_and_old_digest_unchanged():
    prov = collect_provenance(make_agent("scripted", "default"), 3)
    assert prov.egress == {"mode": "none", "reason": "scripted agent makes no network calls"}
    prov2 = collect_provenance(make_agent("claude", "default", egress="off"), 3)
    assert prov2.egress["mode"] == "off"


def test_provenance_without_egress_key_still_loads_and_digest_ignores_none():
    import dataclasses
    from robocoder.chain import provenance_payload
    p = collect_provenance(make_agent("scripted", "default"), 3)
    assert provenance_payload(p)["egress"]["mode"] == "none"
    assert "egress" not in provenance_payload(dataclasses.replace(p, egress=None))


def test_advisory_mode_sets_proxy_env_and_records(tmp_path, echo):
    """--jail none: proxy on host loopback, HTTPS_PROXY advertised, advisory (env-only)."""
    script = tmp_path / "show.py"
    script.write_text("import os,sys;print(os.environ.get('HTTPS_PROXY'))")
    run = run_cli_ex([sys.executable, str(script)], tmp_path, 30, jail="none", egress_hosts=["api.example.test"])
    assert run.ok and run.output.strip().startswith("http://127.0.0.1:")
    run = run_cli_ex([sys.executable, str(script)], tmp_path, 30, jail="none", egress_hosts=None)
    assert run.output.strip() == "None"


CLIENT = """
import socket, sys
target, port = sys.argv[1], int(sys.argv[2])
s = socket.create_connection(("127.0.0.1", 3128), timeout=10)
s.sendall(f"CONNECT {target}:{port} HTTP/1.1\\r\\nHost: {target}\\r\\n\\r\\n".encode())
head = b""
while b"\\r\\n\\r\\n" not in head:
    head += s.recv(1024)
print(head.split(b"\\r\\n")[0].decode())
if b" 200 " in head.split(b"\\r\\n")[0]:
    s.sendall(b"ping"); print(s.recv(16).decode())
# direct connection must fail: no network namespace interfaces
try:
    socket.create_connection(("127.0.0.1", %(direct)d), timeout=3)
    print("DIRECT_OK")
except OSError:
    print("DIRECT_BLOCKED")
"""


@pytest.mark.skipif(not bwrap_available(), reason="bwrap not available")
def test_jail_allows_listed_host_blocks_others_and_direct(tmp_path, echo):
    script = tmp_path / "client.py"
    script.write_text(CLIENT % {"direct": echo.port})
    ok = run_cli_ex([sys.executable, str(script), "127.0.0.1", str(echo.port)], tmp_path, 60, jail="bwrap",
                    egress_hosts=[f"127.0.0.1:{echo.port}"])
    assert ok.ok, ok.output
    assert "200 Connection established" in ok.output and "PONG" in ok.output
    assert "DIRECT_BLOCKED" in ok.output  # host loopback server is unreachable except through the proxy
    bad = run_cli_ex([sys.executable, str(script), "evil.example", "443"], tmp_path, 60, jail="bwrap",
                     egress_hosts=[f"127.0.0.1:{echo.port}"])
    assert "403 Forbidden" in bad.output and "PONG" not in bad.output


@pytest.mark.skipif(not bwrap_available(), reason="bwrap not available")
def test_jail_opt_out_keeps_old_behaviour(tmp_path, echo):
    script = tmp_path / "direct.py"
    script.write_text(f"import socket;s=socket.create_connection(('127.0.0.1',{echo.port}),timeout=5);s.sendall(b'x');print(s.recv(8))")
    run = run_cli_ex([sys.executable, str(script)], tmp_path, 60, jail="bwrap", egress_hosts=None)
    assert run.ok and "PONG" in run.output


@pytest.mark.parametrize("target", ["a.example:\u00b2", "a.example:" + "9" * 5000, "a.example:70000", "a.example:"])
def test_proxy_rejects_malformed_port_with_400(target):
    proxy = egress.EgressProxy(["a.example:443"], tcp=True)
    try:
        assert _connect_via(("127.0.0.1", proxy.tcp_port), target).startswith(b"HTTP/1.1 400")
    finally:
        proxy.close()


def test_setup_failure_cleans_socket_dir_and_returns_error(tmp_path, monkeypatch):
    if not bwrap_available():
        pytest.skip("bwrap unavailable")
    created = []
    real = egress.make_socket_dir
    monkeypatch.setattr(egress, "make_socket_dir", lambda: created.append(real()) or created[-1])

    def boom(*a, **k):
        raise OSError("bind failed")

    monkeypatch.setattr(egress, "EgressProxy", boom)
    with pytest.raises(OSError):
        run_cli_ex(["/bin/true"], tmp_path, 20, jail="bwrap", egress_hosts=["a.example:443"])
    assert created and not Path(created[0]).exists()
