"""Regressions found by the agy review of the integrity slice (each reproduced before the fix)."""
import gzip
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from robocoder import chain as C
from robocoder import integrity as I
from robocoder.agents import ScriptedAgent
from robocoder.agents.base import AgentCallResult
from robocoder.leaderboard import generate, render_html
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import RunResult


@pytest.fixture(scope="module")
def solved(tmp_path_factory):
    d = tmp_path_factory.mktemp("rev")
    mp = pytest.MonkeyPatch()
    mp.setenv("ROBOCODER_HELDOUT_SALT", "review-test-salt")
    mp.setenv("ROBOCODER_HELDOUT_REPORTS_DIR", str(d / "private"))
    try:
        run = solve(get_task("cartpole_balance"), ScriptedAgent(), 2, d / "runs", d / "results", render=False)
    finally:
        mp.undo()
    assert run.heldout_mode == "salted"
    return run, d / "results"


def clone(solved, tmp_path):
    run, res = solved
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    return run, dst


def test_chain_binds_verdict_fields(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    assert C.verify_chain(run, res) == [] and I.is_publishable(run, res)
    for forged in (replace(run, solved=True), replace(run, score=1.0), replace(run, heldout_mode="public-dev"),
                   replace(run, agent="someone-else"), replace(run, attempts=[replace(run.attempts[0], passed=True), *run.attempts[1:]])):
        assert any("result fields" in p for p in C.verify_chain(forged, res)), forged.agent


def test_empty_chain_is_not_publishable(solved):
    run, res = solved
    g = C.genesis(run.run_id, run.task_hash)
    empty = replace(run, attempts=[], chain={"version": 1, "algorithm": "sha256", "genesis": g, "attempts": [], "head": g})
    assert C.verify_chain(empty, res)  # a chain over zero attempts proves nothing


def test_verify_never_raises_on_malformed_chain(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    for mutate in (lambda c: c.update(attempts=[1]), lambda c: c["attempts"][0].update(attempt="x"), lambda c: c.update(attempts="no")):
        ch = json.loads(json.dumps(run.chain))
        mutate(ch)
        assert C.verify_chain(replace(run, chain=ch), res)
    # malformed bundle internals: recompute the replay hash so only the internal check can catch it
    f = res / run.chain["attempts"][0]["replay_file"]
    b = json.loads(gzip.decompress(f.read_bytes()))
    b["heldout"] = {"total": 1}
    b["controller"] = None
    f.write_bytes(C.encode_bundle(b))
    assert C.verify_chain(run, res)


def test_leaderboard_drops_rows_whose_chain_fails(solved, tmp_path):
    run, res = clone(solved, tmp_path)
    (res / run.chain["attempts"][0]["replay_file"]).write_bytes(b"tampered")
    md = tmp_path / "L.md"
    generate(res, md, tmp_path / "L.html", audit_ok=True)
    text = md.read_text()
    assert "failed chain verification" in text
    ranking = text.split("## Ranking")[1].split("##")[0] if "## Ranking" in text else ""
    assert "scripted" not in ranking


def test_publishable_needs_complete_provenance(solved):
    run, _ = solved
    p = replace(run.provenance, cli_version=None)
    assert not I.is_publishable(replace(run, provenance=p))
    assert not I.is_publishable(replace(run, provenance=replace(run.provenance, model_source="unresolved")))


def test_incomplete_provenance_dict_is_value_error(solved):
    run, _ = solved
    d = json.loads(run.to_json())
    d["provenance"] = {"model": "foo"}
    with pytest.raises(ValueError):
        RunResult.from_json(json.dumps(d))


class FailThenOk:
    name, model = "fake", "default"
    calls = 0

    def write_controller(self, workdir, prompt):
        self.calls += 1
        if self.calls == 1:
            return AgentCallResult(False, 0.1, workdir / "agent.log")
        shutil.copy(get_task("cartpole_balance").reference_path, workdir / "controller.py")
        (workdir / "agent.log").write_text("ok")
        return AgentCallResult(True, 0.1, workdir / "agent.log")


def test_chain_verifies_when_an_agent_error_skips_attempt_number(tmp_path):
    run = solve(get_task("cartpole_balance"), FailThenOk(), 2, tmp_path / "runs", tmp_path / "results", render=False)
    assert run.chain and [a.attempt for a in run.attempts] == [run.chain["attempts"][0]["attempt"]]
    assert C.verify_chain(run, tmp_path / "results") == []


def test_model_env_lookup_uses_binary_basename(monkeypatch):
    from robocoder.provenance import _resolve_model

    class A:
        model = "default"

    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-x")
    assert _resolve_model(A(), None, "/usr/local/bin/claude") == ("claude-x", "env")


def test_render_html_keeps_old_signature():
    assert "<html" in render_html((["a"], [["1"]]), (["a"], [["1"]]))


def test_init_salt_custom_path_does_not_claim_default(tmp_path, capsys):
    from robocoder import cli

    rc = cli.main(["heldout", "init-salt", "--path", str(tmp_path / "s")])
    out = capsys.readouterr().out
    assert rc == 0 and "salted by default" not in out and "ROBOCODER_HELDOUT_SALT" in out


@pytest.mark.parametrize("sha, dirty", [("a" * 40, True), ("a" * 40, None), (None, False), ("abc123", False)])
def test_dirty_or_gitless_harness_is_not_publishable(solved, sha, dirty):
    """#98: harness_dirty must be False and harness_git_sha a full 40-hex commit."""
    run, _ = solved
    assert I.is_publishable(replace(run, provenance=replace(run.provenance, harness_git_sha="a" * 40, harness_dirty=False)))
    bad = replace(run.provenance, harness_git_sha=sha, harness_dirty=dirty)
    assert not I.is_publishable(replace(run, provenance=bad))
