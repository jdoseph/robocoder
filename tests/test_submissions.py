"""Tests for outside submissions validator (robocoder/submissions.py), CLI integration, and CI workflow."""

from __future__ import annotations

import gzip
import json
import os
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from robocoder import chain as C
from robocoder import provenance as P
from robocoder.agents import ScriptedAgent
from robocoder.cli import main
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import RunResult

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def valid_run(tmp_path_factory):
    """Run a real small solve() with clean mocked git provenance so the fixture works in dirty worktrees too."""
    d = tmp_path_factory.mktemp("submissions_base")
    orig_git_info = P.harness_git_info
    P.harness_git_info = lambda: ("a" * 40, False)
    try:
        run = solve(get_task("cartpole_balance"), ScriptedAgent(), 1, d / "runs", d / "results", render=False)
    finally:
        P.harness_git_info = orig_git_info
    res_dir = d / "results"
    res_json = next(p for p in res_dir.glob("*.json") if p.name != "index.json")
    return run, res_dir, res_json


def make_bundle(valid_run, tmp_path: Path, name: str = "demo_sub", run_override: RunResult | None = None) -> Path:
    """Create a submissions/<name>/ directory containing result.json and replays/."""
    run, res_dir, res_json = valid_run
    sub_dir = tmp_path / "submissions" / name
    sub_dir.mkdir(parents=True, exist_ok=True)
    if (res_dir / "replays").is_dir():
        shutil.copytree(res_dir / "replays", sub_dir / "replays")
    if run_override is not None:
        (sub_dir / "result.json").write_text(run_override.to_json(), encoding="utf-8")
    else:
        shutil.copy2(res_json, sub_dir / "result.json")
    return sub_dir


def rechain_run(run: RunResult) -> RunResult:
    """Recompute chain.result_sha256 for a modified RunResult (simulating a forger who re-seals the unkeyed digest)."""
    assert run.chain is not None
    return replace(run, chain={**run.chain, "result_sha256": C.result_digest(run)})


def test_valid_submission_verifies_and_writes_verdict_json(valid_run, tmp_path):
    from robocoder.submissions import STATUS_VERIFIED, SubmissionVerdict, can_rank, is_verified_submission, validate_submission

    sub_dir = make_bundle(valid_run, tmp_path, "alice-cartpole")
    out_path = tmp_path / "verdicts" / "alice-cartpole.json"

    verdict = validate_submission(sub_dir, verdict_out=out_path)

    assert verdict.status == STATUS_VERIFIED, verdict.reasons
    assert verdict.reasons == []
    assert verdict.submission == "alice-cartpole"
    assert verdict.run_id == valid_run[0].run_id
    assert verdict.task == "cartpole_balance"
    assert verdict.task_version == get_task("cartpole_balance").version
    assert verdict.seeds_replayed >= 3
    assert is_verified_submission(verdict)
    # public-dev runs verify on visible seeds, but are not ranking-eligible until salted
    assert verdict.heldout_mode == "public-dev"
    assert verdict.ranking_eligible is False
    assert can_rank(verdict) is False
    assert any("public-dev" in n or "salted" in n for n in verdict.notes)

    assert out_path.is_file()
    loaded = SubmissionVerdict.from_json(out_path.read_text(encoding="utf-8"))
    assert loaded.status == STATUS_VERIFIED
    assert loaded.reasons == []
    assert loaded.submission == "alice-cartpole"
    assert loaded.run_id == valid_run[0].run_id


def test_salted_submission_without_local_salt_is_not_ranking_eligible(valid_run, tmp_path):
    """Self-claiming heldout_mode='salted' without a matching verifier salt must NOT yield ranking_eligible=True."""
    from robocoder.submissions import STATUS_VERIFIED, can_rank, validate_submission

    run, _, _ = valid_run
    salted = rechain_run(replace(run, heldout_mode="salted", heldout_round="r1", heldout_salt_fingerprint="01234567"))
    sub_dir = make_bundle(valid_run, tmp_path, "salted-unverified", run_override=salted)

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_VERIFIED, verdict.reasons
    assert verdict.heldout_mode == "salted"
    assert verdict.heldout_verified is False
    assert verdict.ranking_eligible is False
    assert can_rank(verdict) is False


def test_salted_submission_with_matching_salt_is_ranking_eligible(tmp_path, monkeypatch):
    """When the verifier holds the matching held-out salt and re-runs held-out seeds, ranking_eligible becomes True."""
    from robocoder.submissions import STATUS_VERIFIED, can_rank, validate_submission

    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "test-secret-salt-for-submissions-unit-test")
    monkeypatch.setenv("ROBOCODER_HELDOUT_ROUND", "round-sub-1")
    orig_git_info = P.harness_git_info
    P.harness_git_info = lambda: ("b" * 40, False)
    try:
        run = solve(get_task("cartpole_balance"), ScriptedAgent(), 1, tmp_path / "runs", tmp_path / "results", render=False)
    finally:
        P.harness_git_info = orig_git_info
    res_dir = tmp_path / "results"
    res_json = next(p for p in res_dir.glob("*.json") if p.name != "index.json")
    sub_dir = tmp_path / "submissions" / "salted-verified"
    sub_dir.mkdir(parents=True)
    shutil.copy2(res_json, sub_dir / "result.json")
    shutil.copytree(res_dir / "replays", sub_dir / "replays")

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_VERIFIED, verdict.reasons
    assert verdict.heldout_mode == "salted"
    assert verdict.heldout_verified is True
    assert verdict.ranking_eligible is True
    assert can_rank(verdict) is True


def test_only_verified_submissions_may_ever_be_ranked(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, RejectionReason, SubmissionVerdict, can_rank, is_verified_submission

    bogus = SubmissionVerdict(
        submission="bad",
        status=STATUS_REJECTED,
        reasons=[RejectionReason("leak_flag", "flagged")],
        ranking_eligible=True,  # even if someone constructs a bad object directly, can_rank must refuse
    )
    assert not is_verified_submission(bogus)
    assert not can_rank(bogus)


def test_missing_directory_rejected(tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    verdict = validate_submission(tmp_path / "submissions" / "does_not_exist")
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "missing_files" for r in verdict.reasons)
    assert verdict.ranking_eligible is False


def test_missing_result_json_rejected(tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    sub_dir = tmp_path / "submissions" / "empty_sub"
    sub_dir.mkdir(parents=True)
    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "missing_files" and "result.json" in r.message for r in verdict.reasons)


def test_missing_replay_file_rejected(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    sub_dir = make_bundle(valid_run, tmp_path, "no_replays")
    shutil.rmtree(sub_dir / "replays")
    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "missing_files" and "replay" in r.message.lower() for r in verdict.reasons)


def test_symlink_in_submission_rejected(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    sub_dir = make_bundle(valid_run, tmp_path, "symlink_sub")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    os.symlink(outside, sub_dir / "evil_link")
    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "missing_files" and "symlink" in r.message.lower() for r in verdict.reasons)


def test_replay_path_traversal_rejected(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    assert run.chain is not None
    bad_attempts = [{**run.chain["attempts"][0], "replay_file": "../outside.json.gz"}]
    bad_run = replace(run, chain={**run.chain, "attempts": bad_attempts})
    sub_dir = make_bundle(valid_run, tmp_path, "traversal_sub", run_override=bad_run)
    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "missing_files" and "escape" in r.message.lower() for r in verdict.reasons)


@pytest.mark.parametrize("bad_name", [".hidden", "has space", "bad!name"])
def test_invalid_submission_name_rejected(valid_run, tmp_path, bad_name):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    sub_dir = make_bundle(valid_run, tmp_path, bad_name)
    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "invalid_submission_name" for r in verdict.reasons)


def test_malformed_result_json_rejected(tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    sub_dir = tmp_path / "submissions" / "broken_json"
    sub_dir.mkdir(parents=True)
    (sub_dir / "result.json").write_text("{not valid json", encoding="utf-8")
    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "invalid_result" for r in verdict.reasons)


def test_bad_hash_chain_result_edit_rejected(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    sub_dir = make_bundle(valid_run, tmp_path, "edited_score")
    p = sub_dir / "result.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    d["score"] = 0.999
    p.write_text(json.dumps(d), encoding="utf-8")

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "bad_hash_chain" for r in verdict.reasons)


def test_bad_hash_chain_tampered_replay_rejected(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    sub_dir = make_bundle(valid_run, tmp_path, "tampered_replay")
    replay_path = sub_dir / run.chain["attempts"][0]["replay_file"]
    replay_path.write_bytes(gzip.compress(b"{}"))

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "bad_hash_chain" for r in verdict.reasons)


def test_missing_chain_rejected(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    sub_dir = make_bundle(valid_run, tmp_path, "no_chain", run_override=replace(run, chain=None))

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "bad_hash_chain" for r in verdict.reasons)


def test_replay_mismatch_rechained_forged_report_rejected(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    sub_dir = make_bundle(valid_run, tmp_path, "forged_replay")
    ents = []
    for e in run.chain["attempts"]:
        f = sub_dir / e["replay_file"]
        b = json.loads(gzip.decompress(f.read_bytes()))
        b["report"]["seeds"][0]["passed"] = not b["report"]["seeds"][0]["passed"]
        b["report_sha256"] = C.sha256_hex(C.canonical(b["report"]))
        blob = C.encode_bundle(b)
        f.write_bytes(blob)
        ents.append({
            **{k: e[k] for k in ("attempt", "controller_sha256", "heldout_report_sha256", "replay_file", "truncation", "bytes")},
            "report_sha256": b["report_sha256"],
            "replay_sha256": C.sha256_hex(blob),
        })
    forged = replace(run, chain=C.build_chain(run.run_id, run.task_hash, ents, run.chain["result_sha256"]))
    (sub_dir / "result.json").write_text(forged.to_json(), encoding="utf-8")

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "replay_mismatch" for r in verdict.reasons)


def test_leak_flag_run_level_rejected(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    flagged_audit = {
        "status": "flagged",
        "flagged_attempts": [1],
        "categories": ["reference_controller"],
        "findings": 1,
    }
    flagged_run = rechain_run(replace(run, leak_audit=flagged_audit))
    sub_dir = make_bundle(valid_run, tmp_path, "leaked_run", run_override=flagged_run)

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "leak_flag" and "reference_controller" in r.message for r in verdict.reasons)
    assert verdict.ranking_eligible is False


def test_leak_flag_attempt_level_hidden_under_clean_summary_rejected(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    bad_attempt = replace(run.attempts[0], leak_audit={"status": "flagged", "findings": [{"category": "salt_file"}], "scanned": {}})
    forged = rechain_run(replace(run, attempts=[bad_attempt, *run.attempts[1:]]))
    sub_dir = make_bundle(valid_run, tmp_path, "leaked_attempt", run_override=forged)

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "leak_flag" for r in verdict.reasons)


def test_missing_leak_audit_rejected(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    stripped = rechain_run(replace(run, leak_audit=None))
    sub_dir = make_bundle(valid_run, tmp_path, "no_leak_audit", run_override=stripped)

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "leak_flag" for r in verdict.reasons)


@pytest.mark.parametrize("bad_task", ["nonexistent_task", "custom_0123456789ab"])
def test_unknown_task_rejected(valid_run, tmp_path, bad_task):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    unknown = rechain_run(replace(run, task=bad_task))
    sub_dir = make_bundle(valid_run, tmp_path, f"unknown_{bad_task}", run_override=unknown)

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "unknown_task" and bad_task in r.message for r in verdict.reasons)


def test_wrong_task_version_rejected(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    stale = rechain_run(replace(run, task_version=999))
    sub_dir = make_bundle(valid_run, tmp_path, "stale_version", run_override=stale)

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "task_version_mismatch" and "999" in r.message for r in verdict.reasons)


def test_wrong_task_hash_rejected(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    bad_hash = "0" * 64
    stale = replace(run, task_hash=bad_hash)
    sub_dir = make_bundle(valid_run, tmp_path, "stale_hash", run_override=stale)

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "task_version_mismatch" and "hash" in r.message.lower() for r in verdict.reasons)


def test_dirty_harness_provenance_rejected(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    dirty = rechain_run(replace(run, provenance=replace(run.provenance, harness_dirty=True)))
    sub_dir = make_bundle(valid_run, tmp_path, "dirty_harness", run_override=dirty)

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "incomplete_provenance" and "dirty" in r.message.lower() for r in verdict.reasons)


def test_precommitted_fake_verdict_json_is_ignored(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    sub_dir = make_bundle(valid_run, tmp_path, "fake_verdict", run_override=replace(run, chain=None))
    (sub_dir / "verdict.json").write_text(json.dumps({"status": "VERIFIED", "reasons": []}), encoding="utf-8")

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "bad_hash_chain" for r in verdict.reasons)


def test_cli_verify_submission_verified_and_rejected(valid_run, tmp_path, capsys):
    sub_dir = make_bundle(valid_run, tmp_path, "cli-ok")
    out_ok = tmp_path / "out_ok.json"
    rc = main(["verify", "--submission", str(sub_dir), "--verdict-out", str(out_ok)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "VERIFIED" in out
    data = json.loads(out_ok.read_text(encoding="utf-8"))
    assert data["status"] == "VERIFIED"
    assert data["reasons"] == []

    # Auto-detect directory without --submission flag too
    rc2 = main(["verify", str(sub_dir), "--json"])
    json_out = json.loads(capsys.readouterr().out)
    assert rc2 == 0
    assert json_out["status"] == "VERIFIED"

    # Missing submission with --submission writes REJECTED verdict and exits 2
    out_bad = tmp_path / "out_bad.json"
    rc3 = main(["verify", "--submission", str(tmp_path / "submissions" / "missing-one"), "--verdict-out", str(out_bad)])
    bad_out = capsys.readouterr().out
    assert rc3 == 2
    assert "REJECTED" in bad_out
    assert "missing_files" in bad_out
    bad_data = json.loads(out_bad.read_text(encoding="utf-8"))
    assert bad_data["status"] == "REJECTED"
    assert any(r["code"] == "missing_files" for r in bad_data["reasons"])


def test_discover_submissions_and_write_index(valid_run, tmp_path):
    from robocoder.submissions import discover_submissions, validate_submission, write_verdicts_index

    sub_a = make_bundle(valid_run, tmp_path, "sub-a")
    sub_b = tmp_path / "submissions" / "sub-b"
    sub_b.mkdir(parents=True)
    # Ignored entries in submissions/
    (tmp_path / "submissions" / ".gitkeep").write_text("", encoding="utf-8")
    (tmp_path / "submissions" / "README.md").write_text("info", encoding="utf-8")

    found = discover_submissions(tmp_path / "submissions")
    assert [p.name for p in found] == ["sub-a", "sub-b"]

    verdicts = [validate_submission(sub_a), validate_submission(sub_b)]
    idx_path = tmp_path / "verdicts_index.json"
    write_verdicts_index(verdicts, idx_path)
    idx = json.loads(idx_path.read_text(encoding="utf-8"))
    assert idx["schema_version"] == 1
    assert [s["submission"] for s in idx["submissions"]] == ["sub-a", "sub-b"]
    assert [s["status"] for s in idx["submissions"]] == ["VERIFIED", "REJECTED"]


def test_submissions_workflow_and_docs_exist():
    wf_path = REPO_ROOT / ".github" / "workflows" / "submissions.yml"
    assert wf_path.is_file(), "missing .github/workflows/submissions.yml"
    wf_text = wf_path.read_text(encoding="utf-8")
    assert "pull_request:" in wf_text
    assert "pull_request_target" not in wf_text
    assert "submissions/**" in wf_text
    assert "contents: read" in wf_text
    assert "robocoder verify" in wf_text
    assert "upload-artifact" in wf_text
    # Guard against unsafe shell interpolation of untrusted PR metadata
    assert "${{ github.event.pull_request.title" not in wf_text
    assert "${{ github.event.pull_request.body" not in wf_text
    assert "${{ github.head_ref" not in wf_text

    doc_path = REPO_ROOT / "docs" / "SUBMISSIONS.md"
    assert doc_path.is_file(), "missing docs/SUBMISSIONS.md"
    doc_text = doc_path.read_text(encoding="utf-8")
    for token in ("submissions/<name>/", "result.json", "replays/", "robocoder verify", "VERIFIED", "REJECTED", "verdict"):
        assert token in doc_text, f"docs/SUBMISSIONS.md missing {token!r}"


def test_plan_pr_verification_scope_and_partial_deletion(tmp_path):
    from robocoder.submissions import plan_pr_verification

    root = tmp_path / "submissions"
    (root / "sub-a").mkdir(parents=True)
    (root / "sub-b").mkdir(parents=True)
    # sub-deleted does not exist on disk anymore

    # Normal + partial deletion (deleting a replay inside sub-b keeps sub-b in targets) + full deletion (sub-deleted skipped)
    targets, errors = plan_pr_verification(
        [
            "submissions/sub-a/result.json",
            "submissions/sub-b/replays/abc/attempt_1.json.gz",
            "submissions/sub-deleted/result.json",
            "submissions/README.md",
        ],
        root,
    )
    assert errors == []
    assert targets == ["sub-a", "sub-b"]

    # Changes outside submissions/ are rejected
    _, outside_errors = plan_pr_verification(
        ["submissions/sub-a/result.json", "robocoder/verify.py"],
        root,
    )
    assert any("outside submissions/" in e and "robocoder/verify.py" in e for e in outside_errors)

    # Stray files directly under submissions/ are rejected
    _, stray_errors = plan_pr_verification(["submissions/result.json"], root)
    assert any("inside submissions/<name>/" in e and "submissions/result.json" in e for e in stray_errors)


def test_verdict_from_dict_rejects_contradictory_status():
    from robocoder.submissions import SubmissionVerdict

    with pytest.raises(ValueError, match="VERIFIED"):
        SubmissionVerdict.from_dict({
            "submission": "bad",
            "status": "VERIFIED",
            "reasons": [{"code": "leak_flag", "message": "flagged"}],
        })
    with pytest.raises(ValueError, match="REJECTED"):
        SubmissionVerdict.from_dict({
            "submission": "bad",
            "status": "REJECTED",
            "reasons": [],
        })


def test_no_replay_still_checks_score_consistency(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    forged = rechain_run(
        replace(run, solved=True, score=0.5, attempts=[*run.attempts[:-1], replace(run.attempts[-1], score=0.5)])
    )
    sub_dir = make_bundle(valid_run, tmp_path, "score_forged", run_override=forged)

    verdict = validate_submission(sub_dir, replay=False)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "replay_mismatch" and "1.0" in r.message for r in verdict.reasons)


def test_review_unhashable_attempt_and_nul_replay_file_do_not_crash(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    assert run.chain is not None
    # Non-scalar attempt id in chain must return REJECTED, never crash with TypeError
    bad_chain = {**run.chain, "attempts": [{"attempt": [1], "replay_file": "replays/missing.json.gz"}]}
    sub_a = make_bundle(valid_run, tmp_path, "unhashable_att", run_override=replace(run, chain=bad_chain))
    v_a = validate_submission(sub_a)
    assert v_a.status == STATUS_REJECTED
    assert any(r.code == "missing_files" for r in v_a.reasons)

    # Embedded NUL in replay_file must return REJECTED, never crash with ValueError
    nul_chain = {**run.chain, "attempts": [{"attempt": 1, "replay_file": "replays/x\x00y.json.gz"}]}
    sub_b = make_bundle(valid_run, tmp_path, "nul_path", run_override=replace(run, chain=nul_chain))
    v_b = validate_submission(sub_b)
    assert v_b.status == STATUS_REJECTED
    assert any(r.code == "missing_files" for r in v_b.reasons)


def test_review_deeply_nested_json_returns_rejected_and_writes_verdict(tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    sub_dir = tmp_path / "submissions" / "nested_json"
    sub_dir.mkdir(parents=True)
    (sub_dir / "result.json").write_text("[" * 2500 + "]" * 2500, encoding="utf-8")
    out = tmp_path / "verdict.json"

    verdict = validate_submission(sub_dir, verdict_out=out)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "invalid_result" for r in verdict.reasons)
    assert out.is_file()


def test_review_plan_pr_verification_handles_root_and_dotdot_and_symlinks(tmp_path):
    from robocoder.submissions import plan_pr_verification

    root = tmp_path / "submissions"
    root.mkdir()
    # Root "submissions" entry must not raise IndexError
    targets, errors = plan_pr_verification(["submissions"], root)
    assert targets == []
    assert errors

    # Traversal inside submissions/ must be rejected
    targets2, errors2 = plan_pr_verification(["submissions/../robocoder/verify.py"], root)
    assert targets2 == []
    assert errors2

    # Symlink at allowed root file submissions/README.md must be rejected
    outside = tmp_path / "secret.txt"
    outside.write_text("x", encoding="utf-8")
    os.symlink(outside, root / "README.md")
    _, errors3 = plan_pr_verification(["submissions/README.md"], root)
    assert any("symlink" in e.lower() for e in errors3)


def test_review_verdict_from_dict_strict_types():
    from robocoder.submissions import SubmissionVerdict

    with pytest.raises(ValueError, match="ranking_eligible"):
        SubmissionVerdict.from_dict({"submission": "demo", "status": "VERIFIED", "ranking_eligible": "false"})
    with pytest.raises(ValueError, match="non-finite"):
        SubmissionVerdict.from_json('{"submission":"demo","status":"VERIFIED","score":NaN}')
    with pytest.raises(ValueError, match="score"):
        SubmissionVerdict.from_dict({"submission": "demo", "status": "VERIFIED", "score": float("nan")})
    with pytest.raises(ValueError, match="solved"):
        SubmissionVerdict.from_dict({"submission": "demo", "status": "VERIFIED", "solved": "false"})
    with pytest.raises(ValueError, match="task_version"):
        SubmissionVerdict.from_dict({"submission": "demo", "status": "VERIFIED", "task_version": True})


def test_review_regraded_and_heldout_inconsistent_submissions_rejected(valid_run, tmp_path):
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    # Regraded bundles are rejected for outside submissions
    regraded = rechain_run(replace(run, regrades=[{"previous": {"task_hash": "0" * 64}, "new": {"task_hash": run.task_hash}}]))
    sub_rg = make_bundle(valid_run, tmp_path, "regraded_sub", run_override=regraded)
    v_rg = validate_submission(sub_rg)
    assert v_rg.status == STATUS_REJECTED
    assert any(r.code == "task_version_mismatch" and "regrade" in r.message.lower() for r in v_rg.reasons)

    # Attempt claiming passed=True with heldout_passed=False or None is rejected even before replay
    bad_att = replace(run.attempts[0], passed=True, heldout_passed=False, score=1.0)
    forged = rechain_run(replace(run, solved=True, score=1.0, heldout_passed=False, attempts=[bad_att]))
    sub_ho = make_bundle(valid_run, tmp_path, "heldout_lie", run_override=forged)
    v_ho = validate_submission(sub_ho, replay=False)
    assert v_ho.status == STATUS_REJECTED
    assert any(r.code == "replay_mismatch" and "held-out" in r.message.lower() for r in v_ho.reasons)


def test_review_validate_submission_dot_in_cwd_and_cli_json_on_result_file(valid_run, tmp_path, monkeypatch, capsys):
    from robocoder.submissions import STATUS_VERIFIED, validate_submission

    sub_dir = make_bundle(valid_run, tmp_path, "dot-sub")
    monkeypatch.chdir(sub_dir)
    verdict = validate_submission(Path("."))
    assert verdict.status == STATUS_VERIFIED, verdict.reasons
    assert verdict.submission == "dot-sub"

    # Passing --json on a normal result file must not falsely reject it as a missing submission dir
    rc = main(["verify", str(sub_dir / "result.json"), "--results-dir", str(sub_dir), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["status"] == "VERIFIED"


def test_review_workflow_hardening_and_markdown_escaping():
    from robocoder.submissions import STATUS_REJECTED, RejectionReason, SubmissionVerdict, render_summary_markdown

    wf_text = (REPO_ROOT / ".github" / "workflows" / "submissions.yml").read_text(encoding="utf-8")
    # Scope check must run BEFORE pip install -e . and must pass --no-renames to git diff
    scope_pos = wf_text.index("--no-renames")
    pip_pos = wf_text.index("pip install -e .")
    assert scope_pos < pip_pos, "PR scope check must run before installing untrusted PR code"
    assert 'verdicts_dir = out_dir / "verdicts"' in wf_text
    assert 'verdict_file = verdicts_dir / verdict_filename_for(name)' in wf_text

    # Markdown summary escapes pipes, backticks, and newlines in untrusted fields
    evil = SubmissionVerdict(
        submission="evil-sub",
        status=STATUS_REJECTED,
        task="bad\n| fake | **VERIFIED** |",
        run_id="abc|def`ghi",
        reasons=[RejectionReason("unknown_task", "bad\n| row |")],
    )
    md = render_summary_markdown([evil])
    table_rows = [ln for ln in md.splitlines() if ln.startswith("|")]
    # Header + separator + 1 data row only (no injected extra table row)
    assert len(table_rows) == 3
    row = table_rows[2]
    assert row.startswith("| `evil-sub` | **REJECTED** |")
    assert "| **VERIFIED** |" not in md
    assert "`abc\\|def'ghi`" in row


def test_additional_edge_cases_utf8_runid_agent_error_leak_size_caps(valid_run, tmp_path, monkeypatch):
    from robocoder.submissions import STATUS_REJECTED, validate_submission
    from robocoder.types import AgentErrorRecord

    # Non-UTF-8 result.json
    sub_utf = tmp_path / "submissions" / "bad_utf8"
    sub_utf.mkdir(parents=True)
    (sub_utf / "result.json").write_bytes(b"\xff\xfe\x00\x01")
    v_utf = validate_submission(sub_utf)
    assert v_utf.status == STATUS_REJECTED
    assert any(r.code == "invalid_result" for r in v_utf.reasons)

    # Empty run_id
    run, _, _ = valid_run
    sub_rid = make_bundle(valid_run, tmp_path, "empty_runid", run_override=replace(run, run_id="   "))
    v_rid = validate_submission(sub_rid)
    assert v_rid.status == STATUS_REJECTED
    assert any(r.code == "invalid_result" and "run_id" in r.message for r in v_rid.reasons)

    # Flagged agent_error leak_audit
    err_rec = AgentErrorRecord(
        attempt=1, reason="agent_failed", message="err", agent_seconds=1.0,
        leak_audit={"status": "flagged", "findings": [{"category": "salt_file"}], "scanned": {}},
    )
    sub_err = make_bundle(valid_run, tmp_path, "err_leak", run_override=rechain_run(replace(run, agent_errors=[err_rec])))
    v_err = validate_submission(sub_err)
    assert v_err.status == STATUS_REJECTED
    assert any(r.code == "leak_flag" and "agent_error 1" in r.message for r in v_err.reasons)

    # Backslash in replay_file rejected
    bs_chain = {**run.chain, "attempts": [{**run.chain["attempts"][0], "replay_file": r"replays\a\b.json.gz"}]}
    sub_bs = make_bundle(valid_run, tmp_path, "backslash_path", run_override=replace(run, chain=bs_chain))
    v_bs = validate_submission(sub_bs)
    assert v_bs.status == STATUS_REJECTED
    assert any(r.code == "missing_files" for r in v_bs.reasons)

    # Compressed replay size cap enforced
    import robocoder.submissions as S

    monkeypatch.setattr(S, "MAX_REPLAY_COMPRESSED_BYTES", 10)
    sub_big = make_bundle(valid_run, tmp_path, "big_replay")
    v_big = validate_submission(sub_big)
    assert v_big.status == STATUS_REJECTED
    assert any(r.code == "invalid_result" and "compressed limit" in r.message for r in v_big.reasons)


def test_solved_salted_submission_requires_matching_salt_for_ranking(tmp_path, monkeypatch):
    """End-to-end SOLVED submission with reference controller: verified with and without salt, rankable ONLY with matching salt."""
    from robocoder.agents.base import AgentCallResult
    from robocoder.submissions import STATUS_VERIFIED, can_rank, validate_submission

    class RefAgent:
        name = "scripted"
        model = "default"
        jail = "none"

        def __init__(self, ref_code: str):
            self.ref_code = ref_code

        def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
            (workdir / "controller.py").write_text(self.ref_code, encoding="utf-8")
            log = workdir / "agent.log"
            log.write_text("wrote controller\n", encoding="utf-8")
            return AgentCallResult(ok=True, seconds=0.1, log_path=log)

    task = get_task("cartpole_balance")
    ref_code = task.reference_path.read_text(encoding="utf-8")
    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "solved-submission-salt-test")
    monkeypatch.setenv("ROBOCODER_HELDOUT_ROUND", "round-solved")
    orig_git_info = P.harness_git_info
    P.harness_git_info = lambda: ("c" * 40, False)
    try:
        run = solve(task, RefAgent(ref_code), 1, tmp_path / "runs", tmp_path / "results", render=False)
    finally:
        P.harness_git_info = orig_git_info
    assert run.solved is True

    res_dir = tmp_path / "results"
    res_json = next(p for p in res_dir.glob("*.json") if p.name != "index.json")
    sub_dir = tmp_path / "submissions" / "solved-salted"
    sub_dir.mkdir(parents=True)
    shutil.copy2(res_json, sub_dir / "result.json")
    shutil.copytree(res_dir / "replays", sub_dir / "replays")

    # With matching salt: held-out seeds re-run -> VERIFIED + ranking_eligible=True
    v_with = validate_submission(sub_dir)
    assert v_with.status == STATUS_VERIFIED, v_with.reasons
    assert v_with.solved is True
    assert v_with.heldout_verified is True
    assert v_with.ranking_eligible is True
    assert can_rank(v_with) is True

    # Without matching salt (e.g., public PR CI): still VERIFIED on visible seeds, NOT ranking-eligible
    monkeypatch.delenv("ROBOCODER_HELDOUT_SALT")
    v_without = validate_submission(sub_dir)
    assert v_without.status == STATUS_VERIFIED, v_without.reasons
    assert v_without.heldout_verified is False
    assert v_without.ranking_eligible is False
    assert can_rank(v_without) is False


def test_review2_bundled_dot_robocoder_salt_rejected_and_cannot_spoof_ranking(tmp_path, monkeypatch):
    """A submission containing .robocoder/heldout_salt must be rejected and never spoof heldout_verified from cwd."""
    from robocoder.submissions import STATUS_REJECTED, can_rank, validate_submission

    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "attacker-chosen-salt")
    monkeypatch.setenv("ROBOCODER_HELDOUT_ROUND", "round-spoof")
    orig_git_info = P.harness_git_info
    P.harness_git_info = lambda: ("d" * 40, False)
    try:
        run = solve(get_task("cartpole_balance"), ScriptedAgent(), 1, tmp_path / "runs", tmp_path / "results", render=False)
    finally:
        P.harness_git_info = orig_git_info

    res_dir = tmp_path / "results"
    res_json = next(p for p in res_dir.glob("*.json") if p.name != "index.json")
    sub_dir = tmp_path / "submissions" / "spoof-salt"
    sub_dir.mkdir(parents=True)
    shutil.copy2(res_json, sub_dir / "result.json")
    shutil.copytree(res_dir / "replays", sub_dir / "replays")
    (sub_dir / ".robocoder").mkdir()
    (sub_dir / ".robocoder" / "heldout_salt").write_text("attacker-chosen-salt\n", encoding="utf-8")

    monkeypatch.delenv("ROBOCODER_HELDOUT_SALT")
    monkeypatch.chdir(sub_dir)
    verdict = validate_submission(Path("."))
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "leak_flag" and ".robocoder" in r.message for r in verdict.reasons)
    assert verdict.heldout_verified is False
    assert verdict.ranking_eligible is False
    assert can_rank(verdict) is False


def test_review2_forged_heldout_pass_rate_and_row_mismatch_rejected(valid_run, tmp_path, monkeypatch):
    """Forging run.heldout_passed or heldout_pass_rate (even re-chained) must be rejected."""
    from robocoder.agents.base import AgentCallResult
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    class RefAgent:
        name = "scripted"
        model = "default"
        jail = "none"

        def __init__(self, ref_code: str):
            self.ref_code = ref_code

        def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
            (workdir / "controller.py").write_text(self.ref_code, encoding="utf-8")
            log = workdir / "agent.log"
            log.write_text("wrote controller\n", encoding="utf-8")
            return AgentCallResult(ok=True, seconds=0.1, log_path=log)

    task = get_task("cartpole_balance")
    ref_code = task.reference_path.read_text(encoding="utf-8")
    orig_git_info = P.harness_git_info
    P.harness_git_info = lambda: ("e" * 40, False)
    try:
        run = solve(task, RefAgent(ref_code), 1, tmp_path / "runs", tmp_path / "results", render=False)
    finally:
        P.harness_git_info = orig_git_info
    res_dir = tmp_path / "results"

    # Forge attempt heldout_pass_rate to disagree with bundle's heldout digest (10/10 -> 0.5)
    forged_att = replace(run.attempts[0], heldout_pass_rate=0.5)
    forged_run = rechain_run(replace(run, heldout_pass_rate=0.5, attempts=[forged_att]))
    sub_a = tmp_path / "submissions" / "forged-ho-rate"
    sub_a.mkdir(parents=True)
    shutil.copytree(res_dir / "replays", sub_a / "replays")
    (sub_a / "result.json").write_text(forged_run.to_json(), encoding="utf-8")
    v_a = validate_submission(sub_a, replay=False)
    assert v_a.status == STATUS_REJECTED
    assert any(r.code == "replay_mismatch" and "heldout_pass_rate" in r.message for r in v_a.reasons)

    # Forge top-level run.heldout_passed to disagree with last attempt on an unsolved run
    run_fail, _, _ = valid_run
    forged_row = rechain_run(replace(run_fail, heldout_passed=True, heldout_pass_rate=1.0))
    sub_b = make_bundle(valid_run, tmp_path, "forged-row-ho", run_override=forged_row)
    v_b = validate_submission(sub_b, replay=False)
    assert v_b.status == STATUS_REJECTED
    assert any(r.code == "replay_mismatch" and "heldout" in r.message.lower() for r in v_b.reasons)


def test_review2_forged_unsolved_score_inflation_rejected(valid_run, tmp_path):
    """Inflating score on an unsolved run (re-chaining result_sha256) must be rejected."""
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    assert run.solved is False
    inflated_att = replace(run.attempts[-1], score=0.99)
    inflated = rechain_run(replace(run, score=0.99, attempts=[*run.attempts[:-1], inflated_att]))
    sub_dir = make_bundle(valid_run, tmp_path, "inflated-score", run_override=inflated)

    verdict = validate_submission(sub_dir, replay=False)
    assert verdict.status == STATUS_REJECTED
    assert any(r.code == "replay_mismatch" and "score" in r.message.lower() for r in verdict.reasons)


def test_review2_malformed_inputs_never_crash_validator(valid_run, tmp_path):
    """Non-int attempt id, NaN JSON, empty path, >255-byte name, and reserved names must cleanly return REJECTED."""
    from robocoder.submissions import STATUS_REJECTED, validate_submission, validate_submission_name

    # Empty path must NOT validate cwd
    v_empty = validate_submission("")
    assert v_empty.status == STATUS_REJECTED
    assert any(r.code == "invalid_submission_name" for r in v_empty.reasons)

    # Excessively long folder name (>255 bytes triggers ENAMETOOLONG on stat) must not raise OSError
    v_long = validate_submission(tmp_path / "submissions" / ("a" * 300))
    assert v_long.status == STATUS_REJECTED
    assert any(r.code == "invalid_submission_name" for r in v_long.reasons)

    # Reserved root names rejected as submission names
    for reserved in ("README.md", ".gitkeep", "index.json", "verdicts.json"):
        assert validate_submission_name(reserved) is not None

    # Unhashable attempt.attempt ([1]) in result.json must not raise TypeError
    run, _, _ = valid_run
    bad_att = replace(run.attempts[0], attempt=[1])  # type: ignore[arg-type]
    bad_run = rechain_run(replace(run, attempts=[bad_att]))
    sub_att = make_bundle(valid_run, tmp_path, "list-attempt", run_override=bad_run)
    v_att = validate_submission(sub_att)
    assert v_att.status == STATUS_REJECTED
    assert any(r.code == "invalid_result" for r in v_att.reasons)

    # Non-finite JSON constant (NaN) in result.json must be rejected as invalid_result
    sub_nan = make_bundle(valid_run, tmp_path, "nan-json")
    raw = (sub_nan / "result.json").read_text(encoding="utf-8")
    (sub_nan / "result.json").write_text(raw.replace('"total_wall_seconds":', '"total_wall_seconds": NaN, "_orig_wall":'), encoding="utf-8")
    v_nan = validate_submission(sub_nan)
    assert v_nan.status == STATUS_REJECTED
    assert any(r.code == "invalid_result" for r in v_nan.reasons)


def test_review2_empty_local_salt_file_does_not_crash_validate_submission(valid_run, tmp_path, monkeypatch):
    """A broken/empty .robocoder/heldout_salt in cwd must not crash validate_submission with ValueError."""
    from robocoder.submissions import STATUS_VERIFIED, validate_submission

    run, _, _ = valid_run
    salted = rechain_run(replace(run, heldout_mode="salted", heldout_round="r1", heldout_salt_fingerprint="01234567"))
    sub_dir = make_bundle(valid_run, tmp_path, "salted-broken-env", run_override=salted)

    work = tmp_path / "work"
    (work / ".robocoder").mkdir(parents=True)
    (work / ".robocoder" / "heldout_salt").write_text("", encoding="utf-8")
    monkeypatch.delenv("ROBOCODER_HELDOUT_SALT", raising=False)
    monkeypatch.chdir(work)

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_VERIFIED, verdict.reasons
    assert verdict.heldout_verified is False
    assert verdict.ranking_eligible is False


def test_review2_verdict_filename_sanitization_and_index_scope_errors_and_md_links(tmp_path):
    """Artifact-unsafe submission names get safe verdict filenames; index.json preserves scope_errors; markdown escapes links."""
    from robocoder.submissions import (
        STATUS_REJECTED,
        RejectionReason,
        SubmissionVerdict,
        plan_pr_verification,
        render_summary_markdown,
        verdict_filename_for,
        write_verdicts_index,
    )

    # Artifact-unsafe characters (: * ? " < > | \n) must never appear in verdict filenames
    bad_name = 'evil:name*?<>"|\n'
    fname = verdict_filename_for(bad_name)
    assert fname.endswith(".json")
    assert all(ch not in fname for ch in ':*?"<>|\n\r/\\')
    assert verdict_filename_for("valid-sub_1.0") == "valid-sub_1.0.json"

    # plan_pr_verification must not strip leading whitespace into a valid submissions/ path
    targets, errs = plan_pr_verification([" submissions/demo/result.json"], tmp_path / "submissions")
    assert targets == []
    assert errs

    # write_verdicts_index preserves scope_errors when provided
    idx_path = tmp_path / "index.json"
    write_verdicts_index([], idx_path, scope_errors=["bad scope"])
    idx = json.loads(idx_path.read_text(encoding="utf-8"))
    assert idx["scope_errors"] == ["bad scope"]

    # Markdown summary escapes link/image syntax brackets
    v = SubmissionVerdict(
        submission="demo",
        status=STATUS_REJECTED,
        reasons=[RejectionReason("unknown_task", "![img](https://evil.example/x)")],
    )
    md = render_summary_markdown([v])
    assert "![img](" not in md
    assert "verdict_filename_for" in (REPO_ROOT / ".github" / "workflows" / "submissions.yml").read_text(encoding="utf-8")


def test_huge_json_int_in_heldout_pass_rate_or_bundle_score_is_rejected_not_overflow_error(valid_run, tmp_path):
    """Huge JSON ints (e.g. 10**400) must produce REJECTED, never crash validate_submission with OverflowError."""
    import gzip
    from robocoder.submissions import STATUS_REJECTED, validate_submission

    run, _, _ = valid_run
    huge = 10**400
    bad_run = rechain_run(replace(run, heldout_pass_rate=huge))
    sub_a = make_bundle(valid_run, tmp_path, "huge-rate", run_override=bad_run)
    v_a = validate_submission(sub_a, replay=False)
    assert v_a.status == STATUS_REJECTED
    assert any(r.code == "invalid_result" and "heldout_pass_rate" in r.message for r in v_a.reasons)

    # Huge int inside attempt.heldout_pass_rate
    bad_att = replace(run.attempts[0], heldout_pass_rate=huge)
    bad_run_b = rechain_run(replace(run, attempts=[bad_att]))
    sub_b = make_bundle(valid_run, tmp_path, "huge-att-rate", run_override=bad_run_b)
    v_b = validate_submission(sub_b, replay=False)
    assert v_b.status == STATUS_REJECTED
    assert any(r.code == "invalid_result" and "heldout_pass_rate" in r.message for r in v_b.reasons)

    # Huge int inside bundle visible seed score
    sub_c = make_bundle(valid_run, tmp_path, "huge-bundle-score")
    rf = sub_c / run.chain["attempts"][0]["replay_file"]
    b = json.loads(gzip.decompress(rf.read_bytes()))
    b["report"]["seeds"][0]["score"] = huge
    rf.write_bytes(gzip.compress(json.dumps(b).encode("utf-8")))
    v_c = validate_submission(sub_c, replay=False)
    assert v_c.status == STATUS_REJECTED




