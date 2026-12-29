"""What the model answered is kept per attempt, and a reply without a usable controller says exactly why."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from robocoder.agents.base import AgentCallResult
from robocoder.agents.http_llm import HttpLlmAgent, extract_controller
from robocoder.loop import solve
from robocoder.tasks import get_task
from tests.fake_llm import BAD, FakeTransport
from tests.test_serve import req
from tests.test_serve_runs import CANARY, sse, start_run, start_server

KEY = "sk-ant-api03-CANARYCANARYCANARY0123456789abcdef"


def anthropic(text: str | None, stop: str | None = "end_turn", blocks: list | None = None, out: int = 9):
    content = [*(blocks or []), *([{"type": "text", "text": text}] if text is not None else [])]
    body = {"model": "claude-haiku-5-5", "content": content, "stop_reason": stop, "usage": {"input_tokens": 1200, "output_tokens": out}}
    return lambda *a: (200, json.dumps(body).encode())


THINKING = [{"type": "thinking", "thinking": "", "signature": "x"}]


def run(tmp_path: Path, agent, attempts: int = 1):
    events: list[dict] = []
    res = solve(get_task("cartpole_balance"), agent, attempts, tmp_path / "o", tmp_path / "res", render=False,
                max_consecutive_agent_errors=1, on_event=events.append)
    return res, [e for e in events if e["type"] == "attempt_finished"]


def http(tmp_path: Path, transport, provider: str = "anthropic", **kw):
    return run(tmp_path, HttpLlmAgent(provider, "claude-haiku-5-5", KEY, transport=transport, **kw))


def stored(tmp_path: Path, ev: dict) -> dict:
    return json.loads((tmp_path / "o" / ev["model_output"]).read_text())


def test_josephs_error_thinking_used_the_whole_token_limit(tmp_path: Path) -> None:
    """The reply held one thinking block and no text: "reply was:" was followed by nothing."""
    res, [ev] = http(tmp_path, anthropic(None, "max_tokens", THINKING, 4096), max_tokens=4096)
    [err] = res.agent_errors
    assert "the model used its whole 4096-token limit on thinking and wrote no text" in err.message
    assert "reply was:" not in err.message and "max_tokens" in err.message
    assert err.reason == "agent_failed"  # not agent_limit: that is an account limit
    assert err.cause["kind"] == "token_limit" and "4096-token limit" in err.cause["headline"]
    out = stored(tmp_path, ev)
    assert (out["stop_reason"], out["token_limit"], out["input_tokens"], out["output_tokens"]) == ("max_tokens", 4096, 1200, 4096)
    assert (out["reply"], out["code"], out["model"]) == ("", None, "claude-haiku-5-5")
    assert "whole 4096-token limit on thinking" in out["failure"] and "4096-token limit" in out["stop_text"]


def test_the_agent_leaves_room_for_thinking_and_the_code() -> None:
    seen = {}

    def transport(url, headers, body, timeout):
        seen.update(json.loads(body), timeout=timeout)
        return 500, b""

    with pytest.raises(RuntimeError):
        HttpLlmAgent("anthropic", "m", KEY, transport=transport).complete("s", "u")
    assert seen["max_tokens"] >= 16000 and seen["timeout"] >= 300


@pytest.mark.parametrize("text,stop,blocks,want", [
    (f"```python\n{BAD}", "max_tokens", None, "the reply hit the 4096-token limit before the code block closed"),
    ("Let me explain", "max_tokens", None, "the reply hit the 4096-token limit before it wrote the code"),
    (f"```python\nimport math\n```\n```python\n{BAD}", "max_tokens", None, "the reply hit the 4096-token limit before the code block closed"),
    (None, "max_tokens", None, "the reply hit the 4096-token limit before it wrote any text"),
    (f"```python\n{BAD}", "end_turn", None, "the reply opened a code block but never closed it"),
    ("Sorry.", "end_turn", None, "the reply had no fenced code block"),
    ("```json\n{}\n```", "end_turn", None, "none of the code blocks in the reply is Python"),
    (None, "refusal", None, "the model declined to answer"),
    (None, "tool_use", [{"type": "tool_use", "name": "x", "input": {}}], "the reply had no text, only tool_use"),
    (None, None, None, "the reply was empty"),
])
def test_the_message_names_why_there_is_no_controller(tmp_path: Path, text, stop, blocks, want) -> None:
    res, [ev] = http(tmp_path, anthropic(text, stop, blocks), max_tokens=4096)
    assert want in res.agent_errors[0].message
    assert stop is None or f"stop reason: {stop}" in res.agent_errors[0].message
    assert want in stored(tmp_path, ev)["failure"]


def test_openai_length_and_reasoning(tmp_path: Path) -> None:
    body = {"model": "gpt-x", "choices": [{"finish_reason": "length", "message": {"content": None}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 4096, "completion_tokens_details": {"reasoning_tokens": 4096}}}
    res, [ev] = http(tmp_path, lambda *a: (200, json.dumps(body).encode()), "openai", max_tokens=4096)
    assert "used its whole 4096-token limit on thinking" in res.agent_errors[0].message
    assert stored(tmp_path, ev)["stop_reason"] == "length"


@pytest.mark.parametrize("fence", ["```python controller.py\n%s```", "```python:controller.py\n%s```", '```py title="controller.py"\n%s```',
                                   "```controller.py\n%s```", "```python3\r\n%s```"])
def test_fence_label_variants(fence: str) -> None:
    code = "def controls(obs, t):\n    return [0.0]\n"
    assert extract_controller(fence % BAD) == BAD
    assert extract_controller(fence % code.replace("def controls", "x = 1\ndef other")) is not None  # known as Python by its label
    assert extract_controller((fence % BAD) + "\nHow it works:\n```text\nstdout\n```") == BAD


def test_inline_backticks_do_not_open_a_block() -> None:
    assert extract_controller("Use ```x``` and\nthen ```y```.") is None


@pytest.mark.parametrize("prose", ["Explanation: ```x``` is ok.\n\n", "```x``` is ok, says the note.\n", "Title\n~~~~~\n\n"])
def test_backticks_in_prose_do_not_swallow_the_real_block(prose: str) -> None:
    assert extract_controller(f"{prose}```python\n{BAD}```\n") == BAD


def test_a_helper_file_is_not_taken_for_the_controller() -> None:
    assert extract_controller("```python\nx = 1\n```\n```utils.py\ny = 2\n```") == "x = 1\n"


@pytest.mark.parametrize("raw", [b'{"choices": {"a": 1}}', b"[" * 100_000, b'{"choices": [{"message": {"content": ["x"]}}]}',
                                 b'{"choices": [{"message": {"content": "\\ud800"}}]}'])
def test_a_malformed_answer_is_an_agent_error_not_a_crash(tmp_path: Path, raw: bytes) -> None:
    res, [ev] = http(tmp_path, lambda *a: (200, raw), "openai")
    assert res.agent_errors[0].cause["kind"] == "bad_reply" and stored(tmp_path, ev)["failure"]


def test_a_good_attempt_keeps_reply_and_code_and_the_result_row_does_not_change(tmp_path: Path) -> None:
    reply = f"Here <b>it</b> is {KEY}\n```python\n{BAD}```"
    res, [ev] = http(tmp_path, anthropic(reply))
    out = stored(tmp_path, ev)
    assert out["reply"] == reply.replace(KEY, "[REDACTED]") and out["code"] == BAD and out["failure"] is None
    assert out["stop_reason"] == "end_turn" and out["stop_text"] == "The model finished its reply."
    assert KEY not in "".join(p.read_text(errors="replace") for p in tmp_path.rglob("*") if p.is_file())
    assert "model_output" not in res.to_json()  # rows, digests and the leak audit of the attempt directory stay as they were
    assert not list((tmp_path / "o" / "attempt_1").glob("*model_output*"))


def test_long_replies_are_capped_after_redaction(tmp_path: Path) -> None:
    from robocoder.model_output import MAX_CHARS

    text = "x" * (MAX_CHARS - 10) + KEY + "y" * 500
    _, [ev] = http(tmp_path, anthropic(text))
    out = stored(tmp_path, ev)
    assert len(out["reply"]) == MAX_CHARS and out["reply_truncated"] is True and out["reply_chars"] > MAX_CHARS
    assert "sk-ant" not in out["reply"]


class Cli:
    model, name = "default", "claude"
    jail = "none"

    def __init__(self, log: str, ok: bool = True) -> None:
        self.log, self.ok = log, ok

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        (workdir / "agent.log").write_text(self.log)
        (workdir / "controller.py").write_text(BAD)
        return AgentCallResult(self.ok, 0.1, workdir / "agent.log", 3, 4)


@pytest.mark.parametrize("log,reply,stop", [
    (json.dumps({"type": "result", "subtype": "success", "stop_reason": "end_turn", "result": "Done."}), "Done.", "end_turn"),
    (json.dumps({"type": "result", "subtype": "error_max_turns", "result": ""}), "", "error_max_turns"),
    (json.dumps({"status": "SUCCESS", "response": "I wrote it."}), "I wrote it.", "SUCCESS"),
    ('{"type":"item.completed","item":{"type":"agent_message","text":"Fixed."}}\n{"type":"turn.completed","usage":{}}', "Fixed.", None),
    ("plain words\n--- stderr ---\nwarn", "plain words", None),
])
def test_cli_agents_keep_their_final_message_and_the_file(tmp_path: Path, log, reply, stop) -> None:
    _, [ev] = run(tmp_path, Cli(log))
    out = stored(tmp_path, ev)
    assert (out["reply"], out["stop_reason"], out["code"], out["code_source"]) == (reply, stop, BAD, "file")
    assert (out["input_tokens"], out["output_tokens"]) == (3, 4)


def test_a_failed_cli_call_keeps_the_reason(tmp_path: Path) -> None:
    doc = {"is_error": True, "stop_reason": "stop_sequence", "result": "Not logged in"}
    _, [ev] = run(tmp_path, Cli(json.dumps(doc), ok=False))
    out = stored(tmp_path, ev)
    assert "Not logged in" in out["failure"] and out["code"] is None and "error" in out["stop_text"]


def test_a_storage_error_does_not_end_the_run(tmp_path: Path, monkeypatch) -> None:
    import robocoder.loop as loop
    monkeypatch.setattr(loop, "build_model_output", lambda *a, **k: 1 / 0)
    res, [ev] = http(tmp_path, anthropic(f"```python\n{BAD}```"))
    assert res.attempts_used == 1 and "model_output" not in ev


# --- the server


def test_the_server_sends_the_output_of_each_attempt(tmp_path: Path) -> None:
    srv = start_server(tmp_path, FakeTransport(codes=(BAD,)))
    try:
        _, d = start_run(srv)
        ends = [e for _, kind, e in sse(srv, d["run_id"]) if kind == "attempt_finished"]
        assert [e["output"] for e in ends] == [1, 2] and all("model_output" not in e for e in ends)
        status, _, raw = req(srv, "GET", f"/api/runs/{d['run_id']}/outputs/2")
        out = json.loads(raw)
        assert status == 200 and out["attempt"] == 2 and "def control" in out["reply"] and CANARY not in json.dumps(out)
        for bad in (f"/api/runs/{d['run_id']}/outputs/3", f"/api/runs/{d['run_id']}/outputs/0", f"/api/runs/{'0' * 48}/outputs/1"):
            assert req(srv, "GET", bad)[0] == 404
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("problem,kind,says", [("no_jail", "no_jail", "bubblewrap"), ("not_found", "cli_missing", "claude"), ("proxy_set", "network", "proxy")])
def test_a_call_that_never_reached_a_model_has_no_reply(problem, kind, says, monkeypatch) -> None:
    """The text of robocoder itself was shown under "What the model wrote"."""
    from robocoder.agents.base import AgentCallResult, AgentFailure
    from robocoder.agents.claude import ClaudeAgent
    from robocoder.explain import explain_agent_error
    from robocoder.model_output import build_model_output

    monkeypatch.setattr("robocoder.sandbox.bwrap_available", lambda: False)
    monkeypatch.setattr("robocoder.sandbox.seatbelt_available", lambda: False)
    monkeypatch.setattr("robocoder.sandbox.sys.platform", "linux")
    failure = AgentFailure(problem)
    cause = explain_agent_error(ClaudeAgent(), "agent_failed", failure, "refusing to run")
    assert cause["kind"] == kind and cause["stage"] == "before_model" and says in cause["headline"] and "--jail none" not in cause["fix"]
    call = AgentCallResult(False, 0.0, Path("agent.log"), failure=failure)
    out = build_model_output(ClaudeAgent(), call, "refusing to run", 1, None, "agent call failed: refusing to run", cause=cause)
    assert out["reply"] is None and out["stop_text"] is None
    assert out["before_model"] == {"headline": cause["headline"], "fix": cause["fix"]}


def test_a_failed_call_that_may_have_reached_a_model_is_not_marked() -> None:
    from robocoder.agents.base import AgentCallResult, AgentFailure
    from robocoder.agents.claude import ClaudeAgent
    from robocoder.explain import explain_agent_error
    from robocoder.model_output import build_model_output

    failure = AgentFailure(exit_code=1)
    cause = explain_agent_error(ClaudeAgent(), "agent_failed", failure, "fetch failed")
    assert "stage" not in cause
    out = build_model_output(ClaudeAgent(), AgentCallResult(False, 0.0, Path("agent.log"), failure=failure), "half a reply", 1, None, "x", cause=cause)
    assert out["reply"] == "half a reply" and out["before_model"] is None
