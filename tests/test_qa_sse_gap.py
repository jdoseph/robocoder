"""QA finding: SSE client connecting between the status flip and the run_finished push gets EOF without run_finished."""
import json
import time

import pytest

from robocoder import runs as runs_mod
from tests.fake_llm import FakeTransport
from tests.test_serve import req
from tests.test_serve_runs import mk, sse, start_run  # noqa: F401


def test_sse_after_status_flip_has_run_finished(mk, monkeypatch):
    orig = runs_mod.Run.push

    def slow(self, ev):
        if ev.get("type") == "run_finished":
            time.sleep(1.0)
        return orig(self, ev)

    monkeypatch.setattr(runs_mod.Run, "push", slow)
    srv = mk(FakeTransport())
    _, d = start_run(srv)
    while json.loads(req(srv, "GET", f"/api/runs/{d['run_id']}")[2])["status"] == "running":
        time.sleep(0.01)
    ev = sse(srv, d["run_id"])
    assert ev and ev[-1][1] == "run_finished"


def test_head_events_has_no_body(mk):
    """http.client hides HEAD bodies, so read the raw socket: nothing may follow the header block."""
    import socket
    srv = mk(FakeTransport())
    _, d = start_run(srv)
    port = srv.server_address[1]
    with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
        c.sendall(f"HEAD /api/runs/{d['run_id']}/events HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
        buf = b""
        while True:
            try:
                chunk = c.recv(4096)
            except socket.timeout:
                break
            if not chunk:
                break
            buf += chunk
            if b"\r\n\r\n" in buf:
                c.settimeout(0.5)  # wait briefly for a body that must not come
    head, _, body = buf.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.0 200") or head.startswith(b"HTTP/1.1 200")
    assert body == b""
    run = srv.manager.runs[d["run_id"]]  # nothing above waits for the run: do not leave its worker simulating (#121)
    run.cancel.set()
    run.thread.join(30)
    assert not run.thread.is_alive()


def test_expired_run_dir_is_deleted(tmp_path):
    from robocoder.runs import Run, RunManager
    m = RunManager(tmp_path)
    d = tmp_path / "r1"
    (d / "work").mkdir(parents=True)
    run = Run("a" * 48, "t", d, "cartpole_balance", "anthropic", "m", 1)
    run.status, run.finished_at = "finished", time.monotonic() - runs_mod.FINISHED_TTL_S - 1
    m.runs[run.id] = run
    m.get(run.id)
    assert run.id not in m.runs and not d.exists()
