"""Bug 4: every new result records model, CLI, budget and harness build in `provenance`."""

import json
import re
import shutil
from pathlib import Path

import pytest

from robocoder import provenance as prov
from robocoder.agents import ScriptedAgent
from robocoder.agents.base import AgentCallResult, model_from_output
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import Provenance, RunResult


class CliAgent:
    """Fake CLI agent that reports the model it ran."""
    name = "claude"
    model = "default"

    def __init__(self, reported=None):
        self.reported = reported

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        log = workdir / "agent.log"
        log.write_text("x")
        return AgentCallResult(True, 0.1, log, reported_model=self.reported)


def test_model_from_claude_json_output():
    out = json.dumps({"type": "result", "modelUsage": {"claude-sonnet-5-5": {"outputTokens": 90}, "claude-haiku-5-5": {"outputTokens": 5}}})
    assert model_from_output(out) == "claude-sonnet-5-5"
    assert model_from_output(json.dumps({"model": "gemini-x"})) == "gemini-x"
    assert model_from_output("not json") is None
    assert model_from_output(json.dumps({"usage": {}})) is None


def test_cli_version_is_cached_and_bounded(monkeypatch):
    prov.cli_version.cache_clear()
    calls = []

    class P:
        returncode = 0
        stdout = "2.1.4 (Claude Code)\nsecond line\n"
        stderr = ""

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return P()

    monkeypatch.setattr(prov.subprocess, "run", fake_run)
    assert prov.cli_version("claude") == "2.1.4 (Claude Code)"
    assert prov.cli_version("claude") == "2.1.4 (Claude Code)"
    assert len(calls) == 1 and calls[0][0] == ["claude", "--version"] and calls[0][1]["timeout"] > 0
    prov.cli_version.cache_clear()


def test_cli_version_missing_or_hanging_is_none(monkeypatch):
    prov.cli_version.cache_clear()
    assert prov.cli_version("definitely-not-a-binary-xyz") is None
    import subprocess

    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(prov.subprocess, "run", boom)
    prov.cli_version.cache_clear()
    assert prov.cli_version("claude") is None
    prov.cli_version.cache_clear()


def test_harness_git_info_full_sha_and_dirty_flag():
    sha, dirty = prov.harness_git_info()
    assert re.fullmatch(r"[0-9a-f]{40}", sha)
    assert isinstance(dirty, bool)


def test_resolution_prefers_reported_then_configured(monkeypatch):
    monkeypatch.setattr(prov, "cli_version", lambda b: "9.9")
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    a = CliAgent()
    p = prov.collect_provenance(a, max_attempts=3, reported_model="claude-sonnet-5-5")
    assert (p.model, p.model_source, p.model_configured) == ("claude-sonnet-5-5", "reported", "default")
    a.model = "opus"
    p = prov.collect_provenance(a, max_attempts=3)
    assert (p.model, p.model_source) == ("opus", "configured")
    a.model = "default"
    p = prov.collect_provenance(a, max_attempts=3)
    assert (p.model, p.model_source) == ("default", "unresolved")  # honest, and flagged as such
    monkeypatch.setenv("ANTHROPIC_MODEL", "from-env")
    p = prov.collect_provenance(a, max_attempts=3)
    assert (p.model, p.model_source) == ("from-env", "env")
    assert p.cli_name == "claude" and p.cli_version == "9.9" and p.max_attempts == 3
    assert p.token_budget is None and p.cost_budget_usd is None


def test_scripted_provenance_names_the_harness():
    p = prov.collect_provenance(ScriptedAgent(), max_attempts=2)
    from robocoder import __version__
    assert p.cli_name == "robocoder-scripted" and p.cli_version == __version__ and p.model_source == "harness"
    assert p.model == "scripted"


def test_solve_records_provenance_and_max_attempts(tmp_path: Path):
    res = tmp_path / "results"
    run = solve(get_task("cartpole_balance"), CliAgent("claude-sonnet-5-5"), 2, tmp_path / "runs", res, render=False)
    pv = run.provenance
    assert isinstance(pv, Provenance) and pv.max_attempts == 2 == run.max_attempts
    assert pv.model == "claude-sonnet-5-5" and run.reported_model == "claude-sonnet-5-5"
    assert re.fullmatch(r"[0-9a-f]{40}", pv.harness_git_sha) and pv.python_version.count(".") >= 1
    [saved] = res.glob("*.json")
    raw = json.loads(saved.read_text())
    assert raw["provenance"]["model"] == "claude-sonnet-5-5" and raw["provenance"]["max_attempts"] == 2
    assert RunResult.from_json(saved.read_text()) == run


def test_provenance_roundtrip_and_old_results_load_none():
    repo = Path(__file__).resolve().parent.parent
    old = next(p for p in (repo / "results").glob("*.json") if p.name != "index.json")
    r = RunResult.from_json(old.read_text())
    assert r.provenance is None
    assert "provenance" not in json.loads(r.to_json())  # old results re-serialise byte-compatibly
    with pytest.raises(ValueError):
        RunResult.from_json(json.dumps({**json.loads(old.read_text()), "provenance": "x"}))


def test_generic_agent_resolves_default_model_from_config(monkeypatch):
    monkeypatch.setattr(prov, "cli_version", lambda b: "1.0")

    class G:
        name = "mycli"
        model = "default"
        command_model = "cfg-model-1"
        class config:
            binary = "mycli"

    p = prov.collect_provenance(G(), max_attempts=1)
    assert (p.model, p.model_source, p.cli_name) == ("cfg-model-1", "configured", "mycli")
