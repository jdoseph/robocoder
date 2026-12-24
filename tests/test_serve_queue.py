"""W3a FIFO queue tests for `robocoder/runs.py` behind `robocoder serve` POST /api/runs."""
from __future__ import annotations

import gzip
import json
import logging
import shutil
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from robocoder.runs import FINISHED_TTL_S, Run, RunManager
from robocoder.serve import make_server
from tests.fake_llm import BAD, REF, FakeTransport
from tests.test_serve import post, req
from tests.test_serve_runs import BODY, sse, start_run

CANARY_1 = "sk-ant-api03-QUEUECANARYONE0123456789abcdef"
CANARY_2 = "sk-ant-api03-QUEUECANARYTWO0123456789abcdef"
CANARY_3 = "sk-ant-api03-QUEUECANARYTHREE123456789abcdef"
CANARY_4 = "sk-ant-api03-QUEUECANARYFOUR0123456789abcdef"


def _make_stub_server(tmp_path: Path, solve_fn):
    (tmp_path / "web").mkdir(exist_ok=True)
    server = make_server(root=tmp_path, port=0, transport=FakeTransport())
    server.manager = RunManager(tmp_path, transport=FakeTransport(), solve_fn=solve_fn)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return server


@pytest.fixture()
def mk_stub(tmp_path: Path):
    servers = []

    def make(solve_fn):
        s = _make_stub_server(tmp_path, solve_fn)
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.shutdown()
        s.server_close()


@pytest.fixture()
def mk_real(tmp_path: Path):
    servers = []

    def make(transport):
        (tmp_path / "web").mkdir(exist_ok=True)
        s = make_server(root=tmp_path, port=0, transport=transport)
        threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.shutdown()
        s.server_close()


def snap(srv, run_id: str) -> dict:
    status, _, data = req(srv, "GET", f"/api/runs/{run_id}")
    assert status == 200
    return json.loads(data)


def wait_terminal(srv, run_id: str, timeout: float = 30.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        s = snap(srv, run_id)
        if s["status"] not in ("queued", "running"):
            return s
        time.sleep(0.02)
    raise AssertionError(f"run {run_id} did not finish; last={snap(srv, run_id)}")


def wait_status(srv, run_id: str, expected: str, timeout: float = 15.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        s = snap(srv, run_id)
        if s["status"] == expected:
            return s
        time.sleep(0.02)
    raise AssertionError(f"run {run_id} did not reach {expected!r}; last={snap(srv, run_id)}")


def _make_gated_solver():
    """Returns (solve_fn, state) where each run waits on its own gate keyed by execution index."""
    lock = threading.Lock()
    state = {
        "order": [],
        "in_flight": 0,
        "max_concurrent": 0,
        "entered": {},
        "gates": {},
        "fail_models": set(),
    }

    def get_gate(model: str) -> threading.Event:
        with lock:
            return state["gates"].setdefault(model, threading.Event())

    def get_entered(model: str) -> threading.Event:
        with lock:
            return state["entered"].setdefault(model, threading.Event())

    def solve_fn(task, agent, max_attempts, out_dir, results_dir=None, render=False, on_event=None, cancel=None):
        model = agent.model
        with lock:
            state["in_flight"] += 1
            state["max_concurrent"] = max(state["max_concurrent"], state["in_flight"])
            state["order"].append(model)
            entered = state["entered"].setdefault(model, threading.Event())
            gate = state["gates"].setdefault(model, threading.Event())
            should_fail = model in state["fail_models"]
        entered.set()
        try:
            if on_event:
                on_event({"type": "run_started", "task": task.name, "agent": agent.name, "model": model, "max_attempts": max_attempts})
            if should_fail:
                raise RuntimeError(f"boom with {agent.secrets[0] if agent.secrets else ''}")
            # Wait until gate opens or run is cancelled
            deadline = time.time() + 15.0
            while not gate.is_set() and time.time() < deadline:
                if cancel is not None and cancel.is_set():
                    if on_event:
                        on_event({"type": "cancelled", "attempts_used": 0})
                        on_event({"type": "run_finished", "solved": False, "attempts_used": 0, "stopped_reason": "cancelled"})
                    return SimpleNamespace(solved=False, attempts_used=0, stopped_reason="cancelled")
                gate.wait(0.02)
            if cancel is not None and cancel.is_set():
                if on_event:
                    on_event({"type": "cancelled", "attempts_used": 0})
                    on_event({"type": "run_finished", "solved": False, "attempts_used": 0, "stopped_reason": "cancelled"})
                return SimpleNamespace(solved=False, attempts_used=0, stopped_reason="cancelled")
            if on_event:
                on_event({"type": "run_finished", "solved": True, "attempts_used": 1, "stopped_reason": None})
            return SimpleNamespace(solved=True, attempts_used=1, stopped_reason=None)
        finally:
            with lock:
                state["in_flight"] -= 1

    return solve_fn, state, get_gate, get_entered


def test_second_start_queues_with_position_and_runs_fifo(mk_stub):
    solve_fn, state, get_gate, get_entered = _make_gated_solver()
    srv = mk_stub(solve_fn)

    st1, d1 = start_run(srv, body={**BODY, "model": "job-1"}, key=CANARY_1)
    assert st1 == 202
    assert get_entered("job-1").wait(5)
    s1 = snap(srv, d1["run_id"])
    assert s1["status"] == "running" and s1["position"] is None and s1["kind"] == "run"

    # Second and third starts must queue with 1-based positions instead of 429.
    st2, d2 = start_run(srv, body={**BODY, "model": "job-2"}, key=CANARY_2)
    assert st2 == 202
    s2 = snap(srv, d2["run_id"])
    assert s2["status"] == "queued" and s2["position"] == 1 and s2["kind"] == "run"

    st3, d3 = start_run(srv, body={**BODY, "model": "job-3"}, key=CANARY_3)
    assert st3 == 202
    s3 = snap(srv, d3["run_id"])
    assert s3["status"] == "queued" and s3["position"] == 2

    # /api/session reports the currently running job as active_run_id.
    assert json.loads(req(srv, "GET", "/api/session")[2])["active_run_id"] == d1["run_id"]

    # Release job-1 -> job-2 starts, job-3 shifts to position 1.
    get_gate("job-1").set()
    assert wait_terminal(srv, d1["run_id"])["status"] == "finished"
    assert get_entered("job-2").wait(5)
    assert snap(srv, d2["run_id"])["status"] == "running"
    assert snap(srv, d2["run_id"])["position"] is None
    assert snap(srv, d3["run_id"])["status"] == "queued"
    assert snap(srv, d3["run_id"])["position"] == 1
    assert json.loads(req(srv, "GET", "/api/session")[2])["active_run_id"] == d2["run_id"]

    # Release job-2 -> job-3 starts.
    get_gate("job-2").set()
    assert wait_terminal(srv, d2["run_id"])["status"] == "finished"
    assert get_entered("job-3").wait(5)
    assert json.loads(req(srv, "GET", "/api/session")[2])["active_run_id"] == d3["run_id"]

    # Release job-3 -> queue empty, active_run_id None.
    get_gate("job-3").set()
    assert wait_terminal(srv, d3["run_id"])["status"] == "finished"
    assert json.loads(req(srv, "GET", "/api/session")[2])["active_run_id"] is None

    # Strict FIFO and single worker concurrency.
    assert state["order"] == ["job-1", "job-2", "job-3"]
    assert state["max_concurrent"] == 1

    # SSE for job-3 recorded queued(2) -> queued(1) -> run_started -> run_finished.
    ev3 = sse(srv, d3["run_id"])
    assert [(e[1], e[2].get("position")) for e in ev3 if e[1] == "queued"] == [("queued", 2), ("queued", 1)]
    assert ev3[-1][1] == "run_finished"
    assert [e[0] for e in ev3] == list(range(1, len(ev3) + 1))


def test_queue_cap_five_then_429_and_recovers(mk_stub, tmp_path: Path):
    solve_fn, state, get_gate, get_entered = _make_gated_solver()
    srv = mk_stub(solve_fn)

    # 1 active + 5 queued = cap reached.
    st0, d0 = start_run(srv, body={**BODY, "model": "job-0"}, key=CANARY_1)
    assert st0 == 202 and get_entered("job-0").wait(5)

    queued = []
    for i in range(1, 6):
        st, d = start_run(srv, body={**BODY, "model": f"job-{i}"}, key=CANARY_1)
        assert st == 202
        s = snap(srv, d["run_id"])
        assert s["status"] == "queued" and s["position"] == i
        queued.append(d)

    # 7th start (6th queued) must fail with 429 and not create a run or directory.
    runs_before = set(srv.manager.runs)
    pg_dir = tmp_path / ".robocoder" / "playground_runs"
    dirs_before = set(pg_dir.iterdir())
    st_over, err_body = start_run(srv, body={**BODY, "model": "job-over"}, key=CANARY_4)
    assert st_over == 429
    assert isinstance(err_body.get("error"), str) and err_body["error"]
    assert CANARY_4 not in json.dumps(err_body)
    assert set(srv.manager.runs) == runs_before
    assert set(pg_dir.iterdir()) == dirs_before

    # Drain all 6 jobs in FIFO order.
    for i in range(6):
        get_gate(f"job-{i}").set()
    for d in [d0, *queued]:
        assert wait_terminal(srv, d["run_id"])["status"] == "finished"
    assert state["order"] == [f"job-{i}" for i in range(6)]
    assert state["max_concurrent"] == 1

    # Server accepts new work immediately after draining.
    get_gate("job-after").set()
    st_after, d_after = start_run(srv, body={**BODY, "model": "job-after"}, key=CANARY_1)
    assert st_after == 202
    assert wait_terminal(srv, d_after["run_id"])["status"] == "finished"


def test_cancel_queued_job_updates_positions_frees_slot_and_never_runs(mk_stub):
    solve_fn, state, get_gate, get_entered = _make_gated_solver()
    srv = mk_stub(solve_fn)

    _, d0 = start_run(srv, body={**BODY, "model": "job-0"}, key=CANARY_1)
    assert get_entered("job-0").wait(5)
    queued = [start_run(srv, body={**BODY, "model": f"job-{i}"}, key=CANARY_2)[1] for i in range(1, 6)]
    assert start_run(srv, body={**BODY, "model": "job-over"}, key=CANARY_4)[0] == 429

    victim = queued[1]  # job-2 at position 2
    # Missing or wrong cancel token is 403 and leaves the job queued.
    assert post(srv, path=f"/api/runs/{victim['run_id']}/cancel")[0] == 403
    assert post(srv, path=f"/api/runs/{victim['run_id']}/cancel", extra={"X-Cancel-Token": "0" * 48})[0] == 403
    assert snap(srv, victim["run_id"])["status"] == "queued"

    # Valid cancel immediately cancels the queued job and closes its SSE stream.
    assert post(srv, path=f"/api/runs/{victim['run_id']}/cancel", extra={"X-Cancel-Token": victim["cancel_token"]})[0] == 204
    vs = snap(srv, victim["run_id"])
    assert vs["status"] == "cancelled"
    assert vs["position"] is None
    assert vs["summary"] == {"solved": False, "attempts_used": 0, "stopped_reason": "cancelled"}

    ev_v = sse(srv, victim["run_id"])
    assert [e[1] for e in ev_v] == ["queued", "cancelled", "run_finished"]
    assert ev_v[0][2] == {"type": "queued", "position": 2}
    assert ev_v[-1][2]["stopped_reason"] == "cancelled"

    # Second cancel is idempotent and does not duplicate events.
    assert post(srv, path=f"/api/runs/{victim['run_id']}/cancel", extra={"X-Cancel-Token": victim["cancel_token"]})[0] == 204
    assert len(sse(srv, victim["run_id"])) == len(ev_v)

    # Remaining queued jobs shifted cleanly: job-1 stays 1; job-3/4/5 become 2/3/4.
    assert snap(srv, queued[0]["run_id"])["position"] == 1
    assert snap(srv, queued[2]["run_id"])["position"] == 2
    assert snap(srv, queued[3]["run_id"])["position"] == 3
    assert snap(srv, queued[4]["run_id"])["position"] == 4

    # Cancelling freed a slot so a 6th queued job is now accepted at position 5, and the next is 429.
    st6, d6 = start_run(srv, body={**BODY, "model": "job-6"}, key=CANARY_3)
    assert st6 == 202
    assert snap(srv, d6["run_id"])["status"] == "queued" and snap(srv, d6["run_id"])["position"] == 5
    assert start_run(srv, body={**BODY, "model": "job-over2"}, key=CANARY_4)[0] == 429

    # Release all gates and verify victim never ran.
    for name in ("job-0", "job-1", "job-3", "job-4", "job-5", "job-6"):
        get_gate(name).set()
    for d in [d0, queued[0], queued[2], queued[3], queued[4], d6]:
        assert wait_terminal(srv, d["run_id"])["status"] == "finished"
    assert state["order"] == ["job-0", "job-1", "job-3", "job-4", "job-5", "job-6"]


def test_cancel_active_run_advances_queue(mk_stub):
    solve_fn, state, get_gate, get_entered = _make_gated_solver()
    srv = mk_stub(solve_fn)

    _, d0 = start_run(srv, body={**BODY, "model": "job-0"}, key=CANARY_1)
    assert get_entered("job-0").wait(5)
    _, d1 = start_run(srv, body={**BODY, "model": "job-1"}, key=CANARY_2)
    _, d2 = start_run(srv, body={**BODY, "model": "job-2"}, key=CANARY_3)

    assert post(srv, path=f"/api/runs/{d0['run_id']}/cancel", extra={"X-Cancel-Token": d0["cancel_token"]})[0] == 204
    assert wait_terminal(srv, d0["run_id"])["status"] == "cancelled"
    assert get_entered("job-1").wait(5)
    assert snap(srv, d2["run_id"])["position"] == 1

    get_gate("job-1").set()
    get_gate("job-2").set()
    assert wait_terminal(srv, d1["run_id"])["status"] == "finished"
    assert wait_terminal(srv, d2["run_id"])["status"] == "finished"
    assert state["order"] == ["job-0", "job-1", "job-2"]


def test_worker_exception_does_not_stall_queue(mk_stub):
    solve_fn, state, get_gate, get_entered = _make_gated_solver()
    state["fail_models"].add("job-boom")
    srv = mk_stub(solve_fn)

    _, d0 = start_run(srv, body={**BODY, "model": "job-0"}, key=CANARY_1)
    assert get_entered("job-0").wait(5)
    _, d_boom = start_run(srv, body={**BODY, "model": "job-boom"}, key=CANARY_2)
    _, d_after = start_run(srv, body={**BODY, "model": "job-after"}, key=CANARY_3)

    get_gate("job-0").set()
    get_gate("job-after").set()

    s_boom = wait_terminal(srv, d_boom["run_id"])
    assert s_boom["status"] == "error" and s_boom["error"] == "RuntimeError"
    assert CANARY_2 not in json.dumps(s_boom)

    s_after = wait_terminal(srv, d_after["run_id"])
    assert s_after["status"] == "finished"
    assert state["order"] == ["job-0", "job-boom", "job-after"]


def test_queued_sse_streams_live_and_resumes_with_last_event_id(mk_stub):
    solve_fn, _, get_gate, get_entered = _make_gated_solver()
    srv = mk_stub(solve_fn)

    _, d0 = start_run(srv, body={**BODY, "model": "job-0"}, key=CANARY_1)
    assert get_entered("job-0").wait(5)
    _, d1 = start_run(srv, body={**BODY, "model": "job-1"}, key=CANARY_2)
    _, d2 = start_run(srv, body={**BODY, "model": "job-2"}, key=CANARY_3)

    streamed = []
    err = []

    def reader():
        try:
            streamed.extend(sse(srv, d2["run_id"], timeout=20))
        except BaseException as exc:  # pragma: no cover
            err.append(exc)

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    time.sleep(0.05)

    # Cancel job-1 while reader is listening to job-2 -> job-2 moves 2 -> 1, then runs after job-0.
    assert post(srv, path=f"/api/runs/{d1['run_id']}/cancel", extra={"X-Cancel-Token": d1["cancel_token"]})[0] == 204
    get_gate("job-0").set()
    get_gate("job-2").set()
    t.join(timeout=15)
    assert not err and not t.is_alive()
    assert [(e[1], e[2].get("position")) for e in streamed if e[1] == "queued"] == [("queued", 2), ("queued", 1)]
    assert streamed[-1][1] == "run_finished"
    assert [e[0] for e in streamed] == list(range(1, len(streamed) + 1))

    # Last-Event-ID replay skips already-seen events.
    tail = sse(srv, d2["run_id"], last_id=1)
    assert [e[0] for e in tail] == [e[0] for e in streamed if e[0] > 1]


def test_concurrent_starts_respect_cap_five_and_single_worker(mk_stub):
    solve_fn, state, get_gate, get_entered = _make_gated_solver()
    srv = mk_stub(solve_fn)

    _, d0 = start_run(srv, body={**BODY, "model": "job-0"}, key=CANARY_1)
    assert get_entered("job-0").wait(5)

    barrier = threading.Barrier(10)
    results = []
    rlock = threading.Lock()

    def worker(i: int):
        barrier.wait(5)
        st, body = start_run(srv, body={**BODY, "model": f"race-{i}"}, key=CANARY_2)
        with rlock:
            results.append((st, body, f"race-{i}"))

    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    accepted = [(b, name) for st, b, name in results if st == 202]
    rejected = [b for st, b, _ in results if st == 429]
    assert len(accepted) == 5 and len(rejected) == 5
    positions = sorted(snap(srv, b["run_id"])["position"] for b, _ in accepted)
    assert positions == [1, 2, 3, 4, 5]

    get_gate("job-0").set()
    for _, name in accepted:
        get_gate(name).set()
    for d in [d0, *(b for b, _ in accepted)]:
        assert wait_terminal(srv, d["run_id"])["status"] == "finished"
    assert state["max_concurrent"] == 1
    assert len(state["order"]) == 6


def test_cancel_queued_job_drops_agent_reference(mk_stub):
    import gc
    import weakref
    solve_fn, _, get_gate, get_entered = _make_gated_solver()
    srv = mk_stub(solve_fn)

    _, d0 = start_run(srv, body={**BODY, "model": "job-0"}, key=CANARY_1)
    assert get_entered("job-0").wait(5)
    _, d1 = start_run(srv, body={**BODY, "model": "job-1"}, key=CANARY_2)
    with srv.manager._lock:
        assert len(srv.manager._queue) == 1
        agent_ref = weakref.ref(srv.manager._queue[0][1])

    assert post(srv, path=f"/api/runs/{d1['run_id']}/cancel", extra={"X-Cancel-Token": d1["cancel_token"]})[0] == 204
    gc.collect()
    assert agent_ref() is None
    get_gate("job-0").set()
    assert wait_terminal(srv, d0["run_id"])["status"] == "finished"


def test_first_run_agent_is_released_while_queue_keeps_draining(mk_stub):
    import gc
    import weakref
    solve_fn, _, get_gate, get_entered = _make_gated_solver()
    refs = {}

    def solve(task, agent, *args, **kwargs):
        refs[agent.model] = weakref.ref(agent)
        return solve_fn(task, agent, *args, **kwargs)

    srv = mk_stub(solve)
    _, d0 = start_run(srv, body={**BODY, "model": "job-0"}, key=CANARY_1)
    _, d1 = start_run(srv, body={**BODY, "model": "job-1"}, key=CANARY_2)
    get_gate("job-0").set()
    try:
        assert get_entered("job-1").wait(5)
        gc.collect()
        assert refs["job-0"]() is None  # its API key must not live as long as the worker thread
        assert refs["job-1"]() is not None
    finally:
        get_gate("job-1").set()
    assert wait_terminal(srv, d0["run_id"])["status"] == "finished"
    assert wait_terminal(srv, d1["run_id"])["status"] == "finished"


def test_import_failure_in_worker_errors_runs_and_drains_queue(tmp_path: Path, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "robocoder.loop", None)  # the worker's `from robocoder.loop import solve` raises
    mgr = RunManager(tmp_path, transport=FakeTransport())
    gate, execute = threading.Event(), mgr._execute

    def gated(run, agent):  # hold the first run until the second one is really queued behind it
        gate.wait(5)
        return execute(run, agent)

    monkeypatch.setattr(mgr, "_execute", gated)
    runs = [mgr.start(dict(BODY), CANARY_1) for _ in range(2)]
    assert [(r.status, r.position) for r in runs] == [("running", None), ("queued", 1)]
    gate.set()
    deadline = time.time() + 5
    while time.time() < deadline and not all(r.done for r in runs):
        time.sleep(0.02)
    assert [(r.status, r.error) for r in runs] == [("error", "ModuleNotFoundError")] * 2
    assert all(r.events[-1][1]["stopped_reason"] == "server_error" for r in runs)
    assert mgr.active_id() is None


def test_handoff_never_shows_two_running_runs(mk_stub, monkeypatch):
    solve_fn, _, get_gate, get_entered = _make_gated_solver()
    srv = mk_stub(solve_fn)
    mgr, seen = srv.manager, []
    orig = mgr._update_positions_locked

    def spy():  # called inside the hand-off, right after the next run is promoted
        seen.append([r.snapshot()["status"] for r in mgr.runs.values()])
        orig()

    monkeypatch.setattr(mgr, "_update_positions_locked", spy)
    start_run(srv, body={**BODY, "model": "job-0"}, key=CANARY_1)
    _, d1 = start_run(srv, body={**BODY, "model": "job-1"}, key=CANARY_2)
    assert get_entered("job-0").wait(5)
    get_gate("job-0").set()
    get_gate("job-1").set()
    assert wait_terminal(srv, d1["run_id"])["status"] == "finished"
    assert seen == [["finished", "running"]]


@pytest.mark.parametrize("mode", ["ok", "echo_error", "raise"])
def test_canary_key_grep_clean_across_queue_cancel_and_429(mk_real, tmp_path: Path, capfd, caplog, mode: str):
    """End-to-end real solve() + FakeTransport canary audit across running, queued, cancelled, and 429 jobs."""
    caplog.set_level(logging.DEBUG)
    gate = threading.Event()
    srv = mk_real(FakeTransport(codes=(REF,), gate=gate, mode=mode))

    # Start 1 active + 5 queued (4 queued will be cancelled; 7th gets 429).
    try:
        st0, d0 = start_run(srv, body={**BODY, "max_attempts": 1}, key=CANARY_1)
        assert st0 == 202
        assert srv.manager.transport.started.wait(10)

        queued = []
        keys = [CANARY_2, CANARY_3, CANARY_2, CANARY_3, CANARY_2]
        for k in keys:
            st, d = start_run(srv, body={**BODY, "max_attempts": 1}, key=k)
            assert st == 202
            queued.append(d)

        # 7th start -> 429 with CANARY_4.
        st_over, over_body = start_run(srv, body={**BODY, "max_attempts": 1}, key=CANARY_4)
        assert st_over == 429

        # Cancel 4 of the 5 queued jobs so real solve() runs 1 active + 1 queued job end-to-end.
        for idx in (1, 2, 3, 4):
            q = queued[idx]
            assert post(srv, path=f"/api/runs/{q['run_id']}/cancel", extra={"X-Cancel-Token": q["cancel_token"]})[0] == 204
    finally:
        # Release gate: active (d0) and remaining queued job (queued[0]) both run through real solve().
        gate.set()
    all_ids = [d0["run_id"]] + [q["run_id"] for q in queued]
    snaps = [json.dumps(wait_terminal(srv, rid, timeout=60)) for rid in all_ids]
    frames = [json.dumps(sse(srv, rid, timeout=60)) for rid in all_ids]
    out = capfd.readouterr()

    haystack = snaps + frames + [json.dumps(over_body), out.out, out.err, caplog.text]
    for chunk in haystack:
        for needle in (CANARY_1, CANARY_2, CANARY_3, CANARY_4, "QUEUECANARY"):
            assert needle not in chunk

    hits = []
    for p in tmp_path.rglob("*"):
        if not p.is_file():
            continue
        data = p.read_bytes()
        if b"QUEUECANARY" in data:
            hits.append(str(p))
        if p.suffix == ".gz":
            try:
                if b"QUEUECANARY" in gzip.decompress(data):
                    hits.append(str(p))
            except OSError:
                pass
    assert hits == []


# --- W3b: startup sweep and lazy expiry
def _stale_dir(tmp_path: Path, name: str = "ab" * 24) -> Path:
    d = tmp_path / ".robocoder" / "playground_runs" / name
    (d / "work").mkdir(parents=True)
    (d / "work" / "controller.py").write_text("x = 1\n")
    return d


def test_startup_removes_leftover_run_dirs(tmp_path: Path):
    stale = _stale_dir(tmp_path)
    RunManager(tmp_path)
    assert not stale.exists()
    assert stale.parent.is_dir()


def test_startup_sweep_only_removes_run_dirs_and_never_follows_symlinks(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    stale = _stale_dir(tmp_path)
    (stale / "link").symlink_to(outside)
    base = stale.parent
    (base / ("cd" * 24)).symlink_to(outside)
    (base / "notes").mkdir()
    (base / ("ef" * 24)).write_text("a file, not a run dir")
    RunManager(tmp_path)
    assert not stale.exists()
    assert (outside / "keep.txt").read_text() == "keep"
    assert sorted(p.name for p in base.iterdir()) == ["cd" * 24, "ef" * 24, "notes"]


@pytest.mark.parametrize("linked", [".robocoder", ".robocoder/playground_runs"])
def test_startup_sweep_skips_a_symlinked_base(tmp_path: Path, linked: str):
    elsewhere, root = tmp_path / "elsewhere", tmp_path / "root"
    root.mkdir()
    stale = _stale_dir(elsewhere)
    link = root / linked
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(elsewhere / linked)
    RunManager(root)
    assert stale.is_dir()


def test_startup_sweep_leaves_a_live_servers_run_alone(tmp_path: Path):
    solve_fn, _, get_gate, get_entered = _make_gated_solver()
    live = RunManager(tmp_path, transport=FakeTransport(), solve_fn=solve_fn)
    run = live.start({**BODY, "model": "live"}, CANARY_1)
    try:
        assert get_entered("live").wait(5)
        RunManager(tmp_path)  # e.g. a second `robocoder serve` on another port
        assert run.dir.is_dir()
    finally:
        get_gate("live").set()
        run.thread.join(5)
    RunManager(tmp_path)
    assert run.dir.is_dir()  # finished, but the live server still serves it


def _finished_past_ttl(mgr: RunManager) -> Run:
    run = mgr.start(dict(BODY), CANARY_1)
    run.thread.join(5)
    assert run.done
    run.finished_at -= FINISHED_TTL_S + 1
    return run


@pytest.mark.parametrize("trigger", ["get", "start"])
def test_expiry_is_lazy_until_next_get_or_start(tmp_path: Path, trigger: str):
    mgr = RunManager(tmp_path, transport=FakeTransport(), solve_fn=lambda *a, **k: SimpleNamespace(
        solved=True, attempts_used=1, stopped_reason=None))
    run = _finished_past_ttl(mgr)
    mgr.active_id()
    assert run.id in mgr.runs and run.dir.is_dir()  # no timer: past its TTL but still listed
    if trigger == "get":
        assert mgr.get(run.id) is None
    else:
        mgr.start(dict(BODY), CANARY_1).thread.join(5)
    assert run.id not in mgr.runs and not run.dir.exists()


def test_expired_dir_is_deleted_outside_the_manager_lock(tmp_path: Path, monkeypatch):
    mgr = RunManager(tmp_path, transport=FakeTransport(), solve_fn=lambda *a, **k: SimpleNamespace(
        solved=True, attempts_used=1, stopped_reason=None))
    run = _finished_past_ttl(mgr)
    locked, rmtree = [], shutil.rmtree

    def spy(*args, **kwargs):
        locked.append(mgr._lock.locked())
        return rmtree(*args, **kwargs)

    monkeypatch.setattr("robocoder.runs.shutil.rmtree", spy)
    assert mgr.get(run.id) is None
    assert locked == [False]  # a big cleanup must not stall the queue


# --- W3c: job list
def _list(srv) -> list[dict]:
    status, _, data = req(srv, "GET", "/api/runs")
    assert status == 200
    body = json.loads(data)
    assert set(body) == {"runs"}
    return body["runs"]


def test_job_list_shows_every_job_newest_first_without_cancel_tokens(mk_stub):
    solve_fn, _, get_gate, get_entered = _make_gated_solver()
    srv = mk_stub(solve_fn)
    assert _list(srv) == []
    jobs = []
    for name, key in (("job-1", CANARY_1), ("job-2", CANARY_2), ("job-3", CANARY_3)):
        jobs.append(start_run(srv, body={**BODY, "model": name}, key=key)[1])
    d1, d2, d3 = jobs
    assert get_entered("job-1").wait(5)
    rows = _list(srv)
    assert [(r["run_id"], r["status"], r["position"]) for r in rows] == [
        (d3["run_id"], "queued", 2), (d2["run_id"], "queued", 1), (d1["run_id"], "running", None)]
    assert rows == [snap(srv, r["run_id"]) for r in rows]  # same fields as GET /api/runs/<id>
    assert post(srv, path=f"/api/runs/{d3['run_id']}/cancel", extra={"X-Cancel-Token": d3["cancel_token"]})[0] == 204
    get_gate("job-1").set()
    wait_terminal(srv, d1["run_id"])
    assert get_entered("job-2").wait(5)
    assert [r["status"] for r in _list(srv)] == ["cancelled", "running", "finished"]
    raw = req(srv, "GET", "/api/runs")[2].decode()
    assert "QUEUECANARY" not in raw and not any(d["cancel_token"] in raw for d in jobs)
    get_gate("job-2").set()
    wait_terminal(srv, d2["run_id"])


def test_job_list_and_snapshot_redact_a_key_pasted_as_the_model(mk_stub):
    solve_fn, _, get_gate, _ = _make_gated_solver()
    srv = mk_stub(solve_fn)
    get_gate(CANARY_2).set()
    st, d = start_run(srv, body={**BODY, "model": CANARY_2}, key=CANARY_1)
    assert st == 202  # a key matches the model name pattern
    wait_terminal(srv, d["run_id"])
    (row,) = _list(srv)
    assert row["model"] == "[REDACTED]" and row["run_id"] == d["run_id"]
    assert snap(srv, d["run_id"]) == row  # GET /api/runs/<id> redacts it too


def test_job_list_keeps_the_get_guards(mk_stub):
    srv = mk_stub(_make_gated_solver()[0])
    assert req(srv, "GET", "/api/runs", host="evil.example")[0] == 403
    assert req(srv, "GET", "/api/runs", {"Origin": "http://evil.example"})[0] == 403
    status, _, body = req(srv, "HEAD", "/api/runs")
    assert (status, body) == (200, b"")
    assert req(srv, "GET", "/api/runs/")[0] == 404


def test_non_loopback_clients_never_learn_run_ids(tmp_path: Path):
    solve_fn, _, get_gate, get_entered = _make_gated_solver()
    (tmp_path / "web").mkdir()
    srv = make_server(root=tmp_path, host="0.0.0.0", port=0, allow_non_loopback=True)
    srv.manager = RunManager(tmp_path, transport=FakeTransport(), solve_fn=solve_fn)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        st, d = start_run(srv, body={**BODY, "model": "remote"}, key=CANARY_1)
        assert st == 202 and get_entered("remote").wait(5)
        for host in ("default", f"192.168.1.10:{srv.server_address[1]}"):
            status, _, body = req(srv, "GET", "/api/runs", host=host)
            assert (status, json.loads(body)) == (403, {"error": "forbidden"})
            session = json.loads(req(srv, "GET", "/api/session", host=host)[2])
            assert session["active_run_id"] is None
        assert snap(srv, d["run_id"])["status"] == "running"  # the starter still has its own id
    finally:
        get_gate("remote").set()
        srv.manager.runs[d["run_id"]].thread.join(5)
        srv.shutdown()
        srv.server_close()
