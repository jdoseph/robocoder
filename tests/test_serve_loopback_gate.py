"""W3d: under --allow-non-loopback the only start allowed is today's HTTP-LLM try-out run with a per-request X-Api-Key."""
from __future__ import annotations

import threading

import pytest

from robocoder.agents.base import CliRun
from robocoder.serve import make_server
from tests.fake_llm import FakeTransport
from tests.test_serve_runs import BODY, CANARY, DEMO, start_run, wait_done

FORBIDDEN = (403, {"error": "forbidden"})


@pytest.fixture(params=["127.0.0.1", "0.0.0.0"])
def srv(request, tmp_path, monkeypatch):
    for name in ("claude", "agy", "grok"):  # if the gate breaks, a test must not start the real CLI with the host's login
        monkeypatch.setattr(f"robocoder.agents.{name}.run_cli_ex", lambda *a, **k: CliRun(False, 0.0, "stub"))
    (tmp_path / "web").mkdir()
    s = make_server(root=tmp_path, host=request.param, port=0, allow_non_loopback=True, transport=FakeTransport())
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


@pytest.mark.parametrize("body", [
    {"agent": "claude", "task_id": "cartpole_balance"}, {"agent": "agy", "task_id": "cartpole_balance"}, {"agent": "grok", "task_id": "cartpole_balance"}, DEMO,
    {**BODY, "agent": "claude"}, {**BODY, "agent": None},
    *({**BODY, "kind": k} for k in ("eval", "suite", "verify", "replay", "audit", "leak_audit", "regrade", "env_check", None, ["run"])),
    {**BODY, "tasks": ["cartpole_balance"]}, {**BODY, "trials": 2}, {**BODY, "official": True}, {**BODY, "results_dir": "results"},
])
def test_everything_but_the_try_out_run_is_403(srv, body):
    for key in (None, CANARY):
        assert start_run(srv, body=body, key=key) == FORBIDDEN
    assert srv.manager.runs == {}


def test_env_keys_are_never_used(srv, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", CANARY)
    assert start_run(srv, key=None) == (400, {"error": "bad request"})
    srv.use_env_keys = True  # make_server refuses this pair; the request must be refused on its own too
    assert start_run(srv, key=None) == FORBIDDEN
    assert srv.manager.runs == {}


@pytest.mark.parametrize("extra", [{}, {"kind": "run"}])
def test_try_out_run_with_a_key_still_starts(srv, extra):
    status, d = start_run(srv, body={**BODY, **extra})
    assert status == 202 and wait_done(srv, d["run_id"])["summary"]["solved"] is True
