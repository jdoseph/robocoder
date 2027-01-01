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


@pytest.fixture(autouse=True)
def _no_ambient_proxy(monkeypatch):
    """run_cli_ex refuses to overwrite a user proxy variable, so these tests must not inherit one."""
    for var in egress.PROXY_VARS:
        monkeypatch.delenv(var, raising=False)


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


def test_agy_allowlist_has_the_code_assist_host_and_still_refuses_others(monkeypatch):
    # round r20261227: every agy call died on "daily-cloudcode-pa.googleapis.com ... host not in agent egress allowlist"
    dialled = []

    def no_network(addr, *a, **k):
        dialled.append(addr)
        raise OSError("no network in tests")

    proxy = egress.EgressProxy(egress.hosts_for(make_agent("agy", "default")), tcp=True)
    try:
        real = socket.create_connection
        monkeypatch.setattr(egress.socket, "create_connection",
                            lambda addr, *a, **k: real(addr, *a, **k) if addr[0] == "127.0.0.1" else no_network(addr))
        addr = ("127.0.0.1", proxy.tcp_port)
        assert b" 502 " in _connect_via(addr, "daily-cloudcode-pa.googleapis.com:443")  # allowed: the proxy dials it
        # hosts the same agy call also asked for and does not need, a sibling name, another port, an unrelated host
        refused = ["play.googleapis.com:443", "lh3.googleusercontent.com:443", "aicode.googleapis.com:443",
                   "x.daily-cloudcode-pa.googleapis.com:443", "daily-cloudcode-pa.googleapis.com:80", "example.com:443"]
        for target in refused:
            assert b" 403 " in _connect_via(addr, target), target
        assert dialled == [("daily-cloudcode-pa.googleapis.com", 443)]
        assert proxy.denied == refused
    finally:
        proxy.close()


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


# ------------------------------------------------------------------ hardening (egresshard lane)

TOML_NO_HOSTS = 'name = "nohosts"\ndescription = "d"\ndocs_url = "https://x"\ncommand = ["{py}", "-c", "print(1)", "{{prompt}}"]\nprompt_via = "arg"\n'


def _toml_agent(tmp_path, extra="", egress="allowlist"):
    from robocoder.agents import generic
    src = tmp_path / "a.toml"
    src.write_text(TOML_NO_HOSTS.format(py=sys.executable) + extra)
    return generic.GenericAgent(generic.load_config_file(src), jail="none", egress=egress)


def test_toml_agent_without_hosts_fails_closed_under_allowlist(tmp_path):
    agent = _toml_agent(tmp_path)
    assert egress.hosts_for(agent) == ()  # empty allowlist: nothing may be tunnelled, never None (= open)
    rec = egress.policy_record(agent, "bwrap")
    assert rec["mode"] == "allowlist" and rec["hosts"] == [] and "no egress hosts" in rec["reason"]
    assert egress.hosts_for(_toml_agent(tmp_path, egress="off")) is None  # explicit opt-out still works


def test_empty_allowlist_proxy_denies_everything(echo):
    proxy = egress.EgressProxy([], tcp=True)
    try:
        assert _connect_via(("127.0.0.1", proxy.tcp_port), f"127.0.0.1:{echo.port}").startswith(b"HTTP/1.1 403")
    finally:
        proxy.close()


def test_generic_agent_wires_hosts_into_run_cli_ex(tmp_path, monkeypatch):
    from robocoder.agents import generic
    seen = []
    monkeypatch.setattr(generic, "run_cli_ex", lambda *a, **kw: seen.append(kw) or (_ for _ in ()).throw(RuntimeError("stop")))
    for extra, egr, want in [('[egress]\nhosts = ["api.example.test", "x.test:8443"]\n', "allowlist", ("api.example.test", "x.test:8443")),
                             ("", "allowlist", ()), ('[egress]\nhosts = ["api.example.test"]\n', "off", None)]:
        agent = _toml_agent(tmp_path, extra, egr)
        with pytest.raises(RuntimeError):
            agent.write_controller(tmp_path, "hi")
        assert seen[-1]["egress_hosts"] == want


@pytest.mark.parametrize("name,module", [("claude", "claude"), ("agy", "agy")])
def test_builtin_agents_wire_hosts_into_run_cli(tmp_path, monkeypatch, name, module):
    import importlib
    mod = importlib.import_module(f"robocoder.agents.{module}")
    seen = []
    monkeypatch.setattr(mod, "run_cli_ex", lambda *a, **kw: seen.append(kw) or (_ for _ in ()).throw(RuntimeError("stop")))
    for egr, want in [("allowlist", egress.DEFAULT_HOSTS[name]), ("off", None)]:
        with pytest.raises(RuntimeError):
            make_agent(name, "default", egress=egr).write_controller(tmp_path, "hi")
        assert seen[-1]["egress_hosts"] == want


@pytest.mark.parametrize("argv,want", [([], "allowlist"), (["--egress", "off"], "off"), (["--egress", "allowlist"], "allowlist")])
def test_cli_run_plumbs_egress_flag_to_make_agent(tmp_path, monkeypatch, argv, want):
    from robocoder import cli
    import robocoder.agents as agents_pkg
    seen = {}

    def spy(name, model, timeout=None, jail="auto", egress="allowlist"):
        seen["egress"] = egress
        raise RuntimeError("stop")

    monkeypatch.setattr(agents_pkg, "make_agent", spy)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(RuntimeError):
        cli.main(["run", "--agent", "scripted", "--task", "arm_reach", *argv])
    assert seen["egress"] == want


def test_cli_rejects_bad_egress_value(tmp_path, monkeypatch):
    from robocoder import cli
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as e:
        cli.main(["run", "--agent", "scripted", "--task", "arm_reach", "--egress", "open"])
    assert e.value.code == 2


def test_tunnel_idle_timeout_closes_silent_tunnel():
    quiet = socket.socket()
    quiet.bind(("127.0.0.1", 0))
    quiet.listen(1)
    proxy = egress.EgressProxy([f"127.0.0.1:{quiet.getsockname()[1]}"], tcp=True, idle_timeout=0.5)
    try:
        s = socket.create_connection(("127.0.0.1", proxy.tcp_port), timeout=5)
        s.sendall(f"CONNECT 127.0.0.1:{quiet.getsockname()[1]} HTTP/1.1\r\n\r\n".encode())
        assert b" 200 " in s.recv(1024)
        s.settimeout(5)
        assert s.recv(16) == b""  # proxy hung up after ~0.5 s of silence instead of holding the tunnel forever
        s.close()
    finally:
        proxy.close()
        quiet.close()


def test_concurrent_tunnel_cap_rejects_with_503():
    quiet = socket.socket()
    quiet.bind(("127.0.0.1", 0))
    quiet.listen(8)
    port = quiet.getsockname()[1]

    def hold():  # accepts, stays silent, closes when the client side half-closes
        while True:
            try:
                c, _ = quiet.accept()
            except OSError:
                return
            threading.Thread(target=lambda c=c: (c.recv(1) , c.close()), daemon=True).start()

    threading.Thread(target=hold, daemon=True).start()
    proxy = egress.EgressProxy([f"127.0.0.1:{port}"], tcp=True, max_tunnels=2, idle_timeout=30)
    held = []
    try:
        for _ in range(2):
            s = socket.create_connection(("127.0.0.1", proxy.tcp_port), timeout=5)
            s.sendall(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
            assert b" 200 " in s.recv(1024)
            held.append(s)
        assert _connect_via(("127.0.0.1", proxy.tcp_port), f"127.0.0.1:{port}").startswith(b"HTTP/1.1 503")
        held.pop().close()  # a slot frees up once a tunnel closes
        import time
        for _ in range(50):
            if proxy.active_tunnels < 2:
                break
            time.sleep(0.1)
        assert b" 200 " in _connect_via(("127.0.0.1", proxy.tcp_port), f"127.0.0.1:{port}").split(b"\r\n")[0] + b" "
    finally:
        for s in held:
            s.close()
        proxy.close()
        quiet.close()


def test_tunnel_byte_cap_cuts_off_transfer():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def flood():
        c, _ = srv.accept()
        try:
            while True:
                c.sendall(b"x" * 65536)
        except OSError:
            pass

    threading.Thread(target=flood, daemon=True).start()
    proxy = egress.EgressProxy([f"127.0.0.1:{port}"], tcp=True, max_bytes=200_000)
    try:
        s = socket.create_connection(("127.0.0.1", proxy.tcp_port), timeout=10)
        s.sendall(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
        got = 0
        while True:
            d = s.recv(65536)
            if not d:
                break
            got += len(d)
        assert 200_000 <= got < 1_000_000
        s.close()
    finally:
        proxy.close()
        srv.close()


@pytest.mark.parametrize("var", ["HTTPS_PROXY", "http_proxy", "ALL_PROXY"])
def test_user_proxy_variable_is_refused_not_overwritten(tmp_path, monkeypatch, var):
    monkeypatch.setenv(var, "http://corp-proxy.example:8080")
    script = tmp_path / "never.py"
    script.write_text(f"open({str(tmp_path / 'ran')!r}, 'w').write('x')")
    run = run_cli_ex([sys.executable, str(script)], tmp_path, 30, jail="none", egress_hosts=["api.example.test"])
    assert not run.ok and var in run.output and "--egress off" in run.output
    assert not (tmp_path / "ran").exists()


def test_user_proxy_variable_is_kept_when_egress_off(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://corp-proxy.example:8080")
    script = tmp_path / "show.py"
    script.write_text("import os;print(os.environ.get('HTTPS_PROXY'))")
    run = run_cli_ex([sys.executable, str(script)], tmp_path, 30, jail="none", egress_hosts=None)
    assert run.ok and run.output.strip() == "http://corp-proxy.example:8080"


def test_tunnel_works_with_high_fd_numbers(echo):
    """select() raises ValueError for fds >= 1024; the pump must not use it."""
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard != resource.RLIM_INFINITY and hard < 1300:
        pytest.skip("hard fd limit too low")
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, 1300), hard))
    pad = [open("/dev/null") for _ in range(1100)]
    proxy = egress.EgressProxy([f"127.0.0.1:{echo.port}"], tcp=True)
    try:
        assert b"PONG" in _connect_via(("127.0.0.1", proxy.tcp_port), f"127.0.0.1:{echo.port}")
    finally:
        proxy.close()
        for f in pad:
            f.close()
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


def test_slow_loris_request_head_is_dropped(monkeypatch):
    import time
    monkeypatch.setattr(egress, "HEADER_DEADLINE", 0.6)
    proxy = egress.EgressProxy(["a.example:443"], tcp=True)
    try:
        s = socket.create_connection(("127.0.0.1", proxy.tcp_port), timeout=5)
        closed = False
        for ch in b"CONNECT a.exampl":
            try:
                s.sendall(bytes([ch]))
            except OSError:
                closed = True
                break
            time.sleep(0.2)
        s.settimeout(3)
        assert closed or s.recv(16) == b""
        s.close()
    finally:
        proxy.close()


def test_pipe_survives_backpressure_longer_than_tick():
    """Backpressure longer than pump's internal recv tick (but shorter than idle) must not kill or truncate the tunnel."""
    import time

    c_sock, p_a = socket.socketpair()
    p_b, u_sock = socket.socketpair()
    for s in (c_sock, p_a, p_b, u_sock):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)

    payload = b"x" * (512 * 1024)
    received = bytearray()
    err: list[BaseException] = []

    def reader() -> None:
        time.sleep(0.45)  # > tick (0.2 s for idle=0.8), well below idle (0.8 s)
        try:
            while chunk := u_sock.recv(65536):
                received.extend(chunk)
        except OSError as exc:
            err.append(exc)
        finally:
            u_sock.close()

    def writer() -> None:
        try:
            c_sock.sendall(payload)
            c_sock.shutdown(socket.SHUT_WR)
        except OSError as exc:
            err.append(exc)
        finally:
            c_sock.close()

    tp = threading.Thread(target=egress._pipe, args=(p_a, p_b), kwargs={"idle": 0.8}, daemon=True)
    tr = threading.Thread(target=reader, daemon=True)
    tw = threading.Thread(target=writer, daemon=True)
    tp.start()
    tr.start()
    tw.start()
    tw.join(5)
    tr.join(5)
    tp.join(5)
    assert err == [], f"unexpected socket error: {err}"
    assert len(received) == len(payload)
