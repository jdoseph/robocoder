"""#136: a client that went away before its reply is not an error of the server; any other error still is."""
from __future__ import annotations

import errno
import json
import socket
import struct
import sys
import threading

import pytest

from robocoder import serve, webapi
from tests.test_serve import session
from tests.test_serve_spec import ARM_GOOD, root, srv  # noqa: F401  fixtures


@pytest.fixture()
def request_log(srv, monkeypatch):  # noqa: F811
    """send(method, path, body, gone): one request, held until the client has reset the connection if `gone`; returns its log lines."""
    csrf, port = session(srv), srv.server_address[1]
    lines, held, go, done = [], threading.Event(), threading.Event(), threading.Event()
    real_host_ok, real_thread = serve._Handler._host_ok, serve._Server.process_request_thread

    def host_ok(self):
        held.set()
        assert go.wait(30)
        return real_host_ok(self)

    def thread(self, *args):
        real_thread(self, *args)
        done.set()

    monkeypatch.setattr(serve._Handler, "_host_ok", host_ok)
    monkeypatch.setattr(serve._Server, "process_request_thread", thread)
    monkeypatch.setattr(serve._Handler, "log_request", lambda self, code="-", size="-": lines.append(str(code)))
    monkeypatch.setattr(serve._Server, "handle_error", lambda self, *a: lines.append("Traceback"))

    def send(method, path, body=b"", gone=True):
        with socket.create_connection(("127.0.0.1", port)) as s:
            s.sendall((f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
                       f"Content-Type: application/json\r\nX-CSRF-Token: {csrf}\r\nX-Cancel-Token: t\r\nContent-Length: {len(body)}\r\n\r\n").encode() + body)
            assert held.wait(30)
            if gone:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))  # close() resets the connection
                s.close()
            go.set()
            assert done.wait(60)
        return lines
    return send


@pytest.mark.parametrize("method, path, body, status", [
    ("POST", "/api/spec/check", {"spec": ARM_GOOD}, "200"),
    ("GET", "/api/session", None, "200"),  # its reply is written inside `except Exception`, which must not reply again with 500
    ("GET", "/api/nothing", None, "404"),
    ("GET", "/", None, "302"),
    ("GET", "/web/index.html", None, "200"),
])
def test_a_client_that_went_away_leaves_one_log_line_and_no_traceback(root, request_log, method, path, body, status):  # noqa: F811
    (root / "web" / "index.html").write_text("<html>viewer</html>")
    assert request_log(method, path, json.dumps(body).encode() if body else b"") == [status]


@pytest.mark.parametrize("method, path, status", [
    ("GET", "/api/spec/preview/{id}/still.png", "200"),
    ("GET", "/api/runs/{id}/events", "200"),
    ("POST", "/api/runs/{id}/cancel", "204"),
])
def test_a_client_that_went_away_from_a_run_or_a_picture(srv, request_log, monkeypatch, method, path, status):  # noqa: F811
    class Run:
        def events_after(self, last, wait):
            return [], True

    monkeypatch.setattr(srv.manager, "get", lambda run_id: Run())
    monkeypatch.setattr(srv.manager, "cancel", lambda run, token: True)
    monkeypatch.setattr(webapi.PREVIEWS, "read", lambda token, name: b"png")
    assert request_log(method, path.format(id="ab" * 24), b"{}" if method == "POST" else b"") == [status]


@pytest.mark.parametrize("sent", [b"", b"GET /web/ind", b"GET / HTTP/1.1\r\nHost: x", b"body"])
def test_a_client_that_went_away_while_it_sent_its_request(srv, monkeypatch, sent):  # noqa: F811
    port, token = srv.server_address[1], session(srv)
    if sent == b"body":
        sent = (f"POST /api/spec/check HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
                f"Content-Type: application/json\r\nX-CSRF-Token: {token}\r\nContent-Length: 99\r\n\r\n{{").encode()
    errors, reading, done = [], threading.Event(), threading.Event()
    real_handle, real_thread = serve._Handler.handle, serve._Server.process_request_thread

    def handle(self):
        reading.set()
        real_handle(self)

    def thread(self, *args):
        real_thread(self, *args)
        done.set()

    monkeypatch.setattr(serve._Handler, "handle", handle)
    monkeypatch.setattr(serve._Server, "process_request_thread", thread)
    monkeypatch.setattr(serve._Server, "handle_error", lambda self, *a: errors.append(sys.exc_info()[1]))
    with socket.create_connection(("127.0.0.1", port)) as s:
        s.sendall(sent)
        assert reading.wait(30)
        assert not done.wait(0.1)  # it waits for the rest of the request
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    assert done.wait(30)
    assert errors == []


@pytest.mark.parametrize("where, error", [
    ("work", BrokenPipeError(errno.EPIPE, "a pipe of our own")),
    ("work", ConnectionResetError(errno.ECONNRESET, "a connection of our own")),
    ("reply", OSError(errno.EIO, "not a closed connection")),
])
def test_other_errors_are_still_reported(srv, request_log, monkeypatch, where, error):  # noqa: F811
    def fail(*args, **kwargs):
        raise error

    if where == "work":
        monkeypatch.setattr(srv.manager, "get", fail)
    else:
        monkeypatch.setattr(serve._Handler, "end_headers", fail)
    assert request_log("GET", f"/api/runs/{'ab' * 24}", gone=False)[-1] == "Traceback"
