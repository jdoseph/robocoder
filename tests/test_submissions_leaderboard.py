"""Tests for outside submissions slice 2: wiring verified outside submissions into leaderboard ranking."""

from __future__ import annotations

import gzip
import json
import os
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from robocoder import integrity
from robocoder import leaderboard
from robocoder import provenance as P
from robocoder.agents import ScriptedAgent
from robocoder.agents.base import AgentCallResult
from robocoder.cli import main
from robocoder.loop import solve
from robocoder.submissions import (
    STATUS_REJECTED,
    STATUS_VERIFIED,
    RejectionReason,
    SubmissionVerdict,
    can_rank,
    validate_submission,
    write_verdicts_index,
)
from robocoder.tasks import get_task
from robocoder.taskversion import task_hash
from tests.test_leaderboard import make_run


def _verdict(
    submission: str = "sub_ok",
    *,
    status: str = STATUS_VERIFIED,
    reasons: list[RejectionReason] | None = None,
    run_id: str = "run_sub_1",
    agent: str = "outside-agent",
    model: str = "m1",
    task: str = "cartpole_balance",
    task_version: int | None = None,
    task_hash_val: str | None = None,
    solved: bool | None = True,
    score: float | None = 1.0,
    heldout_mode: str | None = "salted",
    heldout_verified: bool = True,
    ranking_eligible: bool = True,
    schema_version: int = 1,
) -> SubmissionVerdict:
    t = get_task(task)
    return SubmissionVerdict(
        schema_version=schema_version,
        submission=submission,
        status=status,
        reasons=list(reasons) if reasons is not None else (
            [RejectionReason("replay_mismatch", "diverged")] if status == STATUS_REJECTED else []
        ),
        run_id=run_id,
        agent=agent,
        model=model,
        task=task,
        task_version=t.version if task_version is None else task_version,
        task_hash=task_hash(t) if task_hash_val is None else task_hash_val,
        solved=solved,
        score=score,
        heldout_mode=heldout_mode,
        heldout_verified=heldout_verified,
        ranking_eligible=ranking_eligible,
        seeds_replayed=3,
        verified_at="2026-12-20T00:00:00Z",
    )


def _ranking_section(md: str) -> str:
    assert "## Ranking" in md
    return md.split("## Ranking", 1)[1].split("\n## ", 1)[0]


def test_can_rank_requires_schema_v1_salted_heldout_verified_and_valid_name() -> None:
    assert can_rank(_verdict()) is True
    assert can_rank(_verdict(status=STATUS_REJECTED, ranking_eligible=True, heldout_verified=True)) is False
    assert can_rank(_verdict(ranking_eligible=False)) is False
    assert can_rank(_verdict(heldout_verified=False, ranking_eligible=True)) is False
    assert can_rank(_verdict(heldout_mode="public-dev", ranking_eligible=True, heldout_verified=True)) is False
    assert can_rank(_verdict(schema_version=2)) is False
    assert can_rank(_verdict(schema_version=True)) is False  # type: ignore[arg-type]
    assert can_rank(_verdict(submission="../escape")) is False
    assert can_rank(_verdict(submission="README.md")) is False


def test_load_verdicts_index_roundtrip_and_strict_schema_v1(tmp_path: Path) -> None:
    from robocoder.submissions import load_verdicts_index

    v_ok = _verdict("sub_a", run_id="r1")
    v_rej = _verdict("sub_b", status=STATUS_REJECTED, run_id="r2", ranking_eligible=False, heldout_verified=False)
    idx = tmp_path / "verdicts" / "index.json"
    write_verdicts_index([v_ok, v_rej], idx)

    loaded = load_verdicts_index(idx)
    assert len(loaded) == 2
    assert loaded[0].submission == "sub_a" and can_rank(loaded[0]) is True
    assert loaded[1].submission == "sub_b" and can_rank(loaded[1]) is False

    # Wrong top-level schema_version (2, 0, True, "1", missing) rejected
    for bad_ver in (2, 0, True, "1", None):
        p = tmp_path / f"bad_ver_{bad_ver}.json"
        payload = {"submissions": [v_ok.to_dict()]}
        if bad_ver is not None:
            payload["schema_version"] = bad_ver
        p.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ValueError):
            load_verdicts_index(p)

    # Wrong entry-level schema_version rejected
    bad_entry = v_ok.to_dict()
    bad_entry["schema_version"] = 2
    p_entry = tmp_path / "bad_entry_ver.json"
    p_entry.write_text(json.dumps({"schema_version": 1, "submissions": [bad_entry]}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_verdicts_index(p_entry)

    # Non-empty scope_errors rejected fail-closed
    p_scope = tmp_path / "scope_err.json"
    write_verdicts_index([v_ok], p_scope, scope_errors=["modified files outside submissions/"])
    with pytest.raises(ValueError):
        load_verdicts_index(p_scope)

    # Non-finite JSON constant rejected
    p_nan = tmp_path / "nan.json"
    p_nan.write_text('{"schema_version": 1, "submissions": [{"submission": "x", "status": "VERIFIED", "score": NaN}]}', encoding="utf-8")
    with pytest.raises(ValueError):
        load_verdicts_index(p_nan)

    # Symlinked verdicts index rejected
    link = tmp_path / "link_index.json"
    os.symlink(idx, link)
    with pytest.raises(ValueError):
        load_verdicts_index(link)


def test_ranking_table_ranks_only_verified_eligible_verdicts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(integrity, "provenance_complete", lambda run: True)

    # A publishable local run whose public run_id was copied by a rejected outside submission: the local run must survive
    copied_run = replace(make_run("copied-agent", "cartpole_balance", True, 1, 5.0, "run_copied", "m1"), heldout_mode="salted", score=1.0)
    local_ok = replace(make_run("local-agent", "cartpole_balance", True, 1, 5.0, "run_local", "m1"), heldout_mode="salted", score=1.0)

    v_copy = _verdict(
        "sub_copy",
        status=STATUS_REJECTED,
        run_id="run_copied",
        agent="copied-agent",
        model="m1",
        ranking_eligible=False,
        heldout_verified=False,
    )
    v_eligible_solved = _verdict("sub_ok_1", run_id="run_sub_1", agent="ext-alice", model="claude-x", solved=True, score=1.0)
    v_eligible_unsolved = _verdict("sub_ok_2", run_id="run_sub_2", agent="ext-alice", model="claude-x", solved=False, score=0.4)
    v_public_dev = _verdict(
        "sub_pubdev",
        run_id="run_sub_3",
        agent="ext-pubdev",
        model="m1",
        heldout_mode="public-dev",
        heldout_verified=False,
        ranking_eligible=False,
    )
    v_rejected = _verdict(
        "sub_rej",
        status=STATUS_REJECTED,
        run_id="run_sub_4",
        agent="ext-rejected",
        model="m1",
        ranking_eligible=False,
        heldout_verified=False,
    )

    _, rows = leaderboard.ranking_table(
        [local_ok, copied_run],
        verdicts=[v_copy, v_eligible_solved, v_eligible_unsolved, v_public_dev, v_rejected],
    )
    agents = [r[1] for r in rows]
    assert "local-agent (m1)" in agents
    assert "submitted: ext-alice (claude-x)" in agents
    assert "copied-agent (m1)" in agents
    assert "ext-pubdev (m1)" not in agents
    assert "ext-rejected (m1)" not in agents

    # ext-alice has 1 solved + 1 unsolved => 50% pass rate, 2 trials, mean score 70%
    alice_row = next(r for r in rows if r[1] == "submitted: ext-alice (claude-x)")
    assert alice_row[2] == "1"  # tasks
    assert alice_row[3] == "2"  # min trials / task
    assert alice_row[4:6] == ["2 / 5", "1 / 5 (20%)"]
    assert alice_row[6].startswith("50% ")
    assert alice_row[7].startswith("70% ")
    assert alice_row[8] == "preview: insufficient trials (<5)"


def test_ranking_table_dedupes_and_disqualifies_conflicting_or_malformed_verdicts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(integrity, "provenance_complete", lambda run: True)

    # 1. Duplicate submission name: REJECTED then VERIFIED -> both disqualified
    dup_sub_rej = _verdict("same_sub", status=STATUS_REJECTED, run_id="r_dup1", agent="dup-sub-agent", ranking_eligible=False, heldout_verified=False)
    dup_sub_ok = _verdict("same_sub", status=STATUS_VERIFIED, run_id="r_dup2", agent="dup-sub-agent", ranking_eligible=True, heldout_verified=True)

    # 2. Verified verdicts sharing a run_id but disagreeing on the outcome -> neither ranks
    dup_rid_1 = _verdict("sub_rid_a", run_id="shared_rid", agent="dup-rid-agent")
    dup_rid_2 = _verdict("sub_rid_b", run_id="shared_rid", agent="dup-rid-agent", solved=False, score=0.2)

    # 3. Same run_id in both runs and verdicts -> counted once, not twice
    shared_run = replace(make_run("once-agent", "cartpole_balance", True, 1, 5.0, "run_once", "m1"), heldout_mode="salted", score=1.0)
    shared_verdict = _verdict("sub_once", run_id="run_once", agent="once-agent", model="m1", solved=True, score=1.0)

    # 4. Unpublishable run in runs cannot be resurrected by a VERIFIED verdict for the same run_id
    leaked_run = replace(
        make_run("leaked-agent", "cartpole_balance", True, 1, 5.0, "run_leaked", "m1"),
        heldout_mode="salted",
        score=1.0,
        leak_audit={"status": "flagged", "findings": []},
    )
    leaked_verdict = _verdict("sub_leaked", run_id="run_leaked", agent="leaked-agent", model="m1", solved=True, score=1.0)

    # 5. Verdict disagreeing with the local run of the same run_id -> verdict ignored, local run stands
    mismatch_run = replace(make_run("mismatch-agent", "cartpole_balance", False, 1, 5.0, "run_mm", "m1"), heldout_mode="salted", score=0.2)
    mismatch_verdict = _verdict("sub_mm", run_id="run_mm", agent="mismatch-agent", model="m1", solved=True, score=1.0)

    # 6. Malformed/inconsistent verdict fields (solved=True with score=0.5, solved=False with score=1.0, empty run_id)
    bad_score_solved = _verdict("sub_bad1", run_id="r_bad1", agent="bad-score-agent", solved=True, score=0.5)
    bad_score_unsolved = _verdict("sub_bad2", run_id="r_bad2", agent="bad-score-agent", solved=False, score=1.0)
    empty_rid = _verdict("sub_bad3", run_id="", agent="bad-rid-agent")

    _, rows = leaderboard.ranking_table(
        [shared_run, leaked_run, mismatch_run],
        verdicts=[
            dup_sub_rej, dup_sub_ok,
            dup_rid_1, dup_rid_2,
            shared_verdict,
            leaked_verdict,
            mismatch_verdict,
            bad_score_solved, bad_score_unsolved, empty_rid,
        ],
    )
    assert [r[1] for r in rows] == ["once-agent (m1)", "mismatch-agent (m1)"]
    assert rows[0][3] == "1"  # counted once, not twice
    assert rows[1][3] == "1" and rows[1][6].startswith("0% ")


def test_copied_run_id_cannot_knock_out_a_verified_submission() -> None:
    victim = _verdict("sub_victim", run_id="r_victim", agent="victim")
    copy_ok = _verdict("a_copy", run_id="r_victim", agent="victim")
    copy_rejected = _verdict("b_copy", status=STATUS_REJECTED, run_id="r_victim", agent="victim", ranking_eligible=False, heldout_verified=False)
    _, rows = leaderboard.ranking_table([], verdicts=[copy_ok, copy_rejected, victim])
    assert [(r[1], r[3]) for r in rows] == [("submitted: victim (m1)", "1")]


def test_lookalike_agent_is_not_pooled_with_another_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(integrity, "provenance_complete", lambda run: True)
    local = replace(make_run("claude", "cartpole_balance", True, 1, 5.0, "r_local", "opus"), heldout_mode="salted", score=1.0)
    lookalike = _verdict("sub_look", run_id="r_look", agent="claude (opus)", model="", solved=False, score=0.0)
    _, rows = leaderboard.ranking_table([local], verdicts=[lookalike])
    assert len(rows) == 2
    assert rows[0][3] == "1" and rows[0][6].startswith("100% ")


def test_untrusted_agent_strings_cannot_inject_markdown() -> None:
    evil = _verdict("sub_evil", run_id="r_evil", agent="x\\|y<img src=x>[a](http://b)`")
    lines = leaderboard.markdown_table(leaderboard.ranking_table([], verdicts=[evil])).splitlines()
    assert len(lines) == 3
    assert lines[2].count("|") == lines[0].count("|")
    assert not set("<[`") & set(lines[2].split("|")[2])


@pytest.mark.parametrize("bad", ["a\nb", "a\x00b", "a\ud800b", "a" * 500])
def test_unprintable_or_oversized_agent_strings_never_rank(bad: str) -> None:
    # A lone surrogate would otherwise crash the UTF-8 write of LEADERBOARD.md
    assert leaderboard.ranking_table([], verdicts=[_verdict(agent=bad)])[1] == []
    assert leaderboard.ranking_table([], verdicts=[_verdict(model=bad)])[1] == []


def test_submission_counts_are_per_submission_with_or_without_bundles(tmp_path: Path) -> None:
    idx = tmp_path / "index.json"
    write_verdicts_index([_verdict("dup", run_id="r1"), _verdict("dup", run_id="r2")], idx)
    subs = tmp_path / "submissions"
    (subs / "dup").mkdir(parents=True)
    for d in (None, subs):
        with pytest.warns(UserWarning, match="duplicate"):
            assert leaderboard.resolve_submission_verdicts(d, idx) == ([], 1, 0)


def test_five_verified_submissions_reach_ranked_status() -> None:
    verdicts = [
        _verdict(f"sub_pro_{i}", run_id=f"sub_{i}", agent="ext-pro", model="v1", solved=True, score=1.0)
        for i in range(5)
    ]
    _, rows = leaderboard.ranking_table([], verdicts=verdicts)
    assert len(rows) == 1
    assert rows[0][1] == "submitted: ext-pro (v1)"
    assert rows[0][3] == "5"
    assert rows[0][-1] == "ranked"


def test_generate_with_verdicts_index_only(tmp_path: Path) -> None:
    results = tmp_path / "results"
    results.mkdir()
    verdicts_dir = tmp_path / "verdicts"
    idx_path = verdicts_dir / "index.json"
    write_verdicts_index(
        [
            _verdict("sub_ok", run_id="r_ok", agent="verified-ext", model="m1", solved=True, score=1.0),
            _verdict("sub_rej", status=STATUS_REJECTED, run_id="r_rej", agent="rejected-ext", model="m1", ranking_eligible=False, heldout_verified=False),
            _verdict("sub_pub", run_id="r_pub", agent="pubdev-ext", model="m1", heldout_mode="public-dev", heldout_verified=False, ranking_eligible=False),
        ],
        idx_path,
    )

    # Accepts both verdicts/index.json and verdicts/ directory
    for vp in (idx_path, verdicts_dir):
        md, page = tmp_path / "LEADERBOARD.md", tmp_path / "docs" / "index.html"
        leaderboard.generate(results, md, page, verdicts_path=vp)
        ranking_md = _ranking_section(md.read_text(encoding="utf-8"))
        assert "verified-ext (m1)" in ranking_md
        assert "rejected-ext" not in ranking_md
        assert "pubdev-ext" not in ranking_md
        assert "1 rejected outside submission(s)" in ranking_md
        assert "1 unverified or non-ranking-eligible outside submission(s)" in ranking_md
        # results/index.json stays clean (no submission rows injected into results/index.json)
        assert json.loads((results / "index.json").read_text(encoding="utf-8")) == []


def test_generate_with_submissions_dir_and_verdicts_e2e_real_bundles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """End-to-end test using real solve() bundles and real validate_submission() verdicts."""

    class RefAgent:
        name = "scripted"
        jail = "none"

        def __init__(self, ref_code: str, model: str = "ext-ref"):
            self.ref_code = ref_code
            self.model = model

        def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
            (workdir / "controller.py").write_text(self.ref_code, encoding="utf-8")
            log = workdir / "agent.log"
            log.write_text("wrote controller\n", encoding="utf-8")
            return AgentCallResult(ok=True, seconds=0.1, log_path=log)

    task = get_task("cartpole_balance")
    ref_code = task.reference_path.read_text(encoding="utf-8")
    subs_root = tmp_path / "submissions"

    def _build_submission(name: str, agent, salted: bool) -> Path:
        work = tmp_path / f"work_{name}"
        if salted:
            monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "slice2-e2e-secret-salt")
            monkeypatch.setenv("ROBOCODER_HELDOUT_ROUND", "slice2-r1")
        else:
            monkeypatch.delenv("ROBOCODER_HELDOUT_SALT", raising=False)
            monkeypatch.delenv("ROBOCODER_HELDOUT_ROUND", raising=False)
        orig_git_info = P.harness_git_info
        P.harness_git_info = lambda: ("a" * 40, False)
        try:
            solve(task, agent, 1, work / "runs", work / "results", render=False)
        finally:
            P.harness_git_info = orig_git_info
        res_dir = work / "results"
        res_json = next(p for p in res_dir.glob("*.json") if p.name != "index.json")
        sub_dir = subs_root / name
        sub_dir.mkdir(parents=True)
        shutil.copy2(res_json, sub_dir / "result.json")
        shutil.copytree(res_dir / "replays", sub_dir / "replays")
        return sub_dir

    # 1. Valid salted solved submission verified with matching salt -> VERIFIED + ranking_eligible
    sub_verified = _build_submission("sub_verified", RefAgent(ref_code, model="ext-verified"), salted=True)
    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "slice2-e2e-secret-salt")
    monkeypatch.setenv("ROBOCODER_HELDOUT_ROUND", "slice2-r1")
    v_verified = validate_submission(sub_verified)
    assert can_rank(v_verified) is True, v_verified.reasons

    # 2. Valid public-dev submission -> VERIFIED, NOT ranking_eligible
    sub_pubdev = _build_submission("sub_pubdev", RefAgent(ref_code, model="ext-pubdev"), salted=False)
    v_pubdev = validate_submission(sub_pubdev)
    assert v_pubdev.status == STATUS_VERIFIED and can_rank(v_pubdev) is False

    # 3. Rejected submission (tampered replay)
    rej_agent = ScriptedAgent()
    rej_agent.model = "ext-tampered"
    sub_rejected = _build_submission("sub_rejected", rej_agent, salted=True)
    replay_file = next((sub_rejected / "replays").rglob("*.json.gz"))
    replay_file.write_bytes(gzip.compress(b"{}"))
    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "slice2-e2e-secret-salt")
    v_rejected = validate_submission(sub_rejected)
    assert v_rejected.status == STATUS_REJECTED

    # 4. Unverified submission (present under submissions/, absent from verdicts/index.json, WITH forged local verdict.json!)
    sub_unverified = _build_submission("sub_unverified", RefAgent(ref_code, model="ext-unverified"), salted=True)
    forged_local = _verdict(
        "sub_unverified",
        run_id=json.loads((sub_unverified / "result.json").read_text())["run_id"],
        agent="scripted",
        model="ext-unverified",
    )
    (sub_unverified / "verdict.json").write_text(forged_local.to_json(), encoding="utf-8")

    # 5. Post-verification tampered submission: verified cleanly first, then result.json score edited
    sub_post = _build_submission("sub_post_tamper", RefAgent(ref_code, model="ext-post-tamper"), salted=True)
    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "slice2-e2e-secret-salt")
    v_post = validate_submission(sub_post)
    assert can_rank(v_post) is True, v_post.reasons
    raw_post = json.loads((sub_post / "result.json").read_text(encoding="utf-8"))
    raw_post["score"] = 0.5
    (sub_post / "result.json").write_text(json.dumps(raw_post), encoding="utf-8")

    # 6. Ghost verdict in verdicts/index.json whose bundle does not exist under submissions/
    v_ghost = _verdict("sub_ghost", run_id="ghost_run_1", agent="scripted", model="ext-ghost")

    verdicts_idx = tmp_path / "verdicts" / "index.json"
    write_verdicts_index([v_verified, v_pubdev, v_rejected, v_post, v_ghost], verdicts_idx)

    results = tmp_path / "results"
    results.mkdir()
    md, page = tmp_path / "LEADERBOARD.md", tmp_path / "docs" / "index.html"
    with pytest.warns(UserWarning):
        leaderboard.generate(results, md, page, submissions_dir=subs_root, verdicts_path=verdicts_idx)

    ranking_md = _ranking_section(md.read_text(encoding="utf-8"))
    assert "scripted (ext-verified)" in ranking_md
    assert "ext-pubdev" not in ranking_md
    assert "ext-tampered" not in ranking_md
    assert "ext-unverified" not in ranking_md
    assert "ext-post-tamper" not in ranking_md
    assert "ext-ghost" not in ranking_md


def test_generate_with_submissions_dir_without_verdicts_ranks_nothing(tmp_path: Path) -> None:
    subs_root = tmp_path / "submissions"
    sub_dir = subs_root / "unverified_only"
    sub_dir.mkdir(parents=True)
    run = replace(make_run("sneaky-agent", "cartpole_balance", True, 1, 5.0, "run_sneaky", "m1"), heldout_mode="salted", score=1.0)
    (sub_dir / "result.json").write_text(run.to_json(), encoding="utf-8")
    # Even a pre-committed verdict.json inside the submission bundle is ignored!
    (sub_dir / "verdict.json").write_text(_verdict("unverified_only", run_id="run_sneaky", agent="sneaky-agent", model="m1").to_json(), encoding="utf-8")

    results = tmp_path / "results"
    results.mkdir()
    md, page = tmp_path / "LEADERBOARD.md", tmp_path / "docs" / "index.html"
    leaderboard.generate(results, md, page, submissions_dir=subs_root, verdicts_path=None)

    ranking_md = _ranking_section(md.read_text(encoding="utf-8"))
    assert "sneaky-agent" not in ranking_md
    assert "1 unverified or non-ranking-eligible outside submission(s)" in ranking_md


def test_generate_corrupt_or_bad_schema_verdicts_index_fails_closed(tmp_path: Path) -> None:
    results = tmp_path / "results"
    results.mkdir()
    bad_idx = tmp_path / "verdicts" / "index.json"
    bad_idx.parent.mkdir()
    bad_idx.write_text(json.dumps({"schema_version": 2, "submissions": [_verdict("sub_v2", agent="v2-agent").to_dict()]}), encoding="utf-8")

    md, page = tmp_path / "LEADERBOARD.md", tmp_path / "docs" / "index.html"
    with pytest.warns(UserWarning, match="verdicts"):
        leaderboard.generate(results, md, page, verdicts_path=bad_idx)
    ranking_md = _ranking_section(md.read_text(encoding="utf-8"))
    assert "v2-agent" not in ranking_md


def test_cli_leaderboard_wires_verdicts_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "results").mkdir()
    idx_path = tmp_path / "verdicts" / "index.json"
    write_verdicts_index(
        [
            _verdict("sub_cli_ok", run_id="cli_ok_1", agent="cli-verified", model="m1", solved=True, score=1.0),
            _verdict("sub_cli_rej", status=STATUS_REJECTED, run_id="cli_rej_1", agent="cli-rejected", model="m1", ranking_eligible=False, heldout_verified=False),
        ],
        idx_path,
    )

    rc = main(["leaderboard", "--skip-audit", "--skip-verify", "--verdicts", str(idx_path)])
    assert rc == 0
    ranking_md = _ranking_section((tmp_path / "LEADERBOARD.md").read_text(encoding="utf-8"))
    assert "cli-verified (m1)" in ranking_md
    assert "cli-rejected" not in ranking_md


# --- agent names of outside submissions are what the submitter wrote: never merged into a row of our own runs ---

@pytest.mark.parametrize("name", ["claude", "gemini", "agy", "scripted", "outside-agent"])
def test_submission_never_merges_into_a_first_party_row(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(integrity, "provenance_complete", lambda run: True)
    ours = [replace(make_run(name, "cartpole_balance", True, 1, 5.0, f"run_{i}", "default"), heldout_mode="salted", score=1.0) for i in range(5)]
    _, alone = leaderboard.ranking_table(ours)
    _, rows = leaderboard.ranking_table(ours, verdicts=[_verdict("mallory", agent=name, model="default", solved=False, score=0.0)])
    by_agent = {r[1]: r for r in rows}
    assert set(by_agent) == {name, f"submitted: {name}"}
    assert by_agent[name] == alone[0]
    assert by_agent[f"submitted: {name}"][3] == "1"


def test_scope_note_does_not_name_a_submission_as_our_agent() -> None:
    note = leaderboard.board_scope_note([], [_verdict("mallory", agent="claude", model="default")])
    assert note.startswith("Board scope: submitted: claude only")


def test_submission_on_a_task_we_never_ran_adds_no_jobs_to_our_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(integrity, "provenance_complete", lambda run: True)
    local = [replace(make_run("ours", "cartpole_balance", True, 1, 5.0, f"r{i}", "m1"), heldout_mode="salted", score=1.0) for i in range(5)]
    other = _verdict("sub_new", run_id="r_new", agent="ext", task="arm_reach")
    _, rows = leaderboard.ranking_table(local, verdicts=[other])
    assert [(r[1], r[4], r[5]) for r in rows] == [("ours (m1)", "5 / 5", "5 / 5 (100%)"), ("submitted: ext (m1)", "1 / 10", "1 / 10 (10%)")]
