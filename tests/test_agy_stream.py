"""agy runs with --output-format stream-json: its events reach agent.log as they arrive, so a call that times out keeps its trace."""
from __future__ import annotations

import dataclasses
import json
import os
import threading
import time
from pathlib import Path

import pytest

from robocoder.agents import make_agent
from robocoder.agents.agy import agy_limit_text, parse_agy_result
from robocoder.agents.base import agent_failure_summary, result_documents
from robocoder.chain import result_digest
from robocoder.leakaudit import scan_text
from robocoder.loop import detect_agent_limit, solve
from robocoder.model_output import _from_log
from robocoder.tasks import get_task
from robocoder.types import RunResult

QUOTA = "Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 52m15s."


def init(**kw) -> dict:
    return {"event": "init", "conversation_id": "c1", "init": {"cwd": "/w", "tools": ["edit_file"], "permission_mode": "always-proceed", **kw}}


def step(i: int, kind: str, state: str = "DONE", **kw) -> dict:
    return {"event": "step_update", "step_update": {"conversation_id": "c1", "step_index": i, "state": state, "step_type": kind, **kw}}


def usage(i: int, o: int, t: int) -> dict:
    return {"input_tokens": i, "output_tokens": o, "thinking_tokens": t, "cache_read_tokens": 0, "total_tokens": i + o}


def result(status: str = "SUCCESS", response: str = "done", **kw) -> dict:
    return {"event": "result", "result": {"conversation_id": "c1", "status": status, "response": response, "num_turns": 1,
                                          "usage": usage(10418, 589, 551), **kw}}


PARTIAL = [init(), step(0, "user_input"), step(1, "agent_response", usage=usage(100, 20, 15), text_delta="Reading."),
           step(2, "tool", tool_name="read_file", tool_info={"name": "read_file", "parameters": {"path": "TASK.md"}}),
           step(3, "agent_response", usage=usage(200, 30, 25)), step(4, "tool", "ACTIVE", tool_name="edit_file")]


def lines(*events: dict) -> str:
    return "".join(json.dumps(e) + "\n" for e in events)


def fake_agy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    (d / "agy").write_text('#!/bin/bash\n[ "$1" = --version ] && { echo 1.6.7; exit 0; }\n' + body)
    (d / "agy").chmod(0o755)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")


def emit(tmp_path: Path, name: str, *events: dict) -> str:
    (tmp_path / name).write_text(lines(*events))
    return f"cat {tmp_path / name}\n"


def call(tmp_path: Path, timeout: float = 20.0):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return make_agent("agy", "gemini-4-neon-high", timeout, jail="none").write_controller(work, "p")


def events_of(log: str) -> list[dict]:
    return [json.loads(x) for x in log.splitlines() if x.startswith("{")]


def test_finished_stream_gives_usage_reply_and_stamped_log(tmp_path, monkeypatch) -> None:
    fake_agy(tmp_path, monkeypatch, 'printf "%s\\n" "$@" > argv.txt\n' + emit(tmp_path, "s", *PARTIAL[:4], result()))
    r = call(tmp_path)
    argv = (tmp_path / "work" / "argv.txt").read_text().split("\n")
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert r.ok and (r.input_tokens, r.output_tokens, r.cost_usd) == (10418, 589, None)
    assert r.reported_model is None and r.progress is None
    log = r.log_path.read_text()
    got = events_of(log)
    assert [e["event"] for e in got] == ["init", *["step_update"] * 3, "result"]
    assert all(e["received_at"] and e["elapsed_s"] >= 0 for e in got)
    assert _from_log(log) == ("done", "SUCCESS", False)


def test_log_grows_while_the_call_runs(tmp_path, monkeypatch) -> None:
    fake_agy(tmp_path, monkeypatch, emit(tmp_path, "s", *PARTIAL) + "until [ -e go ]; do sleep 0.05; done\n" + emit(tmp_path, "r", result()))
    box: list = []
    t = threading.Thread(target=lambda: box.append(call(tmp_path)))
    t.start()
    log, end = tmp_path / "work" / "agent.log", time.monotonic() + 15
    while time.monotonic() < end and not (log.exists() and "edit_file" in log.read_text().split("\n")[-2:][0]):
        time.sleep(0.05)
    seen = log.read_text() if log.exists() else ""
    (tmp_path / "work" / "go").touch()
    t.join(20)
    assert len(events_of(seen)) == len(PARTIAL) and box[0].ok


def test_timeout_keeps_the_partial_trace_and_the_row_says_how_far_it_got(tmp_path, monkeypatch) -> None:
    fake_agy(tmp_path, monkeypatch, emit(tmp_path, "s", *PARTIAL) + "printf '{\"event\":\"step_up'\nsleep 60\n")
    agent = make_agent("agy", "gemini-4-neon-high", 2.0, jail="none")
    run = solve(get_task("arm_reach"), agent, 1, tmp_path / "runs", tmp_path / "results", render=False, jail="none", max_consecutive_agent_errors=1)
    assert run.stopped_reason == "agent_error"
    e = run.agent_errors[0]
    p = e.progress
    assert p["events"] == 6 and p["last_event"] == "tool edit_file (active)"
    assert 0 <= p["last_event_s"] < 2 and p["last_event_at"].startswith("20")
    assert (p["turns"], p["tool_calls"]) == (2, 2)
    assert (p["input_tokens"], p["output_tokens"], p["thinking_tokens"]) == (300, 50, 40)
    assert e.input_tokens is None and e.cause["kind"] == "timeout" and "tool edit_file (active)" in e.cause["detail"]
    log = (tmp_path / "runs" / "agent_error_1" / "agent.log").read_text()
    assert log.count('"event"') == 7  # the last one is cut
    assert "timed out after 2 s" in log
    saved = RunResult.from_json(next((tmp_path / "results").glob("*.json")).read_text())
    assert saved.agent_errors[0].progress == p


def test_timeout_without_output_says_so(tmp_path, monkeypatch) -> None:
    fake_agy(tmp_path, monkeypatch, "sleep 60\n")
    assert call(tmp_path, 1.0).progress == {"events": 0}


def test_secret_split_over_text_deltas_is_redacted(tmp_path, monkeypatch) -> None:
    key = "sk-ant-" + "a1B2" * 6
    monkeypatch.setenv("GEMINI_API_KEY", "plain-secret-value-42")
    parts = [step(1, "agent_response", "ACTIVE", text_delta=t) for t in ("key ", key[:12], key[12:], " and plain-sec", "ret-value-42")]
    for tail in ([step(1, "agent_response", text_delta=".", usage=usage(1, 2, 0)), result()], []):
        fake_agy(tmp_path, monkeypatch, emit(tmp_path, "s", init(), *parts, *tail) + ("" if tail else "sleep 60\n"))
        log = call(tmp_path, 20.0 if tail else 1.5).log_path.read_text()
        assert key[12:] not in log and "ret-value-42" not in log
        merged = [e["step_update"] for e in events_of(log) if e["event"] == "step_update"]
        assert len(merged) == 1 and merged[0]["text_delta"] == "key [REDACTED] and [REDACTED]" + ("." if tail else "")


def test_log_planted_by_the_agent_is_replaced(tmp_path, monkeypatch) -> None:
    victim = tmp_path / "victim"
    victim.write_text("keep")
    fake_agy(tmp_path, monkeypatch, emit(tmp_path, "s", init()) + f"sleep 0.5; rm -f agent.log; ln -s {victim} agent.log\n" + emit(tmp_path, "r", result()))
    log = call(tmp_path).log_path
    assert victim.read_text() == "keep" and not log.is_symlink() and '"result"' in log.read_text()


def test_limit_in_result_is_found_and_model_text_is_not() -> None:
    err = lines(init(), result("ERROR", "", error=QUOTA))
    assert detect_agent_limit(agy_limit_text(err)) and QUOTA in agent_failure_summary(err)
    talk = [step(1, "agent_response", text_delta="usage limit 429 quota"), step(2, "tool", tool_info={"output": "quota"})]
    assert detect_agent_limit(agy_limit_text(lines(init(), *talk, result()))) is None
    cut = lines(init(), *talk) + '{"event":"step'
    assert detect_agent_limit(agy_limit_text(cut)) is None and agent_failure_summary(cut) == ""
    assert detect_agent_limit(agy_limit_text(lines(init()) + "error: RESOURCE_EXHAUSTED\n"))
    assert parse_agy_result(cut) == (None, None, None) and result_documents(cut)


def test_reading_the_task_files_is_no_leak() -> None:
    from robocoder.loop import CONTRACT
    task = get_task("arm_reach")
    text = task.readme_path.read_text() + CONTRACT.format(action_dim=2, low=-1, high=1)
    log = lines(init(cwd="/tmp/robocoder_attempts_ab/call_1"), step(1003, "tool", tool_name="read_file", tool_info={"output": text}, usage=usage(1003, 1004, 0)))
    assert scan_text(log, source="agent.log", task=task) == []


def test_rows_without_progress_keep_their_json_and_digest(tmp_path, monkeypatch) -> None:
    fake_agy(tmp_path, monkeypatch, "echo boom >&2; exit 1\n")
    agent = make_agent("agy", "m", 5.0, jail="none")
    run = solve(get_task("arm_reach"), agent, 1, tmp_path / "runs", render=False, jail="none", max_consecutive_agent_errors=1)
    assert "progress" not in json.loads(run.to_json())["agent_errors"][0]
    more = dataclasses.replace(run, agent_errors=[dataclasses.replace(run.agent_errors[0], progress={"events": 1})])
    assert result_digest(more) != result_digest(run)
    from robocoder.chain import agent_error_payload
    assert "progress" not in agent_error_payload(run.agent_errors[0])


def test_flood_of_output_does_not_outlast_the_time_limit(tmp_path, monkeypatch) -> None:
    line = json.dumps(step(1, "tool", "ACTIVE", tool_name="run_command"))
    fake_agy(tmp_path, monkeypatch, f"yes '{line}' | head -c 400000000\nsleep 60\n")
    monkeypatch.setattr("robocoder.agents.base.STREAM_BACKLOG", 1 << 20)
    start = time.monotonic()
    r = call(tmp_path, 2.0)
    assert time.monotonic() - start < 15 and r.failure.problem == "timeout"
    log = r.log_path.read_text()
    assert "bytes of output skipped" in log and r.progress["last_event"] == "tool run_command (active)"


def test_many_text_pieces_are_joined_in_linear_time(tmp_path) -> None:
    from robocoder.agents.stream import StreamLog
    s = StreamLog(tmp_path / "log")
    piece = (json.dumps(step(1, "agent_response", "ACTIVE", text_delta="~" * 100)) + "\n").encode()
    start = time.monotonic()
    for _ in range(60):
        s.feed(piece * 1000)
    s.close()
    assert time.monotonic() - start < 10 and s.text().count("~") == 6_000_000


def test_error_document_between_events_is_scanned() -> None:
    log = lines(init(), PARTIAL[2], {"error": {"message": QUOTA}})
    assert detect_agent_limit(agy_limit_text(log)) and "52m15s" in agy_limit_text(log) and QUOTA in agent_failure_summary(log)


def test_refused_call_leaves_no_open_file(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("robocoder.agents.base.resolve_jail_mode", lambda jail: "none")
    work = tmp_path / "work"
    work.mkdir()
    before = len(os.listdir("/dev/fd"))
    for _ in range(5):
        r = make_agent("agy", "m", 5.0, jail="auto").write_controller(work, "p")
        assert r.failure.problem == "no_jail" and "refusing" in r.log_path.read_text()
    assert len(os.listdir("/dev/fd")) == before
