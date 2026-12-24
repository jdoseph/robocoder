"""Security tests for `robocoder serve` (slice 4 step 1): every guard has a test that fails without it."""
from __future__ import annotations

import http.client
import json
import re
import threading
from pathlib import Path

import pytest

from robocoder import serve as serve_mod
from robocoder.serve import make_server, mint_run_id

BIG = 64 * 1024


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text("<html>viewer</html>")
    (tmp_path / "web" / "app.js").write_text("//js")
    (tmp_path / "web" / ".hidden").write_text("x")
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / "index.json").write_text("[]")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("md")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("secret")
    (tmp_path / ".robocoder").mkdir()
    (tmp_path / ".robocoder" / "heldout_salt").write_text("SALT")
    (tmp_path / "secret.txt").write_text("TOPSECRET")
    (tmp_path / "web" / "link.txt").symlink_to("../secret.txt")
    return tmp_path


@pytest.fixture()
def srv(root: Path):
    server = make_server(root=root, port=0)
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    t.start()
    yield server
    server.shutdown()
    server.server_close()


def req(srv, method, path, headers=None, body=None, host="default"):
    port = srv.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)  # only a hang guard: simulating endpoints take > 5 s on a slow CI runner (#115)
    h = {} if headers is None else dict(headers)
    conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    if host == "default":
        host = f"127.0.0.1:{port}"
    if host is not None:
        conn.putheader("Host", host)
    for k, v in h.items():
        conn.putheader(k, v)
    if body is not None and "Content-Length" not in h:
        conn.putheader("Content-Length", str(len(body)))
    conn.endheaders(body)
    r = conn.getresponse()
    data = r.read()
    out = (r.status, {k.lower(): v for k, v in r.getheaders()}, data)
    conn.close()
    return out


def session(srv):
    status, _, data = req(srv, "GET", "/api/session")
    assert status == 200
    return json.loads(data)["csrf"]


def post(srv, *, origin="default", ctype="application/json", csrf="default", body=b"{}", path="/api/runs", host="default", extra=None):
    port = srv.server_address[1]
    h = {}
    if origin == "default":
        origin = f"http://127.0.0.1:{port}"
    if origin is not None:
        h["Origin"] = origin
    if ctype is not None:
        h["Content-Type"] = ctype
    if csrf == "default":
        csrf = session(srv)
    if csrf is not None:
        h["X-CSRF-Token"] = csrf
    h.update(extra or {})
    return req(srv, "POST", path, h, body, host=host)


# --- bind ---------------------------------------------------------------

def test_binds_loopback_only(srv):
    assert srv.server_address[0] == "127.0.0.1"


def test_non_loopback_needs_explicit_flag(root):
    for host in ("0.0.0.0", "192.168.1.5", "::", "example.com"):
        with pytest.raises(ValueError):
            make_server(root=root, host=host, port=0)


# --- Host allowlist (DNS rebinding) --------------------------------------

@pytest.mark.parametrize("host", ["evil.example", "evil.example:80", "127.0.0.1", "127.0.0.1:1", "localhost", "0.0.0.0:1", "", None])
def test_bad_host_rejected_everywhere(srv, host):
    for path in ("/web/index.html", "/api/session"):
        status, _, body = req(srv, "GET", path, host=host)
        assert status == 403 and b"viewer" not in body


def test_localhost_host_ok(srv):
    port = srv.server_address[1]
    assert req(srv, "GET", "/web/index.html", host=f"localhost:{port}")[0] == 200


def test_duplicate_host_header_rejected(srv):
    port = srv.server_address[1]
    import socket
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(f"GET /web/index.html HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nHost: evil.example\r\n\r\n".encode())
    data = s.recv(4096)
    s.close()
    assert data.startswith(b"HTTP/1.0 403") or data.startswith(b"HTTP/1.1 403")


def test_host_rejected_on_post_before_anything(srv):
    assert post(srv, host="evil.example")[0] == 403


# --- mutating-route guards ------------------------------------------------

def test_post_guards_pass_then_validation(srv):
    status, _, body = post(srv)
    assert status == 400 and json.loads(body)["error"] == "bad request"


@pytest.mark.parametrize("origin", [None, "http://evil.example", "null", "http://127.0.0.1", "http://localhost.evil.example", "https://127.0.0.1:1"])
def test_post_bad_origin(srv, origin):
    assert post(srv, origin=origin)[0] == 403


def test_post_origin_localhost_ok(srv):
    port = srv.server_address[1]
    assert post(srv, origin=f"http://localhost:{port}", host=f"localhost:{port}")[0] == 400


@pytest.mark.parametrize("ctype", [None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data", "application/jsonx", "text/json"])
def test_post_requires_json_content_type(srv, ctype):
    assert post(srv, ctype=ctype)[0] == 415


def test_post_json_with_charset_ok(srv):
    assert post(srv, ctype="application/json; charset=utf-8")[0] == 400


@pytest.mark.parametrize("csrf", [None, "", "wrong", "x" * 64])
def test_post_csrf_required(srv, csrf):
    assert post(srv, csrf=csrf)[0] == 403


def test_csrf_token_shape_and_stable(srv):
    t = session(srv)
    assert re.fullmatch(r"[0-9a-f]{64}", t) and session(srv) == t


def test_csrf_not_shared_between_servers(root):
    a, b = make_server(root=root, port=0), make_server(root=root, port=0)
    try:
        assert a.csrf != b.csrf
    finally:
        a.server_close()
        b.server_close()


def test_csrf_in_query_not_accepted(srv):
    t = session(srv)
    port = srv.server_address[1]
    status, *_ = req(srv, "POST", f"/api/runs?csrf={t}", {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}, b"{}")
    assert status == 403


def test_body_cap(srv):
    assert post(srv, body=b'{"a":"' + b"x" * BIG + b'"}')[0] == 413
    ok = b'{"a":"' + b"x" * (BIG - 100) + b'"}'
    assert post(srv, body=ok)[0] == 400


def test_declared_oversize_rejected_without_reading(srv):
    status, *_ = post(srv, body=b"{}", extra={"Content-Length": str(10**9)})
    assert status == 413


def test_missing_or_bad_content_length_and_chunked(srv):
    assert post(srv, extra={"Content-Length": "-1"})[0] in (400, 411)
    assert post(srv, extra={"Content-Length": "abc"})[0] in (400, 411)
    assert post(srv, extra={"Transfer-Encoding": "chunked"}, body=b"2\r\n{}\r\n0\r\n\r\n")[0] in (400, 411)


@pytest.mark.parametrize("body", [b"", b"not json", b"[]", b'"s"', b"1", b"null", b"\xff\xfe", b'{"a":' * 10])
def test_non_object_json_rejected(srv, body):
    assert post(srv, body=body)[0] == 400


def test_unknown_post_path_and_methods(srv):
    assert post(srv, path="/api/nope")[0] == 404
    assert post(srv, path="/web/index.html")[0] == 405
    assert req(srv, "PUT", "/api/runs")[0] in (405, 404)
    assert req(srv, "DELETE", "/api/runs")[0] in (405, 404)
    assert req(srv, "GET", "/api/runs")[0] in (404, 405)


def test_error_bodies_do_not_echo_input(srv):
    status, _, body = post(srv, origin="http://evil.example", extra={"X-Api-Key": "sk-ant-CANARY123"})
    assert status == 403 and b"evil.example" not in body and b"CANARY" not in body
    status, _, body = post(srv, body=b"CANARY<script>")
    assert b"CANARY" not in body and b"<script>" not in body


def test_api_key_header_not_logged(srv, capsys):
    post(srv, extra={"X-Api-Key": "sk-ant-CANARY123"})
    req(srv, "GET", "/web/index.html?key=sk-ant-CANARY999")
    err = capsys.readouterr().err
    assert "CANARY" not in err and "sk-ant" not in err
    assert "/web/index.html" in err and "200" in err and "?" not in err


def test_get_with_foreign_origin_on_api_rejected(srv):
    assert req(srv, "GET", "/api/session", {"Origin": "http://evil.example"})[0] == 403


# --- headers -------------------------------------------------------------

@pytest.mark.parametrize("path", ["/web/index.html", "/api/session", "/nope", "/.git/config"])
def test_security_headers_on_every_response(srv, path):
    _, h, _ = req(srv, "GET", path)
    csp = h["content-security-policy"]
    for part in ("default-src 'self'", "img-src 'self' data:", "object-src 'none'", "base-uri 'none'", "frame-ancestors 'none'"):
        assert part in csp
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    assert h["x-content-type-options"] == "nosniff"
    assert h["cache-control"] == "no-store"
    assert h["referrer-policy"] == "no-referrer"
    assert "access-control-allow-origin" not in h


def test_no_cors_preflight(srv):
    status, h, _ = req(srv, "OPTIONS", "/api/runs", {"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"})
    assert status in (403, 405, 501) and "access-control-allow-origin" not in h


# --- static allowlist ----------------------------------------------------

def test_static_serves_allowlisted(srv):
    status, h, body = req(srv, "GET", "/web/index.html")
    assert status == 200 and body == b"<html>viewer</html>" and h["content-type"].startswith("text/html")
    assert req(srv, "GET", "/web/")[0] == 200
    assert req(srv, "GET", "/results/index.json")[0] == 200
    assert req(srv, "GET", "/docs/a.md")[0] in (200, 404)
    assert req(srv, "HEAD", "/web/app.js")[0] == 200
    status, h, _ = req(srv, "GET", "/")
    assert status == 302 and h["location"] == "/web/index.html"


@pytest.mark.parametrize("path", [
    "/.git/config", "/.robocoder/heldout_salt", "/secret.txt", "/web/../secret.txt", "/web/../.git/config",
    "/web/%2e%2e/secret.txt", "/web/%2e%2e%2f.git/config", "/web/..%2fsecret.txt", "/%2e%2e/etc/passwd",
    "/web/link.txt", "/web/.hidden", "/web/%2ehidden", "/web\\..\\secret.txt", "/web/..\\secret.txt", "/web/%5c..%5csecret.txt",
    "/web/index.html%00.png", "/web/%00", "//secret.txt", "//web/../secret.txt", "/web//../secret.txt", "/webx/index.html",
    "/web/app.js/../../secret.txt", "/results/../.robocoder/heldout_salt", "/docs/..%252f.git/config", "/web/missing", "/api/../web/index.html/x",
])
def test_static_traversal_matrix(srv, path):
    status, _, body = req(srv, "GET", path)
    assert status in (302, 400, 403, 404)
    assert b"TOPSECRET" not in body and b"SALT" not in body and b"secret" not in body.lower().replace(b"secret.txt", b"")


def test_static_traversal_does_not_leak_after_redirect(srv):
    status, h, _ = req(srv, "GET", "//evil.example/")
    assert status in (302, 400, 403, 404)
    assert not h.get("location", "").startswith("//")


def test_static_methods(srv):
    assert req(srv, "POST", "/web/index.html")[0] in (403, 404, 405)


# --- run ids -------------------------------------------------------------

def test_run_id_is_192_bit_and_unique():
    ids = {mint_run_id() for _ in range(2000)}
    assert len(ids) == 2000
    assert all(re.fullmatch(r"[0-9a-f]{48}", i) for i in ids)


def test_run_id_uses_secrets_module(monkeypatch):
    called = {}
    monkeypatch.setattr(serve_mod.secrets, "token_hex", lambda n: called.setdefault("n", n) and "ab" * n)
    mint_run_id()
    assert called["n"] == 24


# --- session -------------------------------------------------------------

def test_session_payload(srv):
    status, h, body = req(srv, "GET", "/api/session")
    d = json.loads(body)
    assert status == 200 and h["content-type"].startswith("application/json")
    assert set(d) == {"csrf", "tasks", "providers", "active_run_id", "isolation_mode", "env_keys", "capabilities"}
    assert d["active_run_id"] is None
    assert "cartpole_balance" in d["tasks"]


# --- CLI -----------------------------------------------------------------

def test_cli_parses_serve_and_refuses_non_loopback(capsys):
    from robocoder import cli
    assert cli.main(["serve", "--host", "0.0.0.0"]) == 2
    assert "loopback" in capsys.readouterr().err


# --- review findings (agy neon), each reproduced by a test that failed before the fix

def raw(srv, data: bytes) -> bytes:
    import socket
    s = socket.create_connection(("127.0.0.1", srv.server_address[1]), timeout=5)
    s.sendall(data)
    s.shutdown(socket.SHUT_WR)
    out = b""
    while chunk := s.recv(65536):
        out += chunk
    s.close()
    return out


def raw_post(srv, extra_headers: str, body: bytes = b"{}", length=None):
    port = srv.server_address[1]
    csrf = session(srv)
    head = (f"POST /api/runs HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
            f"X-CSRF-Token: {csrf}\r\n")
    return raw(srv, (head + extra_headers + "\r\n").encode() + body)


def status_of(resp: bytes) -> int:
    return int(resp.split(b" ", 2)[1]) if resp.startswith(b"HTTP/") else 0


def test_malformed_header_cannot_hide_a_second_host(srv):
    resp = raw_post(srv, "Content-Type: application/json\r\nContent-Length: 2\r\nX-Bad : 1\r\nHost: evil.example\r\n")
    assert status_of(resp) == 400


def test_duplicate_content_length_and_type_rejected(srv):
    r1 = raw_post(srv, "Content-Type: application/json\r\nContent-Length: 2\r\nContent-Length: 100000\r\n")
    assert status_of(r1) == 400
    r2 = raw_post(srv, "Content-Type: application/json\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n")
    assert status_of(r2) in (400, 415)


@pytest.mark.parametrize("data", [b"GARBAGE\r\n\r\n", b"POST /api/runs\r\n\r\n", b"GET /web/index.html HTTP/2.0\r\n\r\n"])
def test_malformed_request_line_gets_a_clean_error(srv, data):
    resp = raw(srv, data)
    assert status_of(resp) in (400, 505)


def test_http09_gets_no_unprotected_page(srv):
    port = srv.server_address[1]
    resp = raw(srv, f"GET /web/index.html\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
    assert b"viewer" not in resp and status_of(resp) == 400


def test_unknown_method_checked_for_host_first(srv):
    resp = raw(srv, b"\x1b[31mPWN / HTTP/1.1\r\nHost: evil.example\r\n\r\n")
    assert status_of(resp) == 403


def test_symlink_to_dotfile_not_served(srv, root):
    (root / "web" / ".hidden2").write_text("DOT")
    (root / "web" / "alias.txt").symlink_to(".hidden2")
    status, _, data = req(srv, "GET", "/web/alias.txt")
    assert status == 404 and b"DOT" not in data


def test_results_and_docs_never_served_as_executable_types(srv, root):
    (root / "results" / "evil.html").write_text("<script src=x.js></script>")
    (root / "results" / "evil.js").write_text("alert(1)")
    for p in ("/results/evil.html", "/results/evil.js"):
        status, h, _ = req(srv, "GET", p)
        assert status == 200 and h["content-type"].startswith("text/plain"), p
    assert req(srv, "GET", "/web/app.js")[1]["content-type"].startswith("text/javascript")


def test_short_body_is_a_400(srv):
    port = srv.server_address[1]
    resp = raw_post(srv, "Content-Type: application/json\r\nContent-Length: 50\r\n", body=b"{}")
    assert status_of(resp) == 400


def test_origin_and_csrf_checked_before_route_existence(srv):
    port = srv.server_address[1]
    s1, _, _ = post(srv, path="/api/nope", origin="http://evil.example")
    s2, _, _ = post(srv, path="/api/runs", origin="http://evil.example")
    assert s1 == s2 == 403


# --- runflow lane: Host handling beyond 127.0.0.1:<port>, streaming, missing Content-Length

def test_post_without_content_length_is_411(srv):
    port = srv.server_address[1]
    csrf = session(srv)
    resp = raw(srv, (f"POST /api/runs HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
                     f"Content-Type: application/json\r\nX-CSRF-Token: {csrf}\r\n\r\n{{}}").encode())
    assert status_of(resp) == 411


def test_ipv6_loopback_host(root):
    import socket as _s
    try:
        server = make_server(root=root, host="::1", port=0)
    except OSError:
        pytest.skip("no IPv6 loopback")
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    port = server.server_address[1]
    try:
        for host, want in ((f"[::1]:{port}", 200), (f"127.0.0.1:{port}", 200), ("::1", 403), (f"[::2]:{port}", 403), ("[::1]", 403)):
            c = http.client.HTTPConnection("::1", port, timeout=5)
            c.putrequest("GET", "/api/session", skip_host=True)
            c.putheader("Host", host)
            c.endheaders()
            assert c.getresponse().status == want, host
            c.close()
    finally:
        server.shutdown()
        server.server_close()


def test_non_loopback_bind_accepts_ip_literal_host_only_with_flag(root):
    server = make_server(root=root, host="0.0.0.0", port=0, allow_non_loopback=True)
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    t.start()
    try:
        port = server.server_address[1]
        assert req(server, "GET", "/api/session", host=f"10.1.2.3:{port}")[0] == 200   # IP literal cannot be DNS-rebound
        assert req(server, "GET", "/api/session", host=f"[fe80::1]:{port}")[0] == 200
        assert req(server, "GET", "/api/session", host=f"10.1.2.3:{port + 1}")[0] == 403
        assert req(server, "GET", "/api/session", host="evil.example:%d" % port)[0] == 403
        assert req(server, "GET", "/api/session", host="10.1.2.3")[0] == 403
    finally:
        server.shutdown()
        server.server_close()


def test_loopback_server_rejects_other_ip_literals(srv):
    port = srv.server_address[1]
    assert req(srv, "GET", "/api/session", host=f"10.1.2.3:{port}")[0] == 403


def test_port_80_host_header_without_port():
    from robocoder.serve import _host_header
    assert _host_header("127.0.0.1", 80) == {"127.0.0.1:80", "127.0.0.1"}
    assert _host_header("::1", 8000) == {"[::1]:8000"}


def test_large_static_file_is_streamed_not_read_whole(srv, root, monkeypatch):
    big = root / "results" / "big.mp4"
    big.write_bytes(b"\x00" * (3 * 1024 * 1024 + 17))
    real = Path.read_bytes

    def no_read_bytes(self, *a, **k):
        if self.name == "big.mp4":
            raise AssertionError("whole-file read")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_bytes", no_read_bytes)
    status, h, data = req(srv, "GET", "/results/big.mp4")
    assert status == 200 and len(data) == 3 * 1024 * 1024 + 17 and h["content-length"] == str(len(data))
    status, h, data = req(srv, "HEAD", "/results/big.mp4")
    assert status == 200 and data == b"" and h["content-length"] == str(3 * 1024 * 1024 + 17)
