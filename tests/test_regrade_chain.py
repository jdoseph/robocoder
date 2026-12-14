"""robocoder regrade keeps hash chains valid: it re-chains and records a regrade entry that verify understands."""
import json
import shutil
from dataclasses import replace

import pytest

from robocoder import regrade as R
from robocoder import taskversion
from robocoder.agents import ScriptedAgent
from robocoder.cli import main
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import RunResult
from robocoder.verify import verify_result


@pytest.fixture(scope="module")
def solved(tmp_path_factory):
    d = tmp_path_factory.mktemp("regrade_chain")
    run = solve(get_task("cartpole_balance"), ScriptedAgent(), 2, d / "runs", d / "results", render=False)
    return run, d / "results"


@pytest.fixture
def regraded(solved, tmp_path, monkeypatch):
    """A copy of the results dir in which the task rules 'changed' (new task_hash) and the row was regraded."""
    run, res = solved
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    real = taskversion.task_hash
    fake = lambda t: real(t) + "-v2"  # noqa: E731  simulated rule change, applied to regrade and verify alike
    monkeypatch.setattr(R, "task_hash", fake)
    monkeypatch.setattr(taskversion, "task_hash", fake)
    summary = R.regrade_results(dst, out=open("/dev/null", "w"))
    assert summary.regraded == 1
    path = next(p for p in dst.glob("*.json") if p.name != "index.json")
    return run, dst, path


def load(path):
    return RunResult.from_json(path.read_text())


def test_regrade_then_verify_is_verified(regraded):
    run, res, path = regraded
    new = load(path)
    assert new.task_hash != run.task_hash and len(new.regrades) == 1
    assert new.chain["result_sha256"] != run.chain["result_sha256"]
    rep = verify_result(new, res)
    assert rep.ok, rep.problems
    assert any("regrade" in n for n in rep.notes)


def test_cli_verify_after_regrade(regraded, capsys):
    _, res, path = regraded
    assert main(["verify", str(path), "--results-dir", str(res)]) == 0
    assert "VERIFIED" in capsys.readouterr().out


def test_regrade_twice_still_verified(regraded, monkeypatch):
    _, res, path = regraded
    real = taskversion.task_hash
    fake = lambda t: real(t).removesuffix("-v2") + "-v3"  # noqa: E731
    monkeypatch.setattr(R, "task_hash", fake)
    monkeypatch.setattr(taskversion, "task_hash", fake)
    R.regrade_results(res, out=open("/dev/null", "w"))
    new = load(path)
    assert len(new.regrades) == 2
    assert verify_result(new, res).ok


def test_hand_edited_score_without_regrade_entry_is_mismatch(solved, tmp_path):
    run, res = solved
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    assert not verify_result(replace(run, score=0.5), dst).ok
    assert not verify_result(replace(run, solved=not run.solved), dst).ok


def test_hand_edit_after_regrade_is_mismatch(regraded):
    _, res, path = regraded
    new = load(path)
    assert not verify_result(replace(new, score=0.01), res).ok
    assert not verify_result(replace(new, solved=not new.solved), res).ok


def test_forged_regrade_entry_is_mismatch(solved, tmp_path):
    """Edit a score and bolt on a plausible-looking regrade entry with no valid seal."""
    run, res = solved
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    entry = {"regraded_at": "2026-12-15T00:00:00+00:00", "git_commit": "abc",
             "previous": {"solved": run.solved, "score": run.score, "task_hash": run.task_hash},
             "new": {"solved": False, "score": 0.0, "task_hash": run.task_hash}, "failure_reasons": [], "message": "forged"}
    forged = replace(run, solved=False, score=0.0, regrades=[entry])
    assert not verify_result(forged, dst).ok


def test_forged_entry_with_copied_seal_fields_is_mismatch(regraded):
    _, res, path = regraded
    new = load(path)
    e = dict(new.regrades[0])
    e["new"] = {**e["new"], "score": 0.0}
    assert not verify_result(replace(new, regrades=[e]), res).ok
    e = dict(new.regrades[0], message="innocent")
    assert not verify_result(replace(new, regrades=[e]), res).ok


def test_dropping_regrade_history_is_mismatch(regraded):
    _, res, path = regraded
    assert not verify_result(replace(load(path), regrades=[]), res).ok


def test_swapping_in_old_verdict_in_entry_is_mismatch(regraded):
    _, res, path = regraded
    new = load(path)
    e = json.loads(json.dumps(new.regrades[0]))
    e["previous"]["score"] = 0.77
    assert not verify_result(replace(new, regrades=[e]), res).ok


def test_regrade_does_not_launder_a_broken_chain(solved, tmp_path, monkeypatch):
    """A row whose chain already fails (edited score) must stay MISMATCH after regrade, not get a fresh result_sha256."""
    run, res = solved
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    path = next(p for p in dst.glob("*.json") if p.name != "index.json")
    d = json.loads(path.read_text())
    d["score"] = 0.123
    path.write_text(json.dumps(d))
    real = taskversion.task_hash
    fake = lambda t: real(t) + "-v2"  # noqa: E731
    monkeypatch.setattr(R, "task_hash", fake)
    monkeypatch.setattr(taskversion, "task_hash", fake)
    R.regrade_results(dst, out=open("/dev/null", "w"))
    assert not verify_result(load(path), dst).ok


def test_legacy_regraded_row_without_seal_is_mismatch(solved, tmp_path):
    """Rows regraded by an older version (entry present, chain never updated) still read MISMATCH."""
    run, res = solved
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    legacy = replace(run, task_hash="other", regrades=[{"previous": {"task_hash": run.task_hash}, "new": {"task_hash": "other"}}])
    assert not verify_result(legacy, dst).ok
