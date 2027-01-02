"""Issue #8: built-in claude/agy adapters must not read the model's own prose as a usage limit."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from robocoder.agents import make_agent
from robocoder.agents.agy import AgyAgent
from robocoder.agents.claude import ClaudeAgent
from robocoder.loop import detect_agent_limit, solve
from robocoder.tasks import get_task

PROSE = "I added a force quota and handled the rate limit / HTTP 429 case; controller.py unchanged"


def claude_doc(result: str, is_error: bool) -> str:
    return json.dumps({"type": "result", "is_error": is_error, "result": result, "usage": {"input_tokens": 1, "output_tokens": 1}})


def limit_of(agent, log: str):
    return detect_agent_limit(agent.limit_text(log))


CLAUDE = ClaudeAgent()
AGY = AgyAgent()


# ------------------------------------------------------------------ claude units

def test_claude_prose_non_error_is_not_limit() -> None:
    assert limit_of(CLAUDE, claude_doc(PROSE, False)) is None


def test_claude_prose_in_stdout_with_clean_stderr_is_not_limit() -> None:
    assert limit_of(CLAUDE, claude_doc(PROSE, False) + "\n--- stderr ---\nwarning: something harmless") is None


def test_claude_error_result_is_limit() -> None:
    assert limit_of(CLAUDE, claude_doc("Claude AI usage limit reached|1700000000", True)) is not None


def test_claude_error_field_is_scanned() -> None:
    log = json.dumps({"type": "result", "is_error": False, "result": "ok", "error": "rate limit exceeded"})
    assert limit_of(CLAUDE, log) is not None


def test_claude_non_json_crash_is_limit() -> None:
    assert limit_of(CLAUDE, "Error: 429 Too Many Requests, rate limit exceeded") is not None


def test_claude_stderr_429_is_limit() -> None:
    log = claude_doc("done", False) + "\n--- stderr ---\nAPI Error: 429 rate_limit_error"
    assert limit_of(CLAUDE, log) is not None


def test_claude_robocoder_marker_line_is_limit() -> None:
    log = claude_doc("done", False) + "\n--- robocoder: exit code 75 is configured as rate limited ---\n"
    assert limit_of(CLAUDE, log) is not None


# ------------------------------------------------------------------ agy units

def agy_doc(response: str, status: str = "SUCCESS", **extra) -> str:
    return json.dumps({"conversation_id": "c", "status": status, "response": response, "duration_seconds": 1.0,
                       "num_turns": 1, "usage": {"total_tokens": 3}, **extra})


def test_agy_command_requests_stream_json_output(tmp_path: Path, bin_dir: Path) -> None:
    write_cli(bin_dir, "agy", 'printf "%s\\n" "$@" > argv.txt\n')
    AgyAgent(jail="none", timeout=20.0).write_controller(tmp_path, "p")
    argv = (tmp_path / "argv.txt").read_text().split()
    assert argv[argv.index("--output-format") + 1] == "stream-json"


def test_agy_success_prose_is_not_limit() -> None:
    assert limit_of(AGY, agy_doc(PROSE)) is None


def test_agy_error_status_response_is_limit() -> None:
    assert limit_of(AGY, agy_doc("usage limit reached", "ERROR")) is not None


def test_agy_error_field_is_limit() -> None:
    assert limit_of(AGY, agy_doc("", "ERROR", error="RESOURCE_EXHAUSTED")) is not None


def test_agy_non_json_tail_is_limit() -> None:
    assert limit_of(AGY, "x" * 900 + "\nRESOURCE_EXHAUSTED: quota exceeded") is not None


def test_agy_timeout_stdout_prose_is_not_limit() -> None:
    assert limit_of(AGY, PROSE + "\n--- timed out after 1s ---\n") is None


def test_agy_timeout_stderr_limit_is_limit() -> None:
    assert limit_of(AGY, "partial\n--- stderr ---\n429 Too Many Requests\n--- timed out after 1s ---\n") is not None


def test_agy_stderr_resource_exhausted_is_limit() -> None:
    assert limit_of(AGY, agy_doc("ok") + "\n--- stderr ---\nRESOURCE_EXHAUSTED: quota") is not None


# ------------------------------------------------------------------ end to end

def write_cli(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text("#!/bin/bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def bin_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "bin"
    d.mkdir()
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    return d


def run_solve(tmp_path: Path, name: str):
    agent = make_agent(name, "default", 20.0, jail="none")
    return solve(get_task("arm_reach"), agent, max_attempts=1, out_dir=tmp_path / "runs",
                 results_dir=tmp_path / "results", render=False)


def test_claude_e2e_prose_quota_is_evaluated(bin_dir: Path, tmp_path: Path) -> None:
    doc = claude_doc(PROSE, False).replace("'", "'\\''")
    write_cli(bin_dir, "claude", f"echo '{doc}'\n")
    run = run_solve(tmp_path, "claude")
    assert run.stopped_reason != "agent_limit"
    assert run.attempts_used == 1


def test_claude_e2e_real_limit_stops(bin_dir: Path, tmp_path: Path) -> None:
    doc = claude_doc("Claude AI usage limit reached|1700000000", True).replace("'", "'\\''")
    write_cli(bin_dir, "claude", f"echo '{doc}'\nexit 1\n")
    run = run_solve(tmp_path, "claude")
    assert run.stopped_reason == "agent_limit"
    assert run.attempts_used == 0


def run_agy(tmp_path: Path, timeout: float = 20.0):
    agent = make_agent("agy", "default", timeout, jail="none")
    return solve(get_task("arm_reach"), agent, max_attempts=1, out_dir=tmp_path / "runs",
                 results_dir=tmp_path / "results", render=False, max_consecutive_agent_errors=1)


def shq(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def test_agy_e2e_json_success_prose_is_evaluated(bin_dir: Path, tmp_path: Path) -> None:
    write_cli(bin_dir, "agy", f"echo {shq(agy_doc(PROSE))}\n")
    run = run_agy(tmp_path)
    assert run.stopped_reason != "agent_limit"
    assert run.attempts_used == 1


def test_agy_e2e_timeout_with_prose_is_agent_failed(bin_dir: Path, tmp_path: Path) -> None:
    write_cli(bin_dir, "agy", f"echo {shq(PROSE)}\nsleep 30\n")
    run = run_agy(tmp_path, timeout=1.0)
    assert run.stopped_reason == "agent_error"
    assert run.agent_errors[0].reason == "agent_failed"


def test_agy_e2e_long_non_json_limit_exit1_stops(bin_dir: Path, tmp_path: Path) -> None:
    write_cli(bin_dir, "agy", f"printf 'progress %.0s' $(seq 1 100)\necho\necho 'RESOURCE_EXHAUSTED: quota exceeded'\nexit 1\n")
    run = run_agy(tmp_path)
    assert run.stopped_reason == "agent_limit"
    assert run.attempts_used == 0


def test_agy_e2e_json_error_status_stops(bin_dir: Path, tmp_path: Path) -> None:
    write_cli(bin_dir, "agy", f"echo {shq(agy_doc('usage limit reached', 'ERROR'))}\nexit 1\n")
    run = run_agy(tmp_path)
    assert run.stopped_reason == "agent_limit"


def test_agy_e2e_stderr_429_stops(bin_dir: Path, tmp_path: Path) -> None:
    write_cli(bin_dir, "agy", "echo '429 Too Many Requests' >&2\nexit 1\n")
    run = run_agy(tmp_path)
    assert run.stopped_reason == "agent_limit"


# --- review round 2: non-dict JSON, log tail structure ---

@pytest.mark.parametrize("payload", [
    json.dumps([{"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded"}}]),
    json.dumps("RESOURCE_EXHAUSTED: quota exceeded"),
    "429",
])
def test_non_dict_json_agy_limit_detected(payload: str) -> None:
    assert limit_of(AGY, payload) is not None


@pytest.mark.parametrize("payload", [
    json.dumps([{"type": "result", "is_error": True, "result": "Claude AI usage limit reached"}]),
    "429",
])
def test_non_dict_json_claude_limit_detected(payload: str) -> None:
    assert limit_of(CLAUDE, payload) is not None


def test_result_documents_flattens_lists_and_none_for_non_dict() -> None:
    from robocoder.agents.base import result_documents
    assert result_documents('[{"a": 1}, 2, {"b": 3}]') == [{"a": 1}, {"b": 3}]
    assert result_documents("429") is None
    assert result_documents('"x"') is None
    assert result_documents("[1, 2]") is None


def test_split_agent_log_stderr_embedded_timed_out_kept() -> None:
    from robocoder.agents.base import split_agent_log
    log = '{"a":1}\n--- stderr ---\nattempt 1\n--- timed out waiting\nHTTP 429 Too Many Requests\n'
    stdout, stderr, markers, timed_out = split_agent_log(log)
    assert "HTTP 429" in stderr and not timed_out and stdout == '{"a":1}'
    assert detect_agent_limit(AGY.limit_text(log)) is not None
    assert detect_agent_limit(CLAUDE.limit_text(log)) is not None


def test_split_agent_log_real_timeout_suffix_and_markers() -> None:
    from robocoder.agents.base import split_agent_log
    log = "out\n--- stderr ---\nerr\n--- timed out after 5 s ---"
    assert split_agent_log(log) == ("out", "err", [], True)
    log = "out\n--- robocoder: exit code 1 ---\n"
    assert split_agent_log(log) == ("out", "", ["--- robocoder: exit code 1 ---"], False)
    log = "out\n--- stderr ---\nerr\n--- robocoder: x ---\n"
    stdout, stderr, markers, timed_out = split_agent_log(log)
    assert (stdout, stderr, len(markers), timed_out) == ("out", "err", 1, False)


def test_agy_stderr_embedded_timed_out_does_not_suppress_stdout_scan() -> None:
    log = "RESOURCE_EXHAUSTED: quota exceeded\n--- stderr ---\nupstream note:\n--- timed out waiting for token\n"
    assert limit_of(AGY, log) is not None


def test_agy_real_timeout_suppresses_stdout_scan() -> None:
    log = f"{PROSE}\n--- timed out after 5 s ---"
    assert limit_of(AGY, log) is None


def test_benign_marker_after_success_doc_no_false_positive() -> None:
    marker = "\n--- robocoder: note ---\n"
    assert limit_of(CLAUDE, claude_doc(PROSE, False) + marker) is None
    assert limit_of(AGY, json.dumps({"status": "SUCCESS", "response": PROSE}) + marker) is None


# --- issue #110: weekly limit reported through api_error* fields ---

WEEKLY_LIMIT = {
    "is_error": True,
    "api_error_status": 429,
    "api_error_type": "rate_limit_error",
    "api_error_origin": "first_party",
    "api_error": "usage_limit_reached",
    "result": "You've hit your weekly limit · resets Dec 24, 2am (Asia/Seoul)",
}
ORDINARY_ERROR = {
    "is_error": True,
    "api_error_status": 500,
    "api_error_type": "api_error",
    "api_error_origin": "first_party",
    "api_error": "internal_server_error",
    "result": "API Error: Internal server error (joint limit of 2.0 rad kept)",
}


def test_claude_e2e_weekly_limit_stops_on_first_call(bin_dir: Path, tmp_path: Path) -> None:
    calls = tmp_path / "calls"
    write_cli(bin_dir, "claude", f"echo $1 >> {calls}\necho {shq(json.dumps(WEEKLY_LIMIT, ensure_ascii=False))}\nexit 1\n")
    run = run_solve(tmp_path, "claude")
    assert run.stopped_reason == "agent_limit"
    assert [e.reason for e in run.agent_errors] == ["agent_limit"]
    assert run.attempts_used == 0
    assert calls.read_text().split().count("-p") == 1  # no retry (robocoder also runs `claude --version`)


def test_claude_e2e_ordinary_api_error_is_still_agent_error(bin_dir: Path, tmp_path: Path) -> None:
    write_cli(bin_dir, "claude", f"echo {shq(json.dumps(ORDINARY_ERROR))}\nexit 1\n")
    run = run_solve(tmp_path, "claude")
    assert run.stopped_reason == "agent_error"
    assert [e.reason for e in run.agent_errors] == ["agent_failed"] * 3


@pytest.mark.parametrize("field", ["api_error_status", "api_error_type", "api_error", "result"])
def test_claude_each_weekly_limit_field_is_enough(field: str) -> None:
    assert limit_of(CLAUDE, json.dumps({"is_error": True, field: WEEKLY_LIMIT[field]})) is not None


def test_claude_plural_weekly_limits_is_limit() -> None:
    assert limit_of(CLAUDE, claude_doc("You've reached your weekly limits", True)) is not None


def test_claude_api_error_fields_of_non_error_result_are_ignored() -> None:
    assert limit_of(CLAUDE, json.dumps({**WEEKLY_LIMIT, "is_error": False})) is None


def test_agy_ordinary_error_is_not_limit() -> None:
    assert limit_of(AGY, agy_doc("internal error: joint limit exceeded in weekly report", "ERROR")) is None


# --- issue #113: partial claude stdout after a timeout is prose, not a limit error ---

def test_claude_timeout_stdout_prose_is_not_limit() -> None:
    assert limit_of(CLAUDE, PROSE + "\n--- timed out after 1s ---\n") is None


def test_claude_timeout_stderr_limit_is_limit() -> None:
    assert limit_of(CLAUDE, "partial\n--- stderr ---\n429 Too Many Requests\n--- timed out after 1s ---\n") is not None


def test_claude_timeout_after_error_document_is_limit() -> None:
    log = claude_doc("Claude AI usage limit reached|1700000000", True) + "\n--- timed out after 1s ---\n"
    assert limit_of(CLAUDE, log) is not None


def test_claude_e2e_timeout_with_prose_is_agent_failed(bin_dir: Path, tmp_path: Path) -> None:
    write_cli(bin_dir, "claude", f"echo {shq(PROSE)}\nsleep 30\n")
    agent = make_agent("claude", "default", 3.0, jail="none")  # 3 s: a loaded host must still get to the echo
    run = solve(get_task("arm_reach"), agent, max_attempts=1, out_dir=tmp_path / "runs",
                results_dir=tmp_path / "results", render=False, max_consecutive_agent_errors=1)
    log = next((tmp_path / "runs").rglob("agent.log")).read_text()
    assert PROSE in log and "timed out after" in log  # the partial stdout really was captured
    assert run.stopped_reason == "agent_error"
    assert [e.reason for e in run.agent_errors] == ["agent_failed"]

# --- agy quota output, as printed by agy on 2026-12-15..20 ---

AGY_QUOTA = "Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 140h37m26s."
AGY_QUOTA_LOGS = {
    "stderr": f"\n--- stderr ---\nerror: {AGY_QUOTA}\n",
    "stderr_after_partial": f"partial\n--- stderr ---\nerror: {AGY_QUOTA} (response may be truncated)\n",
    "third_party": "\n--- stderr ---\nerror: 5-hour third-party usage limit reached. Switch to Gemini models or wait for your limit to reset. Resets in 4h40m10s.\n",
    "agy_error": '\n--- stderr ---\nAGY_ERROR: {"short_error":"RESOURCE_EXHAUSTED (code 429): ' + AGY_QUOTA + '","status":"RESOURCE_EXHAUSTED","error_code":429,"retryable":true}\n',
    "json_error": json.dumps({"status": "ERROR", "response": "", "error": AGY_QUOTA}),
}


@pytest.mark.parametrize("log", AGY_QUOTA_LOGS.values(), ids=AGY_QUOTA_LOGS.keys())
def test_agy_observed_quota_output_is_limit(log: str) -> None:
    assert limit_of(AGY, log) is not None


def test_agy_e2e_quota_stops_on_first_call(bin_dir: Path, tmp_path: Path) -> None:
    calls = tmp_path / "calls"
    write_cli(bin_dir, "agy", f"echo $1 >> {calls}\necho {shq('error: ' + AGY_QUOTA)} >&2\nexit 1\n")
    run = run_solve(tmp_path, "agy")
    assert run.stopped_reason == "agent_limit"
    assert [e.reason for e in run.agent_errors] == ["agent_limit"]
    assert run.attempts_used == 0
    assert calls.read_text().split().count("-p") == 1
