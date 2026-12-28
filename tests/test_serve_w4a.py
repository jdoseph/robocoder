"""W4a, run request v2 behind POST /api/runs: `kind`, a `tasks` list, `trials`, CLI agents and server env keys."""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

from robocoder.agents.base import CliRun
from robocoder.egress import DEFAULT_HOSTS
from robocoder.runs import RunManager
from tests.fake_llm import BAD, REF, FakeTransport
from tests.test_serve import req
from tests.test_serve_runs import BODY, CANARY, DEMO, mk, sse, start_run, wait_done  # noqa: F401  mk is a fixture

CLI = {"agent": "claude", "task_id": "cartpole_balance", "max_attempts": 1}
MULTI = {k: v for k, v in BODY.items() if k != "task_id"}


@pytest.fixture(autouse=True)
def _no_version_probe(monkeypatch):
    """Provenance runs `claude --version` outside the jail, once per process: here it would start the real or the fake CLI."""
    monkeypatch.setattr("robocoder.provenance.cli_version", lambda binary: None)


@pytest.fixture()
def cli_calls(monkeypatch):
    """Replaces the process start of both CLI agents: records its arguments and writes a solving controller."""
    calls = []

    def run_cli(cmd, workdir, timeout, **kw):
        calls.append({"cmd": cmd, "timeout": timeout, **kw})
        (workdir / "controller.py").write_text(REF)
        return CliRun(True, 0.1, "{}", 0)
    monkeypatch.setattr("robocoder.agents.claude.run_cli_ex", run_cli)
    monkeypatch.setattr("robocoder.agents.agy.run_cli_ex", run_cli)
    return calls


def recording_solver(seen, results=None):
    def solve(task, agent, max_attempts, out_dir, results_dir=None, render=False, on_event=None, cancel=None, trial=0):
        seen.append(SimpleNamespace(task=task.name, trial=trial, out_dir=out_dir, results_dir=results_dir, agent=agent, attempts=max_attempts))
        solved, used, why = (results or {}).get((task.name, trial), (True, 1, None))
        on_event({"type": "run_started", "task": task.name, "agent": agent.name, "model": agent.model, "max_attempts": max_attempts})
        on_event({"type": "attempt_started", "attempt": 1, "call": 1})
        on_event({"type": "run_finished", "solved": solved, "attempts_used": used, "stopped_reason": why})
        return SimpleNamespace(solved=solved, attempts_used=used, stopped_reason=why)
    return solve


# --- kind

def test_kind_run_is_the_default_and_may_be_named(mk):
    srv = mk(FakeTransport())
    for body in (BODY, {**BODY, "kind": "run"}):
        status, d = start_run(srv, body=body)
        assert status == 202
        snap = wait_done(srv, d["run_id"])
        assert snap["kind"] == "run" and snap["summary"] == {"solved": True, "attempts_used": 1, "stopped_reason": None}


@pytest.mark.parametrize("kind", ["eval", "suite", "verify", "official", "", None, 1, True, ["run"], {"a": 1}])
def test_other_kinds_are_400(mk, kind):
    srv = mk(FakeTransport())
    assert start_run(srv, body={**BODY, "kind": kind}) == (400, {"error": "unknown kind"})
    assert srv.manager.runs == {}


# --- CLI agents

@pytest.mark.parametrize("agent", ["claude", "agy"])
def test_cli_agent_runs_without_a_key_under_the_robocoder_run_jail_and_egress(mk, tmp_path, cli_calls, agent):
    t = FakeTransport()
    srv = mk(t)
    status, d = start_run(srv, body={**CLI, "agent": agent}, key=None)
    assert status == 202
    ev = sse(srv, d["run_id"])
    assert ev[0][1] == "run_started" and ev[0][2]["agent"] == agent and ev[-1][2]["solved"] is True
    snap = wait_done(srv, d["run_id"])
    assert (snap["status"], snap["provider"], snap["model"]) == ("finished", agent, "default")
    assert len(cli_calls) == 1 and t.calls == 0
    call = cli_calls[0]
    assert call["cmd"][0] == agent and "--model" not in call["cmd"]
    # the `robocoder run` defaults: --jail auto (refuses to start without bwrap) and the --egress allowlist
    assert call["jail"] == "auto" and tuple(call["egress_hosts"]) == tuple(DEFAULT_HOSTS[agent]) != ()
    assert call["timeout"] == 600.0
    assert not (tmp_path / "results").exists()


def test_cli_agent_takes_a_model_and_three_attempts_by_default(mk):
    seen = []
    srv = mk(FakeTransport())
    srv.manager = RunManager(srv.root, solve_fn=recording_solver(seen))
    status, d = start_run(srv, body={"agent": "claude", "task_id": "cartpole_balance", "model": "claude-test-1"}, key="")
    assert status == 202
    wait_done(srv, d["run_id"])
    assert seen[0].agent.model == "claude-test-1" and seen[0].attempts == 3


def test_cli_agent_without_bwrap_is_refused_not_run_unjailed(mk, tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    marker = tmp_path / "ran"
    (bindir / "claude").write_text(f"#!/bin/sh\ntouch {marker}\n")
    (bindir / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setattr("robocoder.sandbox.bwrap_available", lambda: False)
    srv = mk(FakeTransport())
    status, d = start_run(srv, body=CLI, key=None)
    assert status == 202
    snap = wait_done(srv, d["run_id"])
    assert snap["summary"]["solved"] is False and snap["summary"]["stopped_reason"] == "agent_error"
    assert not marker.exists()


@pytest.mark.parametrize("body,reason", [
    ({**CLI, "agent": "evil"}, "unknown agent"), ({**CLI, "agent": "Claude"}, "unknown agent"),
    ({**CLI, "agent": "/bin/sh"}, "unknown agent"), ({**CLI, "agent": {"a": 1}}, "unknown agent"),
    ({**CLI, "provider": "anthropic"}, "unknown field"), ({**CLI, "api_key": "x"}, "unknown field"),
    ({**CLI, "jail": "none"}, "unknown field"), ({**CLI, "egress": "off"}, "unknown field"),
    ({**CLI, "spec": "/etc/passwd"}, "unknown field"), ({**CLI, "results_dir": "results"}, "unknown field"),
    ({**CLI, "official": True}, "unknown field"), ({**DEMO, "model": "m"}, "unknown field"),
    ({**CLI, "model": "--dangerously-skip-permissions"}, "bad model"), ({**CLI, "model": None}, "bad model"),
    ({**CLI, "max_attempts": 9}, "bad max_attempts"),
])
def test_bad_cli_bodies_are_400(mk, cli_calls, body, reason):
    srv = mk(FakeTransport())
    assert start_run(srv, body=body, key=None) == (400, {"error": reason})
    assert srv.manager.runs == {} and cli_calls == []


def test_cli_agent_refuses_an_api_key_and_never_echoes_it(mk, cli_calls, capfd):
    srv = mk(FakeTransport())
    assert start_run(srv, body=CLI) == (400, {"error": "the claude agent takes no api key"})
    out = capfd.readouterr()
    assert srv.manager.runs == {} and cli_calls == [] and "CANARY" not in out.out + out.err


# --- tasks and trials

def test_tasks_and_trials_run_in_order_as_one_job(mk, tmp_path):
    seen = []
    srv = mk(FakeTransport())
    srv.manager = RunManager(tmp_path, transport=FakeTransport(), solve_fn=recording_solver(
        seen, {("arm_reach", 1): (False, 2, None)}))
    status, d = start_run(srv, body={**MULTI, "tasks": ["cartpole_balance", "arm_reach"], "trials": 2})
    assert status == 202
    ev = sse(srv, d["run_id"])
    pairs = [("cartpole_balance", 0), ("cartpole_balance", 1), ("arm_reach", 0), ("arm_reach", 1)]
    assert [(s.task, s.trial) for s in seen] == pairs
    run_dir = tmp_path / ".robocoder" / "playground_runs" / d["run_id"]
    assert len({s.out_dir for s in seen}) == 4 and all(s.out_dir.is_relative_to(run_dir) for s in seen)
    assert {s.results_dir for s in seen} == {run_dir / "results"}
    # one run_started and one run_finished (which closes the stream) per job; trials have their own pair
    assert [e[1] for e in ev] == ["run_started", *["trial_started", "attempt_started", "trial_finished"] * 4, "run_finished"]
    assert ev[0][2] == {"type": "run_started", "task": "cartpole_balance", "tasks": ["cartpole_balance", "arm_reach"], "trials": 2,
                        "agent": "http-anthropic", "model": "claude-test-1", "max_attempts": 2}
    assert [(e[2]["task"], e[2]["trial"]) for e in ev if e[1] == "attempt_started"] == pairs
    assert ev[-1][2] == {"type": "run_finished", "solved": False, "attempts_used": 5, "stopped_reason": None}
    snap = wait_done(srv, d["run_id"])
    assert (snap["status"], snap["task"], snap["tasks"], snap["trials"]) == ("finished", "cartpole_balance", ["cartpole_balance", "arm_reach"], 2)
    rows = snap["summary"].pop("results")
    assert snap["summary"] == {"solved": False, "attempts_used": 5, "stopped_reason": None}
    assert [(r["task"], r["trial"]) for r in rows] == pairs
    assert [r["solved"] for r in rows] == [True, True, True, False] and rows[-1]["attempts_used"] == 2


def test_an_incomplete_trial_does_not_stop_the_others_and_is_named_in_the_summary(mk, tmp_path):
    seen = []
    srv = mk(FakeTransport())
    srv.manager = RunManager(tmp_path, transport=FakeTransport(), solve_fn=recording_solver(
        seen, {("cartpole_balance", 0): (False, 0, "agent_error")}))
    _, d = start_run(srv, body={**BODY, "trials": 3})
    snap = wait_done(srv, d["run_id"])
    assert [s.trial for s in seen] == [0, 1, 2]  # like `robocoder run --trials 3`
    assert snap["status"] == "finished" and snap["summary"]["stopped_reason"] == "agent_error"


def test_a_crash_keeps_the_results_of_the_trials_before_it(mk, tmp_path):
    good = recording_solver([])

    def solve(*args, trial=0, **kw):
        if trial == 1:
            raise RuntimeError(f"boom {CANARY}")
        return good(*args, trial=trial, **kw)
    srv = mk(FakeTransport())
    srv.manager = RunManager(tmp_path, transport=FakeTransport(), solve_fn=solve)
    _, d = start_run(srv, body={**BODY, "trials": 3})
    snap = wait_done(srv, d["run_id"])
    assert (snap["status"], snap["error"]) == ("error", "RuntimeError") and "CANARY" not in json.dumps(snap)
    row = {"task": "cartpole_balance", "trial": 0, "solved": True, "attempts_used": 1, "stopped_reason": None}
    assert snap["summary"] == {"solved": False, "attempts_used": 1, "stopped_reason": "server_error", "results": [row]}
    assert sse(srv, d["run_id"])[-1][2] == {"type": "run_finished", "solved": False, "stopped_reason": "server_error"}


def test_trials_really_solve_and_save_their_trial_number(mk, tmp_path):
    srv = mk(FakeTransport())
    _, d = start_run(srv, body={**MULTI, "tasks": ["cartpole_balance"], "trials": 2, "max_attempts": 1})
    assert sse(srv, d["run_id"])[-1][2]["solved"] is True
    results = tmp_path / ".robocoder" / "playground_runs" / d["run_id"] / "results"
    saved = [json.loads(p.read_text()) for p in results.glob("*.json")]
    assert sorted(r["trial"] for r in saved if isinstance(r, dict) and "trial" in r) == [0, 1]
    assert not (tmp_path / "results").exists()


def test_cancel_stops_the_remaining_trials(mk):
    gate = threading.Event()
    t = FakeTransport(codes=(BAD,), gate=gate)
    srv = mk(t)
    _, d = start_run(srv, body={**BODY, "trials": 4})
    assert t.started.wait(10)
    try:
        run = srv.manager.get(d["run_id"])
        assert srv.manager.cancel(run, d["cancel_token"])
    finally:
        gate.set()
    snap = wait_done(srv, d["run_id"])
    assert t.calls == 1 and snap["status"] == "cancelled" and snap["summary"]["stopped_reason"] == "cancelled"
    assert len(snap["summary"]["results"]) == 1
    types = [e[1] for e in sse(srv, d["run_id"])]
    assert types.count("run_finished") == 1 and types[-1] == "run_finished" and types.count("trial_started") == 1


@pytest.mark.parametrize("extra,reason", [
    ({"tasks": []}, "bad tasks"), ({"tasks": "cartpole_balance"}, "bad tasks"), ({"tasks": None}, "bad tasks"),
    ({"tasks": ["cartpole_balance"] * 2}, "bad tasks"), ({"tasks": ["cartpole_balance", "nope"]}, "unknown task"),
    ({"tasks": [["cartpole_balance"]]}, "unknown task"), ({"tasks": ["../x"]}, "unknown task"),
    ({"tasks": ["cartpole_balance"], "task_id": "cartpole_balance"}, "pass task_id or tasks, not both"),
    ({"task_id": "cartpole_balance", "trials": 0}, "bad trials"), ({"task_id": "cartpole_balance", "trials": 9}, "bad trials"),
    ({"task_id": "cartpole_balance", "trials": True}, "bad trials"), ({"task_id": "cartpole_balance", "trials": "2"}, "bad trials"),
])
def test_bad_tasks_and_trials_are_400(mk, extra, reason):
    srv = mk(FakeTransport())
    assert start_run(srv, body={**MULTI, **extra}) == (400, {"error": reason})
    assert srv.manager.runs == {}


# --- server env keys (--use-env-keys)

def test_env_key_is_used_only_with_use_env_keys_and_no_header(mk, monkeypatch, tmp_path, capfd):
    monkeypatch.setenv("ANTHROPIC_API_KEY", CANARY)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    t = FakeTransport(codes=(BAD, REF))
    srv = mk(t)
    assert start_run(srv, key=None)[0] == 400
    srv.use_env_keys = True
    assert start_run(srv, body={**BODY, "provider": "openai"}, key=None) == (400, {"error": "missing or malformed api key"})
    assert start_run(srv, body={**BODY, "provider": ["anthropic"]}, key=None) == (400, {"error": "unknown provider"})
    assert srv.manager.runs == {} and t.calls == 0
    status, d = start_run(srv, key=None)
    assert status == 202
    frames, snap = json.dumps(sse(srv, d["run_id"])), json.dumps(wait_done(srv, d["run_id"]))
    jobs = req(srv, "GET", "/api/runs")[2].decode()
    assert {h["x-api-key"] for h in t.seen_headers} == {CANARY}
    status, d = start_run(srv, key="sk-from-the-header")
    assert status == 202
    wait_done(srv, d["run_id"])
    assert t.seen_headers[-1]["x-api-key"] == "sk-from-the-header"  # a header wins
    out = capfd.readouterr()
    assert "CANARY" not in frames + snap + jobs + out.out + out.err
    assert [p for p in tmp_path.rglob("*") if p.is_file() and b"CANARY" in p.read_bytes()] == []


def test_canary_key_never_lands_anywhere_in_a_multi_trial_job(mk, tmp_path, capfd):
    srv = mk(FakeTransport(mode="echo_error"))
    status, d = start_run(srv, body={**BODY, "trials": 2})
    assert status == 202
    seen = json.dumps(sse(srv, d["run_id"])) + json.dumps(wait_done(srv, d["run_id"])) + req(srv, "GET", "/api/runs")[2].decode()
    out = capfd.readouterr()
    assert "trial_finished" in seen and "CANARY" not in seen + out.out + out.err
    assert [p for p in tmp_path.rglob("*") if p.is_file() and b"CANARY" in p.read_bytes()] == []
