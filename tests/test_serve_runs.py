"""POST /api/runs: real run through a fake transport, SSE, cancel, one-at-a-time, and the canary-key audit."""
from __future__ import annotations

import http.client
import json
import socket
import threading
import time
from pathlib import Path

import pytest

from robocoder.serve import make_server
from tests.fake_llm import BAD, REF, FakeTransport
from tests.test_serve import post, req, session

CANARY = "sk-ant-api03-CANARYCANARYCANARY0123456789abcdef"
BODY = {"task_id": "cartpole_balance", "provider": "anthropic", "model": "claude-test-1", "max_attempts": 2}


def start_server(tmp_path: Path, transport) -> object:
    (tmp_path / "web").mkdir(exist_ok=True)
    server = make_server(root=tmp_path, port=0, transport=transport)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return server


@pytest.fixture()
def mk(tmp_path):
    servers = []

    def make(transport):
        s = start_server(tmp_path, transport)
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.shutdown()
        s.server_close()


def start_run(srv, body=BODY, key=CANARY, extra=None):
    h = {"X-Api-Key": key} if key is not None else {}
    h.update(extra or {})
    status, _, data = post(srv, body=json.dumps(body).encode(), extra=h)
    return status, json.loads(data)


def sse(srv, run_id, last_id=None, timeout=60) -> list[tuple[int, str, dict]]:
    port = srv.server_address[1]
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    h = {"Host": f"127.0.0.1:{port}"}
    if last_id is not None:
        h["Last-Event-ID"] = str(last_id)
    c.request("GET", f"/api/runs/{run_id}/events", headers=h)
    r = c.getresponse()
    assert r.status == 200 and r.getheader("Content-Type") == "text/event-stream"
    text = r.read().decode()
    c.close()
    out = []
    for block in text.split("\n\n"):
        lines = dict(l.split(": ", 1) for l in block.splitlines() if ": " in l and not l.startswith(":"))
        if "id" in lines:
            out.append((int(lines["id"]), lines["event"], json.loads(lines["data"])))
    return out


def wait_done(srv, run_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        _, _, d = req(srv, "GET", f"/api/runs/{run_id}")
        snap = json.loads(d)
        if snap["status"] != "running":
            return snap
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def test_run_solves_and_streams(mk):
    t = FakeTransport()
    srv = mk(t)
    status, d = start_run(srv)
    assert status == 202 and len(d["run_id"]) == 48 and len(d["cancel_token"]) == 48
    ev = sse(srv, d["run_id"])
    types = [e[1] for e in ev]
    assert types[0] == "run_started" and types[-1] == "run_finished"
    assert "attempt_started" in types and "eval_done" in types
    assert [e[0] for e in ev] == list(range(1, len(ev) + 1))
    assert ev[-1][2]["solved"] is True
    snap = wait_done(srv, d["run_id"])
    assert snap["status"] == "finished" and snap["summary"]["solved"] is True
    assert t.seen_headers[0]["x-api-key"] == CANARY  # the key reached the provider, and only there


def test_last_event_id_resumes(mk):
    srv = mk(FakeTransport())
    _, d = start_run(srv)
    full = sse(srv, d["run_id"])
    tail = sse(srv, d["run_id"], last_id=2)
    assert [e[0] for e in tail] == [e[0] for e in full if e[0] > 2]
    assert sse(srv, d["run_id"], last_id=full[-1][0]) == []


def test_sse_replay_of_finished_run_after_bad_last_id(mk):
    srv = mk(FakeTransport())
    _, d = start_run(srv)
    full = sse(srv, d["run_id"])
    wait_done(srv, d["run_id"])
    assert len(sse(srv, d["run_id"], last_id="x1")) == len(full)


def test_keepalive_comment_sent_while_idle(mk):
    gate = threading.Event()
    srv = mk(FakeTransport(gate=gate))
    srv.keepalive_s = 0.1
    _, d = start_run(srv)
    port = srv.server_address[1]
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(f"GET /api/runs/{d['run_id']}/events HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
    buf = b""
    end = time.time() + 5
    while b": keepalive" not in buf and time.time() < end:
        buf += s.recv(4096)
    s.close()
    gate.set()
    assert b": keepalive" in buf
    wait_done(srv, d["run_id"])


def test_second_run_gets_429_until_first_ends(mk):
    gate = threading.Event()
    t = FakeTransport(gate=gate)
    srv = mk(t)
    _, d = start_run(srv)
    assert t.started.wait(10)
    status, body = start_run(srv)
    assert status == 429 and body == {"error": "another run is active"}
    assert json.loads(req(srv, "GET", "/api/session")[2])["active_run_id"] == d["run_id"]
    gate.set()
    wait_done(srv, d["run_id"])
    assert start_run(srv)[0] == 202


def test_cancel_stops_run_and_needs_token(mk):
    gate = threading.Event()
    t = FakeTransport(codes=(BAD,), gate=gate)
    srv = mk(t)
    _, d = start_run(srv, body={**BODY, "max_attempts": 5})
    assert t.started.wait(10)
    rid = d["run_id"]
    assert post(srv, path=f"/api/runs/{rid}/cancel")[0] == 403  # no token
    assert post(srv, path=f"/api/runs/{rid}/cancel", extra={"X-Cancel-Token": "0" * 48})[0] == 403
    assert post(srv, path=f"/api/runs/{'1' * 48}/cancel", extra={"X-Cancel-Token": d["cancel_token"]})[0] == 404
    assert post(srv, path=f"/api/runs/{rid}/cancel", extra={"X-Cancel-Token": d["cancel_token"]})[0] == 204
    gate.set()
    snap = wait_done(srv, rid)
    assert snap["status"] == "cancelled" and snap["summary"]["stopped_reason"] == "cancelled"
    assert t.calls == 1
    types = [e[1] for e in sse(srv, rid)]
    assert "cancelled" in types and types[-1] == "run_finished"
    assert start_run(srv)[0] == 202  # semaphore was released


def test_cancel_interrupts_an_episode_in_a_task_without_safety_toml(mk):
    """estop through solve(): the cancel flag set while the episode runs stops it mid-flight."""
    srv = mk(FakeTransport(codes=(BAD,)))
    _, d = start_run(srv, body={**BODY, "max_attempts": 8})
    assert post(srv, path=f"/api/runs/{d['run_id']}/cancel", extra={"X-Cancel-Token": d["cancel_token"]})[0] == 204
    snap = wait_done(srv, d["run_id"])
    assert snap["status"] == "cancelled"


@pytest.mark.parametrize("body", [
    {}, {**BODY, "extra": 1}, {**BODY, "api_key": "x"}, {**BODY, "task_id": "nope"}, {**BODY, "task_id": 3},
    {**BODY, "provider": "evil"}, {**BODY, "model": "a b"}, {**BODY, "model": "x" * 200}, {**BODY, "model": "../x"},
    {**BODY, "max_attempts": 0}, {**BODY, "max_attempts": 9}, {**BODY, "max_attempts": True}, {**BODY, "max_attempts": "2"},
    {**BODY, "base_url": "http://evil"}, {**BODY, "transport": "x"},
])
def test_bad_bodies_rejected_and_nothing_started(mk, body):
    t = FakeTransport()
    srv = mk(t)
    assert start_run(srv, body=body)[0] == 400
    time.sleep(0.05)
    assert t.calls == 0 and json.loads(req(srv, "GET", "/api/session")[2])["active_run_id"] is None


@pytest.mark.parametrize("key", [None, "", "has space", "tab\there", "a" * 5 + "\x7f"])
def test_missing_or_malformed_key_is_400_and_never_echoed(mk, key):
    srv = mk(FakeTransport())
    port = srv.server_address[1]
    h = {"X-Api-Key": key} if key else {}
    try:
        status, _, data = post(srv, body=json.dumps(BODY).encode(), extra=h)
    except (http.client.HTTPException, ValueError):
        return
    assert status == 400 and (not key or key not in data.decode())


def test_key_in_query_string_rejected(mk):
    t = FakeTransport()
    srv = mk(t)
    status, _, data = post(srv, path=f"/api/runs?api_key={CANARY}", body=json.dumps(BODY).encode(), extra={"X-Api-Key": CANARY})
    assert status == 400 and CANARY.encode() not in data and t.calls == 0


def test_two_key_headers_rejected(mk):
    srv = mk(FakeTransport())
    port = srv.server_address[1]
    csrf = session(srv)
    body = json.dumps(BODY).encode()
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall((f"POST /api/runs HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
               f"Content-Type: application/json\r\nX-CSRF-Token: {csrf}\r\nX-Api-Key: a\r\nX-Api-Key: b\r\n"
               f"Content-Length: {len(body)}\r\n\r\n").encode() + body)
    assert s.recv(100).startswith(b"HTTP/1.0 400")
    s.close()


def test_unknown_run_id_and_bad_id_shape(mk):
    srv = mk(FakeTransport())
    assert req(srv, "GET", f"/api/runs/{'a' * 48}")[0] == 404
    assert req(srv, "GET", "/api/runs/short")[0] == 404
    assert req(srv, "GET", f"/api/runs/{'a' * 48}/events")[0] == 404
    assert req(srv, "GET", f"/api/runs/{'A' * 48}")[0] == 404


def test_run_get_requires_host_and_origin_guards(mk):
    srv = mk(FakeTransport())
    _, d = start_run(srv)
    rid = d["run_id"]
    assert req(srv, "GET", f"/api/runs/{rid}", host="evil.example")[0] == 403
    assert req(srv, "GET", f"/api/runs/{rid}/events", {"Origin": "http://evil.example"})[0] == 403
    wait_done(srv, rid)


def test_runs_do_not_touch_results_index(mk, tmp_path):
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / "index.json").write_text("[]")
    srv = mk(FakeTransport())
    _, d = start_run(srv)
    wait_done(srv, d["run_id"])
    assert (tmp_path / "results" / "index.json").read_text() == "[]"
    assert (tmp_path / ".robocoder" / "playground_runs" / d["run_id"] / "results").is_dir()


def test_exception_in_worker_is_fixed_text_and_releases_semaphore(mk):
    srv = mk(FakeTransport(mode="raise"))
    _, d = start_run(srv)
    snap = wait_done(srv, d["run_id"])
    assert snap["status"] in ("finished", "error")
    assert CANARY not in json.dumps(snap)
    assert start_run(srv)[0] == 202


# --- canary audit: the key must not appear anywhere --------------------------------------------------------

@pytest.mark.parametrize("mode", ["ok", "echo_error", "raise"])
def test_canary_key_never_lands_anywhere(mk, tmp_path, capfd, caplog, mode):
    import logging
    caplog.set_level(logging.DEBUG)
    srv = mk(FakeTransport(codes=(BAD, REF), mode=mode))
    status, d = start_run(srv)
    assert status == 202
    frames = json.dumps(sse(srv, d["run_id"]))
    snap = json.dumps(wait_done(srv, d["run_id"]))
    # error bodies of a few failing requests, with the key in the header
    errs = [post(srv, path="/api/runs?x=1", body=b"{}", extra={"X-Api-Key": CANARY})[2],
            post(srv, body=b"nope", extra={"X-Api-Key": CANARY})[2],
            post(srv, origin="http://evil.example", extra={"X-Api-Key": CANARY})[2],
            post(srv, body=json.dumps({**BODY, "task_id": "nope"}).encode(), extra={"X-Api-Key": CANARY})[2]]
    out = capfd.readouterr()
    haystack = [frames, snap, out.out, out.err, caplog.text] + [e.decode() for e in errs]
    for chunk in haystack:
        assert CANARY not in chunk and "CANARYCANARY" not in chunk
    hits = []
    for p in tmp_path.rglob("*"):
        if p.is_file():
            data = p.read_bytes()
            if CANARY.encode() in data or b"CANARYCANARY" in data:
                hits.append(str(p))
            if p.suffix == ".gz":
                import gzip
                try:
                    if b"CANARYCANARY" in gzip.decompress(data):
                        hits.append(str(p))
                except OSError:
                    pass
    assert hits == []
