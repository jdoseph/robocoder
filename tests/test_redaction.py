import json
from pathlib import Path

import pytest

from robocoder.agents.base import AgentCallResult
from robocoder.agents.http_llm import HttpLlmAgent
from robocoder.loop import solve
from robocoder.redact import REDACTED, redact, scrub_tree
from robocoder.tasks import get_task

CANARY = "sk-test-CANARY-0000"


def test_redact_explicit_and_generic() -> None:
    assert "hunter2-secret" not in redact("x hunter2-secret y", ["hunter2-secret"])
    for key in ("sk-abcdefghijklmnop1234", "sk-ant-api03-AbCdEfGh_ijkl-1234567890"):
        out = redact(f"Authorization: Bearer {key} end", [])
        assert key not in out and REDACTED in out
    assert redact("task-handler and risk-averse", []) == "task-handler and risk-averse"
    assert redact("nothing here", [""]) == "nothing here"


@pytest.mark.parametrize("key", [  # made up: right prefix and alphabet, no real key
    "xai-" + "Fake0123456789" * 6,
    "gsk_" + "Fake0123456789" * 4,
    "AIza" + "Fake-0123_456789" * 2 + "abc",
    "AQ." + "Fake-0123_456789" * 3,
    "sk-or-v1-" + "fa4e0123456789ab" * 4,
    "sk-" + "fa4e0123456789ab" * 2,
])
def test_key_shapes_of_each_provider(key: str) -> None:
    for text in (f"Bearer {key} end", f'{{"k":"{key}"}}', f"key={key}"):
        out = redact(text)
        assert key[8:] not in out and REDACTED in out


@pytest.mark.parametrize("text", ["xai-grok", "xai-grok-4-fast-reasoning-latest", "gsk_test", "AIza", "FAQ.how_do_I_run_this_program_twice", "AQ. Then", "from xai_sdk import x"])
def test_ordinary_text_is_no_key(text: str) -> None:
    assert redact(text) == text


def test_scrub_tree_text_only(tmp_path: Path) -> None:
    (tmp_path / "a.log").write_text(f"key={CANARY}")
    (tmp_path / "b.bin").write_bytes(b"\xff\xfe" + CANARY.encode())
    scrub_tree(tmp_path, [CANARY])
    assert CANARY not in (tmp_path / "a.log").read_text()
    assert (tmp_path / "b.bin").read_bytes().startswith(b"\xff\xfe")


def _echo_transport(mode: str):
    def transport(url, headers, body, timeout):
        assert CANARY not in url
        if mode == "error":
            return 401, f'{{"error":"bad key {CANARY}"}}'.encode()
        text = f"Here you go (key {CANARY}):\n```python\n# {CANARY}\ndef control(obs, t):\n    return [0.0]*2\n```"
        return 200, json.dumps({"content": [{"type": "text", "text": text}], "usage": {"input_tokens": 5, "output_tokens": 7}}).encode()
    return transport


@pytest.mark.parametrize("mode", ["ok", "error"])
def test_canary_absent_from_all_outputs(tmp_path: Path, mode: str) -> None:
    agent = HttpLlmAgent("anthropic", "claude-test", CANARY, transport=_echo_transport(mode))
    out, results = tmp_path / "runs", tmp_path / "results"
    results.mkdir()
    run = solve(get_task("cartpole_balance"), agent, 2, out, results, render=False, max_consecutive_agent_errors=2)
    files = [p for d in (out, results) for p in d.rglob("*") if p.is_file()]
    assert files
    for p in files:
        assert CANARY.encode() not in p.read_bytes(), p
    assert CANARY not in run.to_json()
    if mode == "ok":
        assert run.attempts[0].input_tokens == 5 and run.attempts[0].output_tokens == 7
    else:
        assert run.stopped_reason == "agent_error"


def test_loop_scrubs_leaky_agent_independently(tmp_path: Path) -> None:
    class Leaky:
        name, model = "leaky", "m"
        secrets = ("custom-key-ZZZ-12345",)

        def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
            (workdir / "controller.py").write_text("# custom-key-ZZZ-12345 sk-ant-api03-LEAKLEAKLEAK1234\ndef control(obs, t):\n    return [0.0]\n")
            log = workdir / "agent.log"
            log.write_text("custom-key-ZZZ-12345")
            return AgentCallResult(True, 0.0, log)

    out, results = tmp_path / "runs", tmp_path / "results"
    results.mkdir()
    run = solve(get_task("cartpole_balance"), Leaky(), 1, out, results, render=False)
    for p in [q for d in (out, results) for q in d.rglob("*") if q.is_file()]:
        b = p.read_bytes()
        assert b"custom-key-ZZZ-12345" not in b and b"LEAKLEAKLEAK1234" not in b, p
    assert "custom-key" not in run.attempts[0].controller_code
