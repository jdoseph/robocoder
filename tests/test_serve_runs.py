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


def test_second_run_queues_until_cap_five_then_429(mk):
    gate = threading.Event()
    t = FakeTransport(gate=gate)
    srv = mk(t)
    try:
        _, d = start_run(srv)
        assert t.started.wait(10)
        queued = []
        for pos in range(1, 6):
            status, body = start_run(srv)
            assert status == 202
            snap = json.loads(req(srv, "GET", f"/api/runs/{body['run_id']}")[2])
            assert snap["status"] == "queued" and snap["position"] == pos
            queued.append(body)
        status, body = start_run(srv)
        assert status == 429 and body == {"error": "queue is full"}
        assert json.loads(req(srv, "GET", "/api/session")[2])["active_run_id"] == d["run_id"]
        for q in queued:
            assert post(srv, path=f"/api/runs/{q['run_id']}/cancel", extra={"X-Cancel-Token": q["cancel_token"]})[0] == 204
    finally:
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


# --- agy review findings, each reproduced by a failing test first --------------------------------------------

def test_run_finished_event_arrives_after_status_flip_and_semaphore_release(mk):
    """finding 2: a client that sees run_finished and immediately starts another run must not get 429 / 'running'."""
    srv = mk(FakeTransport())
    for _ in range(3):
        _, d = start_run(srv)
        ev = sse(srv, d["run_id"])
        assert ev[-1][1] == "run_finished"
        snap = json.loads(req(srv, "GET", f"/api/runs/{d['run_id']}")[2])
        assert snap["status"] != "running"
        assert start_run(srv)[0] == 202
        wait_done(srv, json.loads(req(srv, "GET", "/api/session")[2])["active_run_id"] or d["run_id"])


def test_origin_allowed_for_ip_literal_on_non_loopback_bind(tmp_path):
    """finding 3: Host passes via ip_literals_ok but Origin was still checked against the static list."""
    (tmp_path / "web").mkdir()
    srv = make_server(root=tmp_path, host="0.0.0.0", port=0, allow_non_loopback=True, transport=FakeTransport())
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        port = srv.server_address[1]
        host = f"192.168.1.10:{port}"
        csrf = json.loads(req(srv, "GET", "/api/session", host=host)[2])["csrf"]
        h = {"Origin": f"http://{host}", "Content-Type": "application/json", "X-CSRF-Token": csrf, "X-Api-Key": CANARY}
        assert req(srv, "POST", "/api/runs", h, json.dumps({**BODY, "task_id": "nope"}).encode(), host=host)[0] == 400  # past the guards
        h["Origin"] = f"http://evil.example:{port}"
        assert req(srv, "POST", "/api/runs", h, b"{}", host=host)[0] == 403
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("value,ok", [("192.168.1.10:%d", True), ("[2001:db8::1]:%d", True), ("::1:%d", False),
                                      ("[127.0.0.1]:%d", False), ("[fe80::1%%x]:%d", False), ("192.168.1.10", False)])
def test_ip_literal_host_strictness(tmp_path, value, ok):
    (tmp_path / "web").mkdir()
    srv = make_server(root=tmp_path, host="0.0.0.0", port=0, allow_non_loopback=True)
    port = srv.server_address[1]
    assert srv.host_ok(value % port if "%d" in value else value) is ok
    srv.server_close()


def test_ip_literal_host_without_port_ok_on_port_80(tmp_path):
    from robocoder.serve import _Handler, _Server
    srv = _Server(("127.0.0.1", 0), _Handler, tmp_path, set(), "c")
    srv.ip_literals_ok = True
    srv.server_address = ("127.0.0.1", 80)
    assert srv.host_ok("192.168.1.10") and srv.host_ok("[2001:db8::1]") and not srv.host_ok("evil.example")
    srv.server_close()


@pytest.mark.parametrize("model", ["claude-test\n", "a\nb", "ok\n\n"])
def test_model_trailing_newline_rejected(mk, model):
    from robocoder.runs import RunError
    srv = mk(FakeTransport())
    with pytest.raises(RunError):
        srv.manager.validate({**BODY, "model": model})


def test_failed_thread_start_leaves_no_zombie_run(mk, monkeypatch):
    import types
    from robocoder import runs as runs_mod
    srv = mk(FakeTransport())

    class Boom:
        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")
    shim = types.SimpleNamespace(**{n: getattr(threading, n) for n in ("Event", "Condition", "Semaphore", "Lock")}, Thread=Boom)
    monkeypatch.setattr(runs_mod, "threading", shim)
    status, _ = start_run(srv)
    assert status == 500
    monkeypatch.undo()
    assert json.loads(req(srv, "GET", "/api/session")[2])["active_run_id"] is None
    assert srv.manager.runs == {}
    assert start_run(srv)[0] == 202


def test_sse_json_is_strict_for_non_finite_numbers(mk):
    srv = mk(FakeTransport())
    run = None
    from robocoder.runs import Run
    run = Run("a" * 48, "b" * 48, Path("/nonexistent"), "cartpole_balance", "anthropic", "m", 1)
    run.push({"type": "attempt_finished", "attempt": 1, "passed": False, "score": float("nan")})
    run.push({"type": "run_finished", "solved": False})
    srv.manager.runs[run.id] = run
    ev = sse(srv, run.id)  # json.loads here accepts NaN, so check the raw frame too
    port = srv.server_address[1]
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request("GET", f"/api/runs/{run.id}/events", headers={"Host": f"127.0.0.1:{port}"})
    raw = c.getresponse().read().decode()
    assert "NaN" not in raw and "Infinity" not in raw and ev


def test_run_dir_parents_are_private(mk, tmp_path):
    srv = mk(FakeTransport())
    _, d = start_run(srv)
    wait_done(srv, d["run_id"])
    base = tmp_path / ".robocoder" / "playground_runs"
    assert (base.stat().st_mode & 0o777) == 0o700


# --- keyless demo: the scripted agent (W6a) -----------------------------------------------------------------

DEMO = {"agent": "scripted", "task_id": "cartpole_balance"}


def test_keyless_demo_finishes_offline_and_writes_only_its_run_dir(mk, tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("ROBOCODER_HELDOUT_REPORTS_DIR", str(tmp_path / "heldout"))
    outside, real_connect = [], socket.socket.connect

    def connect(sock, address):  # the test client's own loopback connections are the only ones allowed
        if sock.family != socket.AF_UNIX and address[0] != "127.0.0.1":
            outside.append(address)
            raise OSError("no network in this test")
        return real_connect(sock, address)
    monkeypatch.setattr(socket.socket, "connect", connect)
    t = FakeTransport()
    srv = mk(t)
    before = {p for p in tmp_path.rglob("*")}
    status, d = start_run(srv, body=DEMO, key="")
    assert status == 202
    ev = sse(srv, d["run_id"])
    assert ev[0][1] == "run_started" and ev[0][2]["agent"] == "scripted"
    assert "eval_done" in [e[1] for e in ev] and ev[-1][1] == "run_finished"
    snap = wait_done(srv, d["run_id"])
    assert snap["status"] == "finished" and snap["error"] is None
    assert (snap["kind"], snap["provider"], snap["model"], snap["max_attempts"]) == ("run", "scripted", "default", 1)
    assert snap["summary"]["attempts_used"] == 1 and snap["summary"]["solved"] is False  # the baseline does nothing
    assert t.calls == 0 and outside == []
    run_dir = tmp_path / ".robocoder" / "playground_runs" / d["run_id"]
    new = {p for p in tmp_path.rglob("*")} - before - {run_dir, *run_dir.parents}
    assert new and all(p.is_relative_to(run_dir) for p in new)
    saved = [json.loads(p.read_text()) for p in (run_dir / "results").rglob("*.json")]
    assert any(isinstance(r, dict) and r.get("agent") == "scripted" for r in saved)


def test_demo_waits_in_the_same_queue_as_llm_runs(mk):
    gate = threading.Event()
    t = FakeTransport(gate=gate)
    srv = mk(t)
    try:
        _, first = start_run(srv)
        assert t.started.wait(10)
        status, demo = start_run(srv, body=DEMO, key="")
        assert status == 202
        snap = json.loads(req(srv, "GET", f"/api/runs/{demo['run_id']}")[2])
        assert snap["status"] == "queued" and snap["position"] == 1
    finally:
        gate.set()
    assert sse(srv, demo["run_id"])[-1][1] == "run_finished"
    assert wait_done(srv, demo["run_id"])["status"] == "finished"
    assert wait_done(srv, first["run_id"])["summary"]["solved"] is True


@pytest.mark.parametrize("body,reason", [
    ({**DEMO, "agent": "evil"}, "unknown agent"), ({**DEMO, "agent": None}, "unknown agent"),
    ({**DEMO, "agent": ["scripted"]}, "unknown agent"), ({**BODY, "agent": "scripted"}, "unknown field"),
    ({**DEMO, "api_key": "x"}, "unknown field"), ({**DEMO, "task_id": "nope"}, "unknown task"),
    ({**DEMO, "max_attempts": 9}, "bad max_attempts"),
])
def test_bad_demo_bodies_rejected(mk, body, reason):
    srv = mk(FakeTransport())
    assert start_run(srv, body=body, key="") == (400, {"error": reason})
    assert srv.manager.runs == {}


def test_demo_refuses_an_api_key_and_never_echoes_it(mk):
    srv = mk(FakeTransport())
    status, d = start_run(srv, body=DEMO)
    assert (status, d) == (400, {"error": "the scripted agent takes no api key"})
    assert srv.manager.runs == {}


def test_demo_starts_with_no_api_key_header_at_all(mk):
    t = FakeTransport()
    srv = mk(t)
    status, d = start_run(srv, body=DEMO, key=None)
    assert status == 202
    assert wait_done(srv, d["run_id"])["status"] == "finished" and t.calls == 0


@pytest.mark.parametrize("body,extra_path", [
    (BODY, ""), ({**BODY, "api_key": CANARY}, ""), ({**BODY, "X-Api-Key": CANARY}, ""), (BODY, f"?api_key={CANARY}"),
    ({**DEMO, "api_key": CANARY}, ""), (DEMO, f"?api_key={CANARY}"),
])
def test_no_key_header_never_falls_back_to_body_query_or_env(mk, monkeypatch, capfd, body, extra_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", CANARY)
    t = FakeTransport()
    srv = mk(t)
    status, _, data = post(srv, path=f"/api/runs{extra_path}", body=json.dumps(body).encode())
    out = capfd.readouterr()
    assert status == 400 and srv.manager.runs == {} and t.calls == 0
    assert "CANARY" not in data.decode() + out.out + out.err


@pytest.mark.parametrize("body", [BODY, DEMO])
@pytest.mark.parametrize("values", [("", ""), (CANARY, CANARY), ("", CANARY)])
def test_more_than_one_key_header_is_400(mk, capfd, body, values):
    srv = mk(FakeTransport())
    port = srv.server_address[1]
    csrf, raw = session(srv), json.dumps(body).encode()
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    c.putrequest("POST", "/api/runs", skip_accept_encoding=True)  # it sends the Host header itself
    for k, v in [("Origin", f"http://127.0.0.1:{port}"), ("Content-Type", "application/json"), ("X-CSRF-Token", csrf),
                 ("Content-Length", str(len(raw))), *(("X-Api-Key", v) for v in values)]:
        c.putheader(k, v)
    c.endheaders(raw)
    r = c.getresponse()
    data = r.read().decode()
    c.close()
    out = capfd.readouterr()
    assert (r.status, json.loads(data)) == (400, {"error": "bad request"}) and srv.manager.runs == {}
    assert "CANARY" not in data + out.out + out.err


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
def test_demo_is_403_when_non_loopback_is_allowed_but_a_keyed_run_still_starts(tmp_path, capfd, host):
    (tmp_path / "web").mkdir()
    srv = make_server(root=tmp_path, host=host, port=0, allow_non_loopback=True, transport=FakeTransport())
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        for key in (None, "", CANARY):
            assert start_run(srv, body=DEMO, key=key) == (403, {"error": "forbidden"})
        assert srv.manager.runs == {}
        assert start_run(srv, key=None)[0] == 400
        status, d = start_run(srv)
        assert status == 202 and wait_done(srv, d["run_id"])["summary"]["solved"] is True
    finally:
        srv.shutdown()
        srv.server_close()
    out = capfd.readouterr()
    assert "CANARY" not in out.out + out.err


def test_failed_agent_call_sends_its_cause_without_the_key(mk):
    srv = mk(FakeTransport(mode="echo_error"))
    _, d = start_run(srv, body={**BODY, "max_attempts": 1})
    ends = [e[2] for e in sse(srv, d["run_id"]) if e[1] == "attempt_finished"]
    assert ends[-1]["error"] == "agent_failed" and ends[-1]["cause"]["kind"] == "auth"
    assert "ANTHROPIC_API_KEY" in ends[-1]["cause"]["fix"] and "CANARY" not in json.dumps(ends)


def test_no_key_is_refused_before_a_run_starts(mk):
    t = FakeTransport()
    status, d = start_run(mk(t), key="")
    assert status == 400 and "api key" in d["error"] and t.calls == 0
