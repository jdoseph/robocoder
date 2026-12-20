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


def test_salted_verified_submission_is_ranking_eligible(valid_run, tmp_path):
    from robocoder.submissions import STATUS_VERIFIED, can_rank, validate_submission

    run, _, _ = valid_run
    salted = rechain_run(replace(run, heldout_mode="salted", heldout_round="r1", heldout_salt_fingerprint="01234567"))
    sub_dir = make_bundle(valid_run, tmp_path, "salted-run", run_override=salted)

    verdict = validate_submission(sub_dir)
    assert verdict.status == STATUS_VERIFIED, verdict.reasons
    assert verdict.heldout_mode == "salted"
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

