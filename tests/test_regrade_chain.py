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


# --- a forger who recomputes the (public, unkeyed) seals must still be caught by the re-run -----------------------------
def _resealed(run, **changes):
    """Edit verdict fields and seal them as a perfectly formed regrade entry (no hash-layer problems)."""
    from robocoder import chain as C

    new = replace(run, **changes)
    if "score" in changes and new.attempts:
        new = replace(new, attempts=[*new.attempts[:-1], replace(new.attempts[-1], score=changes["score"])])
    entry = {"regraded_at": "2026-12-15T00:00:00+00:00", "git_commit": "x", "previous": C.regrade_state(run),
             "new": C.regrade_state(new), "failure_reasons": [], "message": "forged"}
    sealed, chain = C.rechain_regrade(run, new, {k: entry[k] for k in entry})
    sealed["previous"] = {k: v for k, v in sealed["previous"].items() if k != "attempt_score"}
    sealed["new"] = {k: v for k, v in sealed["new"].items() if k != "attempt_score"}
    sealed["entry_sha256"] = C.entry_seal(sealed)
    chain["regrade_head"] = sealed["entry_sha256"]
    return replace(new, chain=chain, regrades=[sealed])


def test_resealed_flip_to_solved_is_mismatch(solved, tmp_path):
    run, res = solved
    assert not run.solved
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    forged = _resealed(run, solved=True, score=1.0)
    from robocoder import chain as C

    assert C.verify_chain(forged, dst) == []  # the hash layer alone is fooled
    rep = verify_result(forged, dst)
    assert not rep.ok and any("regrade" in p for p in rep.problems), rep.problems


def test_resealed_inflated_score_is_mismatch(solved, tmp_path):
    run, res = solved
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    rep = verify_result(_resealed(run, score=0.99), dst)
    assert not rep.ok and any("score" in p for p in rep.problems), rep.problems


def test_resealed_edit_of_earlier_attempt_is_mismatch(solved, tmp_path):
    run, res = solved
    assert len(run.attempts) >= 2
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    from robocoder import chain as C

    edited = replace(run, attempts=[replace(run.attempts[0], passed=not run.attempts[0].passed), *run.attempts[1:]])
    edited = replace(edited, chain={**run.chain, "result_sha256": C.result_digest(edited)})  # forger re-seals the origin too
    forged = _resealed(edited)
    assert C.verify_chain(forged, dst) == []
    rep = verify_result(forged, dst)
    assert not rep.ok and any("attempt 1" in p for p in rep.problems), rep.problems


# --- a genuinely solved row -----------------------------------------------------------------------------------------
class _ReferenceAgent(ScriptedAgent):
    """Scripted (so provenance reads as harness-run) but writes the task's reference controller."""

    def write_controller(self, workdir, prompt):
        from robocoder.agents.scripted import AgentCallResult

        (workdir / "controller.py").write_text(get_task("cartpole_balance").reference_path.read_text())
        return AgentCallResult(True, 0.0, workdir / "controller.py")


@pytest.fixture(scope="module")
def solved_ref(tmp_path_factory):
    d = tmp_path_factory.mktemp("regrade_chain_ref")
    run = solve(get_task("cartpole_balance"), _ReferenceAgent(), 1, d / "runs", d / "results", render=False)
    assert run.solved
    return run, d / "results"


def test_solved_row_regrade_verified_and_forged_downgrade_caught(solved_ref, tmp_path, monkeypatch):
    run, res = solved_ref
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    real = taskversion.task_hash
    fake = lambda t: real(t) + "-v2"  # noqa: E731
    monkeypatch.setattr(R, "task_hash", fake)
    monkeypatch.setattr(taskversion, "task_hash", fake)
    R.regrade_results(dst, out=open("/dev/null", "w"))
    new = load(next(p for p in dst.glob("*.json") if p.name != "index.json"))
    assert new.solved and len(new.regrades) == 1
    rep = verify_result(new, dst)
    assert rep.ok, rep.problems
    assert "held-out re-run agrees" in " ".join(rep.notes)
    forged = _resealed(new, solved=False, score=0.2, heldout_passed=None, heldout_pass_rate=None)
    assert not verify_result(forged, dst).ok


def _rechain(run):
    from robocoder import chain as C

    return replace(run, chain={**run.chain, "result_sha256": C.result_digest(run)})


def test_regraded_row_score_must_equal_last_attempt_score(regraded):
    _, res, path = regraded
    new = load(path)
    # keep regrades/chain consistent by rechaining only the current digest is not enough for sealed entries, so the
    # sealed-entry check or the score check must reject it; either way it must not verify
    forged = _rechain(replace(new, score=0.4321))
    rep = verify_result(forged, res)
    assert not rep.ok and any("last attempt score" in p or "regrade" in p for p in rep.problems), rep.problems


def test_regraded_solved_row_must_score_one(regraded):
    _, res, path = regraded
    new = load(path)
    forged = _rechain(replace(new, solved=True, score=0.5, attempts=[*new.attempts[:-1], replace(new.attempts[-1], score=0.5)]))
    rep = verify_result(forged, res)
    assert not rep.ok and any("must score 1.0" in p or "regrade" in p for p in rep.problems), rep.problems


def test_score_consistency_check_catches_regraded_forgery_directly(regraded):
    """The sealed-entry checks also fire on these forgeries, so pin the new check itself on the regraded row."""
    from robocoder.verify import VerifyReport, _check_score_consistency

    new = load(regraded[2])
    for forged, text in ((replace(new, score=0.4321), "last attempt score"),
                         (replace(new, solved=True, score=0.5, attempts=[*new.attempts[:-1], replace(new.attempts[-1], score=0.5)]), "must score 1.0")):
        rep = VerifyReport(forged.run_id)
        _check_score_consistency(forged, rep)
        assert any(text in p for p in rep.problems), rep.problems


def test_regraded_row_without_salt_rejects_solved_mismatch_with_heldout(solved_ref, tmp_path):
    """When verifying a regraded salted row without the salt, solved=True with heldout_passed=False must fail."""
    run, res = solved_ref
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    salted = replace(run, heldout_mode="salted", heldout_round="r1", heldout_salt_fingerprint="0" * 16)
    salted = _rechain(salted)
    forged = _resealed(salted, solved=True, score=1.0, heldout_passed=False, heldout_pass_rate=0.0)
    rep = verify_result(forged, dst)
    assert not rep.ok and any("regrade" in p for p in rep.problems), rep.problems


def test_regraded_row_with_salt_rejects_forged_heldout_pass_rate(solved_ref, tmp_path):
    """When held-out seeds ARE re-run during regrade verify, a forged heldout_pass_rate must fail."""
    run, res = solved_ref
    dst = tmp_path / "results"
    shutil.copytree(res, dst)
    forged = _resealed(run, solved=True, score=1.0, heldout_passed=True, heldout_pass_rate=0.5)
    rep = verify_result(forged, dst)
    assert not rep.ok and any("heldout_pass_rate" in p for p in rep.problems), rep.problems


def test_salted_row_with_salt_rejects_forged_heldout_pass_rate(tmp_path, monkeypatch):
    """When the verifier has the salt for a non-regraded salted row, forged heldout_pass_rate/score must fail."""
    import gzip
    from robocoder import chain as C
    from robocoder import heldout as H

    monkeypatch.setenv(H.SALT_ENV_VAR, "test-salt-verify-bug10")
    monkeypatch.setenv(H.ROUND_ENV_VAR, "r10")

    class _WeakAgent(ScriptedAgent):
        def write_controller(self, workdir, prompt):
            from robocoder.agents.scripted import AgentCallResult
            # Solves nominal visible seeds but slightly weak on randomized held-out? Force partial failure via monkeypatch below.
            (workdir / "controller.py").write_text(get_task("cartpole_balance").reference_path.read_text())
            return AgentCallResult(True, 0.0, workdir / "controller.py")

    # Simulate a controller that fails 5/10 held-out seeds on the real re-run
    task = get_task("cartpole_balance")
    real_eval = H.evaluate_heldout_scored
    run = solve(task, _WeakAgent(), 1, tmp_path / "runs", tmp_path / "results", render=False)
    res = tmp_path / "results"
    # Forge row & bundle so it claims failed=1 (pass_rate=0.9, heldout_passed=False, score=0.95)
    e = run.chain["attempts"][0]
    bf = res / e["replay_file"]
    b = json.loads(gzip.decompress(bf.read_bytes()))
    b["heldout"]["failed"] = 1
    blob = C.encode_bundle(b)
    bf.write_bytes(blob)
    e2 = dict(e, replay_sha256=C.sha256_hex(blob))
    e2["hash"] = C.attempt_hash(e2["prev"], e2["attempt"], e2["controller_sha256"], e2["report_sha256"], e2["heldout_report_sha256"], e2["replay_sha256"])
    a2 = replace(run.attempts[0], passed=False, failure_reasons=["heldout_failed"], heldout_passed=False, heldout_pass_rate=0.9, score=0.95)
    forged = replace(run, solved=False, heldout_passed=False, heldout_pass_rate=0.9, score=0.95, attempts=[a2],
                     chain={**run.chain, "attempts": [e2], "head": e2["hash"]})
    forged = replace(forged, chain={**forged.chain, "result_sha256": C.result_digest(forged)})
    # Mock evaluate_heldout_scored during verify to return 5/10 failures (different from forged 1/10!)
    monkeypatch.setattr(H, "evaluate_heldout_scored", lambda *a, **k: H.HeldoutEval(failed=5, total=10, mean_score=0.5))
    rep = verify_result(forged, res)
    assert not rep.ok and any("heldout_pass_rate" in p or "pass_rate" in p for p in rep.problems), rep.problems
