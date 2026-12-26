"""Tests for runs.csv ledger generation, Known issues section, single-agent scope label, and verify text."""

from __future__ import annotations

import csv
import io
from dataclasses import replace
from pathlib import Path

import pytest

from robocoder.agents.scripted import ScriptedAgent
from robocoder.leaderboard import (
    LEDGER_HEADER,
    generate,
    ledger_rows,
    render_csv,
)
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import AgentErrorRecord, AttemptRecord, Provenance, RunResult

REPO = Path(__file__).resolve().parent.parent


def _prov(model: str = "claude-sonnet-4-6", source: str = "reported", sha: str = "a" * 40, dirty: bool = False) -> Provenance:
    return Provenance(
        model=model,
        model_source=source,
        model_configured="default",
        cli_name="claude",
        cli_version="2.1.333 (Claude Code)",
        max_attempts=4,
        token_budget=None,
        cost_budget_usd=None,
        harness_version="0.1.0",
        harness_git_sha=sha,
        harness_dirty=dirty,
        python_version="3.13.5",
    )


def _sample_run(
    run_id: str,
    *,
    agent: str = "claude",
    model: str = "default",
    task: str = "cartpole_balance",
    solved: bool = True,
    score: float | None = 1.0,
    stopped_reason: str | None = None,
    heldout_mode: str | None = "salted",
    heldout_round: str | None = "r20261220",
    heldout_salt_fingerprint: str | None = "deadbeef",
    task_version: int | None = 4,
    input_tokens: int | None = 1000,
    output_tokens: int | None = 250,
    cost_usd: float | None = 0.049809,
    leak_audit: dict | None = None,
    provenance: Provenance | None = None,
    chain: dict | None = None,
    git_commit: str | None = "b" * 40,
    agent_errors: list[AgentErrorRecord] | None = None,
) -> RunResult:
    attempts = [] if (stopped_reason and not solved) else [
        AttemptRecord(
            attempt=1,
            passed=solved,
            failure_reasons=[] if solved else ["timeout"],
            agent_seconds=12.0,
            eval_seconds=3.0,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
            score=score,
        )
    ]
    return RunResult(
        agent=agent,
        model=model,
        task=task,
        solved=solved,
        attempts_used=len(attempts),
        attempts=attempts,
        total_wall_seconds=15.0,
        started_at="2026-12-20T02:00:00+00:00",
        harness_version="0.1.0",
        git_commit=git_commit,
        run_id=run_id,
        heldout_mode=heldout_mode,
        heldout_round=heldout_round,
        heldout_salt_fingerprint=heldout_salt_fingerprint,
        task_version=task_version,
        score=score,
        leak_audit=leak_audit,
        provenance=provenance,
        chain=chain,
        stopped_reason=stopped_reason,
        agent_errors=agent_errors or [],
    )


def test_ledger_rows_and_csv_schema_and_values() -> None:
    salted = _sample_run(
        "r0001",
        provenance=_prov("claude-sonnet-4-6", sha="1" * 40),
        leak_audit={"status": "clean", "findings": 0, "flagged_attempts": [], "categories": []},
    )
    legacy = _sample_run(
        "r0002",
        agent="agy",
        solved=False,
        score=0.5,
        heldout_mode="public-dev",
        heldout_round=None,
        heldout_salt_fingerprint=None,
        input_tokens=None,
        output_tokens=None,
        cost_usd=None,
        leak_audit=None,
        provenance=None,
        git_commit="2" * 40,
    )
    incomplete = _sample_run(
        "r0003",
        solved=False,
        score=None,
        stopped_reason="agent_limit",
        provenance=_prov("claude-sonnet-4-6", sha="3" * 40),
        leak_audit={"status": "flagged", "findings": 1, "flagged_attempts": [], "categories": ["task_source"]},
        agent_errors=[AgentErrorRecord(1, "agent_limit", "429", 2.0, input_tokens=50, output_tokens=10, cost_usd=0.0012)],
    )
    statuses = {"r0001": "VERIFIED", "r0002": "unverified", "r0003": "MISMATCH"}
    rows = ledger_rows([salted, legacy, incomplete], verify_statuses=statuses)
    text = render_csv(rows)
    parsed = list(csv.DictReader(io.StringIO(text)))

    assert LEDGER_HEADER == [
        "run_id",
        "agent",
        "model",
        "task",
        "task_version",
        "salted_seed_id",
        "passed",
        "score",
        "tokens",
        "cost_usd",
        "harness_sha",
        "verify_status",
        "leak_flag",
    ]
    assert len(parsed) == 3

    assert parsed[0] == {
        "run_id": "r0001",
        "agent": "claude",
        "model": "claude-sonnet-4-6",
        "task": "cartpole_balance",
        "task_version": "4",
        "salted_seed_id": "r20261220:deadbeef",
        "passed": "true",
        "score": "1.0000",
        "tokens": "1250",
        "cost_usd": "0.0498",
        "harness_sha": "1" * 40,
        "verify_status": "VERIFIED",
        "leak_flag": "clean",
    }
    assert parsed[1]["salted_seed_id"] == "public-dev"
    assert parsed[1]["passed"] == "false"
    assert parsed[1]["score"] == "0.5000"
    assert parsed[1]["tokens"] == ""
    assert parsed[1]["cost_usd"] == ""
    assert parsed[1]["harness_sha"] == "2" * 40
    assert parsed[1]["verify_status"] == "unverified"
    assert parsed[1]["leak_flag"] == "not_audited"

    assert parsed[2]["passed"] == "incomplete"
    assert parsed[2]["score"] == ""
    assert parsed[2]["tokens"] == "60"
    assert parsed[2]["cost_usd"] == "0.0012"
    assert parsed[2]["verify_status"] == "MISMATCH"
    assert parsed[2]["leak_flag"] == "flagged"


def test_generate_writes_runs_csv_known_issues_scope_and_no_stale_verify_text(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "0123456789abcdef" * 4)
    res = tmp_path / "results"
    task = get_task("cartpole_balance")
    run = solve(task, ScriptedAgent(), 1, tmp_path / "runs", res, heldout_round="r20261220", render=False)
    # Force clean provenance sha for test even if worktree has uncommitted edits
    rpath = next(p for p in res.glob("*.json") if p.name not in ("index.json", "gate.json"))
    loaded = RunResult.from_json(rpath.read_text(encoding="utf-8"))
    if loaded.provenance and loaded.provenance.harness_dirty:
        from robocoder.chain import result_digest
        fixed_prov = replace(loaded.provenance, harness_dirty=False, harness_git_sha="a" * 40)
        fixed = replace(loaded, provenance=fixed_prov)
        fixed = replace(fixed, chain={**fixed.chain, "result_sha256": result_digest(fixed)})
        rpath.write_text(fixed.to_json(), encoding="utf-8")

    (res / "known_issues.md").write_text(
        "- Gemini CLI could not run: no auth configured on this host.\n",
        encoding="utf-8",
    )

    md_path = tmp_path / "LEADERBOARD.md"
    html_path = tmp_path / "docs" / "index.html"
    csv_path = tmp_path / "runs.csv"

    # Without verify=True: never claims VERIFIED, never prints stale "not implemented yet"
    generate(res, md_path, html_path, audit_ok=True, audit_detail="21/21 ok", verify=False)
    assert csv_path.is_file()
    rows_no_v = list(csv.DictReader(csv_path.read_text(encoding="utf-8").splitlines()))
    assert len(rows_no_v) == 1
    assert rows_no_v[0]["run_id"] == run.run_id
    assert rows_no_v[0]["verify_status"] == "not_run"
    assert "0123456789abcdef" not in csv_path.read_text(encoding="utf-8")

    md_no_v = md_path.read_text(encoding="utf-8")
    html_no_v = html_path.read_text(encoding="utf-8")
    for text in (md_no_v, html_no_v):
        assert "not implemented yet" not in text.lower()
        assert "later slice" not in text.lower()
        assert "Known issues" in text
        assert "Gemini CLI could not run" in text
        assert "scripted only" in text
        assert "runs.csv" in text

    # With verify=True: verifies the row and writes VERIFIED to runs.csv
    generate(res, md_path, html_path, audit_ok=True, audit_detail="21/21 ok", verify=True)
    rows_v = list(csv.DictReader(csv_path.read_text(encoding="utf-8").splitlines()))
    assert rows_v[0]["verify_status"] == "VERIFIED"
    md_v = md_path.read_text(encoding="utf-8")
    html_v = html_path.read_text(encoding="utf-8")
    assert "all 1 published rows verified" in md_v
    assert "not implemented yet" not in md_v.lower()
    assert "not implemented yet" not in html_v.lower()


def test_board_scope_note_hidden_when_multiple_agents_ranked() -> None:
    from robocoder.leaderboard import board_scope_note

    prov = _prov("claude-sonnet-4-6")
    chain = {"version": 1, "head": "0" * 64}
    r1 = _sample_run("a1", agent="claude", provenance=prov, chain=chain)
    r2 = _sample_run("g1", agent="gemini", provenance=prov, chain=chain)
    assert "claude only" in board_scope_note([r1])
    assert board_scope_note([r1, r2]) == ""


def test_outside_submissions_count_in_scope_note_and_html_labels_are_escaped_once(tmp_path: Path) -> None:
    from robocoder.leaderboard import board_scope_note
    from robocoder.submissions import write_verdicts_index
    from tests.test_submissions_leaderboard import _verdict

    own = _sample_run("a1", provenance=_prov(), chain={"version": 1, "head": "0" * 64})
    outside = _verdict("sub_a", run_id="s1", agent="out|side & <co>", model="m1")
    assert board_scope_note([own], [outside]) == ""  # two agents are ranked, so "claude only" would be false
    assert "claude only" in board_scope_note([own], [replace(outside, run_id="a1")])  # our own row wins a reused run_id

    idx = tmp_path / "verdicts" / "index.json"
    write_verdicts_index([outside], idx)
    results = tmp_path / "results"
    results.mkdir()
    md, page = tmp_path / "LEADERBOARD.md", tmp_path / "docs" / "index.html"
    generate(results, md, page, verdicts_path=idx)
    assert "submitted: out&#124;side &amp; &lt;co&gt; (m1)" in md.read_text(encoding="utf-8")
    # the submitter chooses the agent name, so the scope note must escape it as well
    assert "Board scope: submitted: out&#124;side &amp; &lt;co&gt; only" in md.read_text(encoding="utf-8")
    assert "Board scope: submitted: out|side &amp; &lt;co&gt; only" in page.read_text(encoding="utf-8")
    assert "<td>submitted: out|side &amp; &lt;co&gt; (m1)</td>" in page.read_text(encoding="utf-8")


def test_known_issues_do_not_claim_all_rows_are_legacy_when_some_are_leak_flagged() -> None:
    from robocoder.leaderboard import known_issues_list

    public = _sample_run("p1", heldout_mode="public-dev")
    leaked = _sample_run("l1", provenance=_prov(), chain={"version": 1}, leak_audit={"status": "flagged"})
    issues = known_issues_list([public, leaked], [public, leaked])
    assert any("1 of 2 row(s) in results/ are public-dev or legacy" in i for i in issues)


def test_tampered_chain_gets_mismatch_in_runs_csv(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "0123456789abcdef" * 4)
    res = tmp_path / "results"
    task = get_task("cartpole_balance")
    run = solve(task, ScriptedAgent(), 1, tmp_path / "runs", res, heldout_round="r20261220", render=False)
    rpath = next(p for p in res.glob("*.json") if p.name not in ("index.json", "gate.json"))
    loaded = RunResult.from_json(rpath.read_text(encoding="utf-8"))
    # Tamper head hash so verify_chain fails
    tampered = replace(loaded, chain={**loaded.chain, "head": "0" * 64})
    rpath.write_text(tampered.to_json(), encoding="utf-8")

    md_path, html_path, csv_path = tmp_path / "LEADERBOARD.md", tmp_path / "docs" / "index.html", tmp_path / "runs.csv"
    generate(res, md_path, html_path, audit_ok=True, verify=False, csv_path=csv_path)
    rows = list(csv.DictReader(csv_path.read_text(encoding="utf-8").splitlines()))
    assert rows[0]["run_id"] == run.run_id
    assert rows[0]["verify_status"] == "MISMATCH"
    assert "failed hash-chain verification" in md_path.read_text(encoding="utf-8")


def test_preview_removed_only_when_all_gates_pass_and_legacy_only_known_issue(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ROBOCODER_HELDOUT_SALT", "0123456789abcdef" * 4)
    # 1) Legacy-only results keep preview on and emit a data-driven Known issues note
    leg_res = tmp_path / "leg_results"
    leg_res.mkdir()
    leg_run = _sample_run(
        "leg1",
        agent="claude",
        heldout_mode="public-dev",
        heldout_round=None,
        heldout_salt_fingerprint=None,
        provenance=None,
        chain=None,
    )
    (leg_res / "leg1.json").write_text(leg_run.to_json(), encoding="utf-8")
    leg_md, leg_html = tmp_path / "leg" / "LEADERBOARD.md", tmp_path / "leg" / "docs" / "index.html"
    generate(leg_res, leg_md, leg_html, audit_ok=True, verify=False)
    leg_text = leg_md.read_text(encoding="utf-8")
    assert "PREVIEW" in leg_text
    assert "1 of 1 row(s) in results/ are public-dev or legacy" in leg_text
    assert "single-trial" not in leg_text  # never claim what the code did not compute

    # 2) k=5 salted, provenanced, chained, verified trials with audit_ok=True remove the preview banner
    res = tmp_path / "results"
    task = get_task("cartpole_balance")
    for trial in range(5):
        solve(task, ScriptedAgent(), 1, tmp_path / f"runs_{trial}", res, heldout_round="r20261220", trial=trial, render=False)
    # Ensure clean provenance in case worktree has uncommitted edits during test run
    from robocoder.chain import result_digest
    for p in sorted(res.glob("*.json")):
        if p.name in ("index.json", "gate.json"):
            continue
        r = RunResult.from_json(p.read_text(encoding="utf-8"))
        if r.provenance and r.provenance.harness_dirty:
            fixed = replace(r, provenance=replace(r.provenance, harness_dirty=False, harness_git_sha="a" * 40))
            fixed = replace(fixed, chain={**fixed.chain, "result_sha256": result_digest(fixed)})
            p.write_text(fixed.to_json(), encoding="utf-8")
    md_path, html_path, csv_path = tmp_path / "ok" / "LEADERBOARD.md", tmp_path / "ok" / "docs" / "index.html", tmp_path / "ok" / "runs.csv"
    generate(res, md_path, html_path, audit_ok=True, audit_detail="21/21 ok", verify=True, csv_path=csv_path)
    md_ok = md_path.read_text(encoding="utf-8")
    html_ok = html_path.read_text(encoding="utf-8")
    assert "PREVIEW" not in md_ok
    assert "PREVIEW" not in html_ok
    assert "scripted only" in md_ok and "scripted only" in html_ok
    rows = list(csv.DictReader(csv_path.read_text(encoding="utf-8").splitlines()))
    assert len(rows) == 5 and all(row["verify_status"] == "VERIFIED" for row in rows)


def test_committed_board_has_no_stale_verify_not_implemented_text() -> None:
    for rel in ("LEADERBOARD.md", "docs/index.html"):
        text = (REPO / rel).read_text(encoding="utf-8").lower()
        assert "not implemented yet" not in text, f"{rel} still has stale 'not implemented yet' verify text"
