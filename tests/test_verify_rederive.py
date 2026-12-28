"""#101/#105: a forger can recompute the unkeyed ``result_sha256``, so verify also re-derives what it can from the attempt
records and the hash-chained bundles. Runs on real rows of the graded round r20261228 (harness bf34d87), which must stay
VERIFIED. The fixtures are copies with ``heldout_randomization`` (private, not in the digest) set to null."""
import gzip
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from robocoder import chain as C
from robocoder.tasks import get_task
from robocoder.taskversion import task_hash
from robocoder.types import AgentErrorRecord, RunResult
from robocoder.verify import verify_result

ROWS = Path(__file__).parent / "fixtures" / "round_r20261228_bf34d87"
HELDOUT_FAIL, VISIBLE_FAIL = "7a4d2c29ed604e3b", "7bd9bfa75924416e"  # attempt 1 failed that way, attempt 2 solved


def load(run_id):
    return RunResult.from_json(next(ROWS.glob(f"*_{run_id}.json")).read_text())


def seal(run):
    return replace(run, chain={**run.chain, "result_sha256": C.result_digest(run)})


def first(run, **changes):
    return replace(run, attempts=[replace(run.attempts[0], **changes), *run.attempts[1:]])


def last(run, **changes):
    return replace(run, attempts=[*run.attempts[:-1], replace(run.attempts[-1], **changes)])


def rebundle(run, res, edit):
    """Edit every bundle and recompute every hash, as a forger would."""
    entries = []
    for e in run.chain["attempts"]:
        f = res / e["replay_file"]
        b = json.loads(gzip.decompress(f.read_bytes()))
        edit(b)
        b["report_sha256"] = C.sha256_hex(C.canonical(b["report"]))
        blob = C.encode_bundle(b)
        f.write_bytes(blob)
        entries.append({**e, "report_sha256": b["report_sha256"], "replay_sha256": C.sha256_hex(blob)})
    out = replace(run, chain=C.build_chain(run.run_id, run.task_hash, entries, run.chain["result_sha256"]))
    assert C.verify_chain(out, res) == []
    return out


@pytest.mark.parametrize("run_id", [HELDOUT_FAIL, VISIBLE_FAIL])
def test_real_bf34d87_row_still_verifies(run_id):
    run = load(run_id)
    assert run.git_commit == "bf34d87" and run.chain["digest_version"] == 2
    rep = verify_result(run, ROWS, replay=False)
    assert rep.status == "VERIFIED", rep.problems
    if task_hash(get_task(run.task)) != run.task_hash:
        pytest.skip("arm_reach changed since the round: only the checks without a re-run apply")
    rep = verify_result(run, ROWS)
    assert rep.status == "VERIFIED", rep.problems
    assert rep.seeds_replayed == 6


FORGED = {
    "attempts_used": lambda r: replace(r, attempts_used=1),
    "total_wall_seconds": lambda r: replace(r, total_wall_seconds=0.001),
    "total_wall_seconds-null": lambda r: replace(r, total_wall_seconds=None),
    "leak_audit": lambda r: replace(r, leak_audit={**r.leak_audit, "findings": 3}),
    "leak_audit-null": lambda r: replace(r, leak_audit=None),
    "stopped_reason-unknown": lambda r: replace(r, stopped_reason="forged"),
    "stopped_reason-on-a-solved-row": lambda r: replace(r, stopped_reason="cancelled"),
    "max_attempts": lambda r: replace(r, max_attempts=2),
    "harness_version": lambda r: replace(r, harness_version="9.9"),
    "solved": lambda r: replace(r, solved=False),
    "heldout_passed": lambda r: replace(r, heldout_passed=None),
    "heldout_pass_rate": lambda r: replace(r, heldout_pass_rate=0.5),
    "attempt-failure_reasons": lambda r: first(r, failure_reasons=["timeout"]),
    "attempt-heldout_passed": lambda r: last(r, heldout_passed=None),
    "attempt-heldout_pass_rate": lambda r: last(r, heldout_pass_rate=0.9),
    "attempt-heldout_total": lambda r: last(r, heldout_total=3),
}


@pytest.mark.parametrize("name", FORGED)
def test_resealed_forgery_is_mismatch(name):
    run = seal(FORGED[name](load(VISIBLE_FAIL)))
    assert C.verify_chain(run, ROWS) == []  # the unkeyed digest alone is fooled
    assert verify_result(run, ROWS, replay=False).status == "MISMATCH"


@pytest.mark.parametrize("field,value", [("cost_usd", 0.0001), ("input_tokens", 1), ("output_tokens", 1), ("leak_audit", None)])
def test_hand_edited_attempt_field_of_a_real_row_is_mismatch(field, value):
    assert verify_result(first(load(VISIBLE_FAIL), **{field: value}), ROWS, replay=False).status == "MISMATCH"


@pytest.mark.parametrize("field,value", [("jail", "none"), ("isolation", "none"), ("total_wall_seconds", 0.001), ("attempts_used", 1),
                                         ("leak_audit", None), ("stopped_reason", "cancelled")])
def test_hand_edited_row_field_of_a_real_row_is_mismatch(field, value):
    assert verify_result(replace(load(VISIBLE_FAIL), **{field: value}), ROWS, replay=False).status == "MISMATCH"


def test_resealed_score_of_an_attempt_that_failed_visible_seeds_is_mismatch():
    assert verify_result(seal(first(load(VISIBLE_FAIL), score=0.9)), ROWS, replay=False).status == "MISMATCH"


def test_erased_leak_finding_is_mismatch():
    """The roll-up is checked against the attempts: clearing only the row's summary (what the leaderboard reads) is caught."""
    run = load(VISIBLE_FAIL)
    leak = {"status": "flagged", "findings": [{"category": "reference"}], "scanned": {}}
    honest = seal(replace(first(run, leak_audit=leak), leak_audit={
        "status": "flagged", "flagged_attempts": [1], "categories": ["reference"], "findings": 1}))
    assert verify_result(honest, ROWS, replay=False).status == "VERIFIED"
    assert verify_result(seal(replace(honest, leak_audit=run.leak_audit)), ROWS, replay=False).status == "MISMATCH"


def _unsolved(tmp_path, **changes):
    """The real row cut back to its failed first attempt."""
    run = load(VISIBLE_FAIL)
    a = run.attempts[0]
    cut = replace(run, attempts=[a], attempts_used=1, solved=False, score=a.score, heldout_passed=None, heldout_pass_rate=None,
                  chain=C.build_chain(run.run_id, run.task_hash, run.chain["attempts"][:1]))
    return seal(replace(cut, **changes))


LIMIT = AgentErrorRecord(attempt=2, reason="agent_limit", message="usage limit", agent_seconds=1.0)
FAILED = AgentErrorRecord(attempt=2, reason="agent_failed", message="agent call failed", agent_seconds=1.0)


@pytest.mark.parametrize("stopped,errors,ok", [
    ("cancelled", [], True), ("agent_limit", [LIMIT], True), ("agent_error", [FAILED], True),
    (None, [], False),  # an incomplete run must not pass as a complete one
    ("agent_limit", [], False), ("agent_error", [], False), ("agent_error", [LIMIT], False), ("agent_limit", [FAILED], False),
])
def test_stopped_reason_must_fit_the_record(tmp_path, stopped, errors, ok):
    rep = verify_result(_unsolved(tmp_path, stopped_reason=stopped, agent_errors=errors), ROWS, replay=False)
    assert rep.ok is ok, rep.problems


def test_rechained_seed_subset_is_mismatch(tmp_path):
    shutil.copytree(ROWS, tmp_path / "r")

    def drop(b):
        b["seeds"] = {"0": b["seeds"]["0"]}
        b["report"]["seeds"] = [s for s in b["report"]["seeds"] if s["seed"] == 0]

    run = rebundle(load(HELDOUT_FAIL), tmp_path / "r", drop)
    for replay in (True, False):
        rep = verify_result(run, tmp_path / "r", replay=replay)
        assert rep.status == "MISMATCH" and any("official seeds" in p for p in rep.problems)


def test_rechained_heldout_subset_is_mismatch(tmp_path):
    shutil.copytree(ROWS, tmp_path / "r")

    def drop(b):
        if b["heldout"]:
            b["heldout"].update(total=3, failed=0, outcome_sha256=b["heldout"]["outcome_sha256"][:3])

    run = rebundle(load(VISIBLE_FAIL), tmp_path / "r", drop)
    run = seal(last(run, heldout_total=3))
    rep = verify_result(run, tmp_path / "r", replay=False)
    assert rep.status == "MISMATCH" and any("held-out seeds" in p for p in rep.problems)


def test_regraded_row_with_a_heldout_failure_still_verifies(tmp_path, monkeypatch):
    """The first attempt passed the visible seeds and failed held-out ones; its bundle report alone looks like a pass."""
    from robocoder import taskversion

    run = load(HELDOUT_FAIL)
    if task_hash(get_task(run.task)) != run.task_hash:
        pytest.skip("arm_reach changed since the round")
    real = taskversion.task_hash
    monkeypatch.setattr(taskversion, "task_hash", lambda t: real(t) + "-v2")  # simulated rule change
    new = replace(run, task_hash=run.task_hash + "-v2")
    entry = {"previous": {k: getattr(run, k) for k in C.REGRADE_FIELDS}, "new": {k: getattr(new, k) for k in C.REGRADE_FIELDS}}
    sealed, chain = C.rechain_regrade(run, new, entry)
    rep = verify_result(replace(new, chain=chain, regrades=[sealed]), ROWS)
    assert rep.status == "VERIFIED", rep.problems


@pytest.mark.parametrize("score", [0.1, 1.0, None])
def test_resealed_score_of_an_attempt_that_failed_heldout_seeds_is_mismatch(score):
    """The held-out part of this score is private, but 3 passed visible seeds of 13 bound it to [3/13, 0.99]."""
    rep = verify_result(seal(first(load(HELDOUT_FAIL), score=score)), ROWS, replay=False)
    assert rep.status == "MISMATCH" and any("score" in p for p in rep.problems)


def test_note_says_a_heldout_verdict_is_not_proven_without_the_salt(monkeypatch):
    from robocoder import heldout

    monkeypatch.setattr(heldout, "resolve_heldout_config", lambda **kw: heldout.HeldoutConfig("public-dev", None, None, "none"))
    run = load(VISIBLE_FAIL)
    if task_hash(get_task(run.task)) != run.task_hash:
        pytest.skip("arm_reach changed since the round")
    assert any("not proven" in n for n in verify_result(run, ROWS).notes)
