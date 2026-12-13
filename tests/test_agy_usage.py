"""agy token usage: recorded from --output-format json; agy reports no dollar cost, so cost stays None."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from robocoder.agents import make_agent
from robocoder.agents.agy import parse_agy_result
from robocoder.leaderboard import tables
from robocoder.loop import solve
from robocoder.tasks import get_task

REAL = ('{"conversation_id":"c1","status":"SUCCESS","response":"done","duration_seconds":7.87,"num_turns":1,'
        '"usage":{"input_tokens":12329,"output_tokens":279,"thinking_tokens":213,"cache_read_tokens":7676,"total_tokens":12608}}')


def test_real_sample() -> None:
    assert parse_agy_result(REAL) == (12329, 279, None)


def test_stderr_suffixed_log() -> None:
    assert parse_agy_result(REAL + "\n--- stderr ---\nwarn: x") == (12329, 279, None)


def test_missing_usage() -> None:
    assert parse_agy_result('{"status":"SUCCESS","response":"x"}') == (None, None, None)


@pytest.mark.parametrize("text", ["", "not json", "[1, 2]", '"str"', '{"usage": 5}', '{"usage": {"input_tokens": "x"}}'])
def test_non_json_or_malformed(text: str) -> None:
    assert parse_agy_result(text) == (None, None, None)


def test_last_doc_with_usage_wins() -> None:
    other = '{"status":"SUCCESS","usage":{"input_tokens":1,"output_tokens":2}}'
    assert parse_agy_result(other + "\n" + REAL + '\n{"event":"end"}') == (12329, 279, None)


def test_e2e_attempt_record_and_leaderboard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = tmp_path / "bin"
    d.mkdir()
    cli = d / "agy"
    cli.write_text("#!/bin/bash\necho '" + REAL + "'\n")
    cli.chmod(cli.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    agent = make_agent("agy", "default", 20.0, jail="none")
    run = solve(get_task("arm_reach"), agent, max_attempts=1, out_dir=tmp_path / "runs",
                results_dir=tmp_path / "results", render=False)
    att = run.attempts[0]
    assert (att.input_tokens, att.output_tokens, att.cost_usd) == (12329, 279, None)
    assert json.loads(next((tmp_path / "results").glob("*.json")).read_text())
    overall, _ = tables([run])
    header, rows = overall
    row = next(r for r in rows if r[0].startswith("agy"))
    assert row[header.index("tokens")] == "12,608" or row[header.index("tokens")] == "12608"
    assert row[header.index("cost / solve")] == "unknown"
