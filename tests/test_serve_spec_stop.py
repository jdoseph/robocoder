"""Stop in the task builder: the browser closes the connection of a draft or preview, and the server drops the work."""
from __future__ import annotations

import json
import socket
import tempfile
import threading
import time

import pytest

from robocoder import serve, specpreview, webapi
from tests.test_serve import post, session
from tests.test_serve_spec import ARM_GOOD, root, srv  # noqa: F401  fixtures

KEY = "sk-ant-api03-STOPCANARY0123456789abcdef"


@pytest.fixture(autouse=True)
def temp_root(tmp_path, monkeypatch):
    """Every temp dir of the test lands here, so a leaked preview dir is visible."""
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp))
    yield tmp
    specpreview.PREVIEWS.clear()


@pytest.fixture()
def log(monkeypatch):
    """wait(line): until the server has logged `line`; returns all lines, with "Traceback" for a handler that raised."""
    lines = []
    monkeypatch.setattr(serve._Handler, "log_request", lambda self, code="-", size="-": lines.append(f"{self.command} {self.path} {code}"))
    monkeypatch.setattr(serve._Server, "handle_error", lambda self, *a: lines.append("Traceback"))

    def wait(line, seconds=15):
        end = time.monotonic() + seconds
        while line not in lines:
            assert time.monotonic() < end, f"no {line!r} in the log: {lines}"
            time.sleep(0.02)
        return lines
    return wait


def send(srv, path, body, extra=""):  # noqa: F811
    """A request whose reply is not read; closing the socket is what a browser does on Stop."""
    port, raw = srv.server_address[1], json.dumps(body).encode()
    s = socket.create_connection(("127.0.0.1", port))
    s.sendall((f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\nContent-Type: application/json\r\n"
               f"X-CSRF-Token: {session(srv)}\r\n{extra}Content-Length: {len(raw)}\r\n\r\n").encode() + raw)
    return s


def preview(srv):  # noqa: F811
    status, _, out = post(srv, path="/api/spec/preview", body=json.dumps({"spec": ARM_GOOD}).encode())
    return status, json.loads(out)


@pytest.mark.parametrize("during", ["simulation", "drawing"])
def test_a_stopped_preview_ends_at_the_next_step_or_frame_and_leaves_nothing(srv, root, monkeypatch, temp_root, log, during):  # noqa: F811
    owner, name = (specpreview.MujocoBackend, "step") if during == "simulation" else (specpreview.render.mujoco.Renderer, "render")
    real, calls, entered, closed = getattr(owner, name), [], threading.Event(), threading.Event()

    def held(self, *a, **k):
        calls.append(1)
        entered.set()
        assert closed.wait(30)
        return real(self, *a, **k)

    monkeypatch.setattr(specpreview, "validate_gate", lambda spec: None)
    monkeypatch.setattr(owner, name, held)
    s = send(srv, "/api/spec/preview", {"spec": ARM_GOOD})
    assert entered.wait(30)
    s.close()
    closed.set()
    out = log("POST /api/spec/preview stopped")
    assert "Traceback" not in out
    assert len(calls) == 1
    assert len(specpreview.PREVIEWS) == 0 and list(temp_root.glob("robocoder_preview_*")) == []
    assert list((root / "results").iterdir()) == []
    status, reply = preview(srv)  # the slot is free
    assert status == 200 and len(reply["token"]) == 48


def test_the_next_preview_waits_for_a_stopped_one_instead_of_429(srv, monkeypatch):  # noqa: F811
    entered, release, done = threading.Event(), threading.Event(), []

    def fake(spec, check):
        if not entered.is_set():
            entered.set()
            assert release.wait(30)  # a gate, which cannot be interrupted
        check()
        return specpreview.Preview("ab" * 24, None, {"seeds": 5, "passed_zero": 0})

    monkeypatch.setattr(webapi, "render_preview", fake)
    s = send(srv, "/api/spec/preview", {"spec": ARM_GOOD})
    assert entered.wait(30)
    assert preview(srv)[0] == 429  # nobody stopped it yet
    s.close()
    t = threading.Thread(target=lambda: done.append(preview(srv)))
    t.start()
    time.sleep(0.5)
    waited = done == []
    release.set()
    t.join(30)
    assert waited and done[0][0] == 200


def test_a_wait_for_a_stopped_preview_is_bounded(srv, monkeypatch):  # noqa: F811
    entered, release = threading.Event(), threading.Event()

    def fake(spec, check):
        entered.set()
        assert release.wait(30)
        check()

    monkeypatch.setattr(webapi, "render_preview", fake)
    monkeypatch.setattr(webapi, "STOPPED_WAIT_S", 0.3)
    s = send(srv, "/api/spec/preview", {"spec": ARM_GOOD})
    try:
        assert entered.wait(30)
        s.close()
        t0 = time.monotonic()
        assert preview(srv)[0] == 429
        assert 0.3 <= time.monotonic() - t0 < 5
    finally:
        release.set()


def test_a_draft_stopped_while_it_waits_its_turn_is_not_drafted(srv, root, monkeypatch, log):  # noqa: F811
    drafts, real = [], webapi.draft
    monkeypatch.setattr(webapi, "draft", lambda *a, **k: (drafts.append(1), real(*a, **k))[1])
    with webapi._SPEC_CHECK_LOCK:
        send(srv, "/api/spec/draft", {"goal": "reach high"}).close()
        time.sleep(0.2)
    log("POST /api/spec/draft stopped")
    assert drafts == [] and list((root / "results").iterdir()) == []
    assert post(srv, path="/api/spec/draft", body=b'{"goal": "reach high"}')[0] == 200


def test_a_draft_stopped_during_a_model_call_asks_the_model_nothing_more(srv, root, log):  # noqa: F811
    calls, entered, closed = [], threading.Event(), threading.Event()

    def transport(*_):
        calls.append(1)
        entered.set()
        assert closed.wait(30)
        return 200, json.dumps({"content": [{"type": "text", "text": "no JSON"}]}).encode()  # would be sent back for repair

    srv.manager.transport = transport
    s = send(srv, "/api/spec/draft", {"goal": "reach high", "drafter": "anthropic"}, f"X-Api-Key: {KEY}\r\n")
    assert entered.wait(30)
    s.close()
    closed.set()
    out = log("POST /api/spec/draft stopped")
    assert calls == [1] and "Traceback" not in out
    assert list((root / "results").iterdir()) == []
    assert post(srv, path="/api/spec/draft", body=b'{"goal": "reach high"}')[0] == 200  # the lock of the gate is free
