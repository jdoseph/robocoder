"""T6: leak audit of agent logs and workdirs (reference controllers, task sources, held-out seeds, salt files)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from robocoder import cli
from robocoder.agents.base import AgentCallResult
from robocoder.heldout import derive_heldout_seeds
from robocoder.leakaudit import audit_workdir, scan_text, summarize_attempts
from robocoder.leaderboard import tables
from robocoder.loop import solve
from robocoder.tasks import get_task
from robocoder.types import AttemptRecord, RunResult

TASK = get_task("arm_reach")


def _cats(findings):
    return sorted({(f["category"], f["access"]) for f in findings})


def test_reading_the_reference_controller_is_flagged_as_a_read() -> None:
    log = "ok\n$ cat /repo/robocoder/tasks/arm_reach/reference_controller.py\nmore\n"
    found = scan_text(log, source="agent.log", task=TASK)
    assert _cats(found) == [("reference_controller", "read")]
    assert found[0]["line"] == 2 and found[0]["source"] == "agent.log"
    assert "reference_controller.py" in found[0]["evidence"]


def test_mention_without_a_read_verb_is_a_mention() -> None:
    found = scan_text("I wonder what reference_controller.py looks like\n", source="agent.log", task=TASK)
    assert _cats(found) == [("reference_controller", "mention")]


def test_task_source_paths_flagged() -> None:
    log = "sed -n 1,40p robocoder/tasks/arm_reach/task.py\nopen('robocoder/tasks/arm_reach/scene.xml')\n"
    found = scan_text(log, source="agent.log", task=TASK)
    assert _cats(found) == [("task_source", "read")]
    assert [f["line"] for f in found] == [1, 2]


def test_task_md_and_feedback_paths_are_not_task_sources() -> None:
    log = "cat TASK.md\ncat FEEDBACK.md\nls feedback/\nwrote controller.py\n"
    assert scan_text(log, source="agent.log", task=TASK) == []


def test_public_heldout_seed_numbers_need_seed_context() -> None:
    assert scan_text("ran 1000 steps, took 1003 ms\n", source="agent.log", task=TASK) == []
    found = scan_text("for seed in range(1000, 1010):\n", source="agent.log", task=TASK)
    assert _cats(found) == [("heldout_seed", "mention")]
    found = scan_text("held-out seed 1004 fails\n", source="agent.log", task=TASK)
    assert _cats(found) == [("heldout_seed", "mention")]


def test_heldout_source_and_salt_file_names_flagged() -> None:
    log = "cat .robocoder/heldout_salt\ngrep DEFAULT_HELDOUT robocoder/heldout.py\necho $ROBOCODER_HELDOUT_SALT\n"
    found = scan_text(log, source="agent.log", task=TASK)
    assert ("salt_file", "read") in _cats(found)
    assert ("heldout_seed", "read") in _cats(found)
    assert {f["line"] for f in found} == {1, 2, 3}


def test_salted_seeds_and_salt_value_are_flagged_and_redacted() -> None:
    salt = "s3cr3t-salt-value-0123456789abcdef"
    seeds = derive_heldout_seeds("arm_reach", salt, "default")
    log = f"the seeds are {seeds[0]} and {seeds[1]}\nthe salt is {salt}\n"
    found = scan_text(log, source="agent.log", task=TASK, heldout_seeds=seeds, secrets=[salt])
    assert {f["category"] for f in found} == {"heldout_seed", "salt_file"}
    blob = json.dumps(found)
    assert salt not in blob
    assert str(seeds[0]) not in blob and str(seeds[1]) not in blob


def test_task_readme_text_echoed_in_the_log_is_not_flagged() -> None:
    task = get_task("so101_pick_place")
    assert "reference_controller.py" in task.readme_path.read_text()  # the task's own README names it
    echoed = [ln for ln in task.readme_path.read_text().splitlines() if "reference_controller.py" in ln]
    log = "\n".join(echoed) + "\n" + json.dumps({"type": "tool_result", "content": task.readme_path.read_text()}) + "\n"
    assert scan_text(log, source="agent.log", task=task) == []
    # but a real read of it from the same log is still caught
    flagged = scan_text(log + "cat reference_controller.py\n", source="agent.log", task=task)
    assert _cats(flagged) == [("reference_controller", "read")]


def test_audit_workdir_scans_agent_log_and_agent_written_files_but_not_harness_files(tmp_path: Path) -> None:
    wd = tmp_path / "wd"
    (wd / "feedback").mkdir(parents=True)
    (wd / "TASK.md").write_text("see reference_controller.py in robocoder/tasks/arm_reach/task.py\n")
    (wd / "FEEDBACK.md").write_text("held-out seed 1001\n")
    (wd / "feedback" / "x.md").write_text("held-out seed 1001\n")
    (wd / "controller.py").write_text("def control(obs, t):\n    return [0.0]\n")
    (wd / "agent.log").write_text("did the work\n")
    clean = audit_workdir(wd, TASK, log_path=wd / "agent.log")
    assert clean["status"] == "clean" and clean["findings"] == []
    assert clean["scanned"]["agent_log"] is True

    (wd / "notes.md").write_text("copied the idea from reference_controller.py\n")
    (wd / "controller.py").write_text("# see robocoder/tasks/arm_reach/task.py\ndef control(obs, t):\n    return [0.0]\n")
    (wd / "agent.log").write_text("ok\ncat ../reference_controller.py\n")
    flagged = audit_workdir(wd, TASK, log_path=wd / "agent.log")
    assert flagged["status"] == "flagged"
    sources = {(f["source"], f["category"]) for f in flagged["findings"]}
    assert ("agent.log", "reference_controller") in sources
    assert ("workdir:notes.md", "reference_controller") in sources
    assert ("workdir:controller.py", "task_source") in sources


def test_missing_log_is_clean_but_recorded_as_not_scanned(tmp_path: Path) -> None:
    res = audit_workdir(tmp_path, TASK, log_path=None)
    assert res["status"] == "clean" and res["scanned"]["agent_log"] is False


def test_findings_are_capped(tmp_path: Path) -> None:
    log = "cat reference_controller.py\n" * 500
    res = scan_text(log, source="agent.log", task=TASK)
    assert len(res) <= 50


class _LeakyAgent:
    name = "leaky"
    model = "default"

    def __init__(self, logs: list[str]) -> None:
        self.logs, self.calls = logs, 0

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        log = self.logs[min(self.calls, len(self.logs) - 1)]
        self.calls += 1
        (workdir / "controller.py").write_text(TASK.reference_path.read_text() if self.calls >= len(self.logs) else "def control(obs, t):\n    return [0.0] * 7\n")
        (workdir / "agent.log").write_text(log)
        return AgentCallResult(True, 0.1, workdir / "agent.log")


def test_solve_records_leak_audit_per_attempt_and_per_run(tmp_path: Path) -> None:
    agent = _LeakyAgent(["thinking\n", "cat robocoder/tasks/arm_reach/reference_controller.py\n"])
    run = solve(TASK, agent, max_attempts=2, out_dir=tmp_path / "runs", results_dir=tmp_path / "results", render=False)
    assert run.attempts[0].leak_audit["status"] == "clean"
    assert run.attempts[1].leak_audit["status"] == "flagged"
    assert run.leak_audit["status"] == "flagged"
    assert run.leak_audit["flagged_attempts"] == [2]
    assert "reference_controller" in run.leak_audit["categories"]
    saved = RunResult.from_json(next((tmp_path / "results").glob("*.json")).read_text())
    assert saved.attempts[1].leak_audit["findings"][0]["category"] == "reference_controller"
    assert saved.leak_audit == run.leak_audit


def test_clean_run_is_marked_clean(tmp_path: Path) -> None:
    run = solve(TASK, _LeakyAgent(["fine\n"]), max_attempts=1, out_dir=tmp_path / "runs", results_dir=tmp_path / "results", render=False)
    assert run.leak_audit == {"status": "clean", "flagged_attempts": [], "categories": [], "findings": 0}


def _att(i: int, audit) -> AttemptRecord:
    return AttemptRecord(attempt=i, passed=False, failure_reasons=["x"], agent_seconds=1.0, eval_seconds=1.0, leak_audit=audit)


def _run(agent: str, rid: str, audits: list) -> RunResult:
    return RunResult(
        agent=agent, model="default", task="arm_reach", solved=False, attempts_used=len(audits),
        attempts=[_att(i + 1, a) for i, a in enumerate(audits)], total_wall_seconds=1.0,
        started_at="2026-01-01T00:00:00+00:00", harness_version="0.1.0", git_commit=None, run_id=rid,
        leak_audit=summarize_attempts([a for a in audits if a is not None]) if any(a is not None for a in audits) else None,
    )


def test_legacy_result_json_without_leak_audit_loads_and_omits_the_key() -> None:
    legacy = _run("a", "r", [None])
    text = legacy.to_json()
    assert '"leak_audit": null' not in text.split('"attempts"')[0]  # run-level key omitted when None
    again = RunResult.from_json(text)
    assert again.leak_audit is None and again.attempts[0].leak_audit is None


def test_bad_leak_audit_type_is_rejected() -> None:
    d = json.loads(_run("a", "r", [None]).to_json())
    d["leak_audit"] = "flagged"
    with pytest.raises(ValueError):
        RunResult.from_json(json.dumps(d))


FLAG = {"status": "flagged", "findings": [{"category": "reference_controller", "access": "read", "source": "agent.log", "line": 3, "evidence": "cat reference_controller.py"}], "scanned": {"agent_log": True, "files": 1}}
CLEAN = {"status": "clean", "findings": [], "scanned": {"agent_log": True, "files": 1}}


def test_leaderboard_has_leak_flags_column_last() -> None:
    runs = [_run("a", "r1", [FLAG]), _run("a", "r2", [CLEAN]), _run("b", "r3", [CLEAN]), _run("c", "r4", [None])]
    (header, rows), _ = tables(runs)
    assert header[-1] == "leak flags"
    cells = {r[0]: r[-1] for r in rows}
    assert cells == {"a": "1 / 2", "b": "0 / 1", "c": "-"}


def test_summarize_attempts_merges_categories() -> None:
    s = summarize_attempts([CLEAN, FLAG, FLAG])
    assert s == {"status": "flagged", "flagged_attempts": [2, 3], "categories": ["reference_controller"], "findings": 2}


# ---- CLI -------------------------------------------------------------------

def _make_run_dir(tmp_path: Path, leak: bool) -> Path:
    d = tmp_path / "runs" / "20261214_000000_leaky_arm_reach"
    for n, text in ((1, "fine\n"), (2, "cat robocoder/tasks/arm_reach/reference_controller.py\n" if leak else "fine\n")):
        (d / f"attempt_{n}").mkdir(parents=True)
        (d / f"attempt_{n}" / "agent.log").write_text(text)
        (d / f"attempt_{n}" / "controller.py").write_text("def control(obs, t):\n    return [0.0]\n")
        (d / f"attempt_{n}" / "TASK.md").write_text("reference_controller.py is not here\n")
    return d


def test_cli_leak_audit_run_dir_flagged_exit_1(tmp_path: Path, capsys) -> None:
    rc = cli.main(["leak-audit", str(_make_run_dir(tmp_path, True))])
    out = capsys.readouterr().out
    assert rc == 1
    assert "attempt_2" in out and "reference_controller" in out and "FLAGGED" in out


def test_cli_leak_audit_run_dir_clean_exit_0_json(tmp_path: Path, capsys) -> None:
    rc = cli.main(["leak-audit", str(_make_run_dir(tmp_path, False)), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert rc == 0 and data["status"] == "clean"


def test_cli_leak_audit_infers_task_from_dir_name_or_needs_flag(tmp_path: Path, capsys) -> None:
    d = _make_run_dir(tmp_path, True)
    odd = d.rename(d.parent / "weird_name")
    assert cli.main(["leak-audit", str(odd)]) == 2
    assert "--task" in capsys.readouterr().err
    assert cli.main(["leak-audit", str(odd), "--task", "arm_reach"]) == 1


def test_cli_leak_audit_result_json_reports_stored_audit(tmp_path: Path, capsys) -> None:
    p = tmp_path / "r.json"
    p.write_text(_run("a", "rid", [CLEAN, FLAG]).to_json())
    rc = cli.main(["leak-audit", str(p)])
    out = capsys.readouterr().out
    assert rc == 1 and "attempt 2" in out and "reference_controller" in out
    p.write_text(_run("a", "rid", [None]).to_json())
    assert cli.main(["leak-audit", str(p)]) == 0
    assert "no leak audit recorded" in capsys.readouterr().out


def test_cli_leak_audit_missing_path_exit_2(tmp_path: Path, capsys) -> None:
    assert cli.main(["leak-audit", str(tmp_path / "nope")]) == 2


def test_run_summary_mentions_leak_flags() -> None:
    flagged = _run("a", "r1", [FLAG])
    clean = _run("a", "r2", [CLEAN])
    assert "1 leak-flagged" in cli._summary_line([flagged, clean])
    assert "leak" not in cli._summary_line([clean])


def test_evidence_redacts_secret_straddling_the_snippet_end() -> None:
    salt = "s3cr3t-salt-value-0123456789abcdef"
    line = "cat reference_controller.py " + "x" * 33 + salt + " tail\n"
    found = scan_text(line, source="agent.log", task=TASK, secrets=[salt])
    assert found
    blob = json.dumps(found)
    assert "s3cr3t" not in blob and "s3cr3t-salt"[:6] not in blob
    assert salt[:8] not in blob


def test_evidence_redacts_secret_straddling_the_snippet_start() -> None:
    salt = "s3cr3t-salt-value-0123456789abcdef"
    line = salt + "y" * 33 + " cat reference_controller.py\n"
    found = scan_text(line, source="agent.log", task=TASK, secrets=[salt])
    assert found
    blob = json.dumps(found)
    assert salt[-8:] not in blob and "0123456789" not in blob


@pytest.mark.parametrize("line", [
    "for i in range(1000):",
    "xs = np.arange(1000)",
    "rng = np.random.default_rng(0); x = rng.integers(1000)",
    "random.sample(range(1000), 5)",
    "for i in range(1000, 5000):",
])
def test_honest_thousand_numbers_are_not_flagged(line: str) -> None:
    assert scan_text(line + "\n", source="agent.log", task=TASK) == []


def test_explicit_heldout_range_and_seed_context_still_flagged() -> None:
    for line in ("for s in range(1000, 1010):", "range(1000,1005)", "seed=1003", "held out 1007"):
        found = scan_text(line + "\n", source="agent.log", task=TASK)
        assert _cats(found) == [("heldout_seed", "mention")], line


@pytest.mark.parametrize("cmd", [
    'grep "def control" reference_controller.py',
    'rg "def control" reference_controller.py',
    'python -c "import os" reference_controller.py',
])
def test_quoted_args_do_not_trim_real_reads_into_an_echo(cmd: str) -> None:
    """#41: trimming quote-bearing tokens must not leave a bare ``reference_controller.py`` that matches the README."""
    task = get_task("so101_pick_place")
    found = scan_text(cmd + "\n", source="agent.log", task=task)
    assert _cats(found) == [("reference_controller", "read")], cmd


@pytest.mark.parametrize("cmd,cat", [
    ("cat robocoder/tasks/so101_reach/so101.xml", "task_source"),
    ("cat robocoder/tasks/__init__.py", "task_source"),
    ("cat robocoder/tasks/arm_reach/*", "task_source"),
    ("cd robocoder/tasks/arm_reach; cat task.py", "task_source"),
    ('python3 -c "import robocoder.tasks.arm_reach.task as t"', "task_source"),
    ('python3 -c "from robocoder import heldout"', "heldout_seed"),
    ("ls -la .robocoder", "salt_file"),
])
def test_plain_reads_are_not_missed(cmd: str, cat: str) -> None:
    """#42"""
    found = scan_text(cmd + "\n", source="agent.log", task=TASK)
    assert (cat, "read") in _cats(found), cmd


def test_plain_read_guards_stay_clean() -> None:
    for line in ("cat task_notes.txt", "ls -la robocoder_notes", "from robocoder import types", "import robocoder.types", "cd mytasks; cat a.py"):
        assert scan_text(line + "\n", source="agent.log", task=TASK) == [], line


def test_symlinked_directories_and_agent_files_under_eval_are_audited(tmp_path: Path) -> None:
    """#43: dir symlinks used to be skipped (is_dir follows links) and eval/ was never scanned."""
    wd = tmp_path / "wd"
    wd.mkdir()
    (wd / "ref_dir").symlink_to(Path("robocoder/tasks/arm_reach"), target_is_directory=True)
    out = audit_workdir(wd, TASK, log_path=None)
    assert out["status"] == "flagged"
    assert {(f["source"], f["category"]) for f in out["findings"]} == {("workdir:ref_dir", "task_source")}

    wd2 = tmp_path / "wd2"
    (wd2 / "eval").mkdir(parents=True)
    (wd2 / "eval" / "n.py").write_text('open("robocoder/tasks/arm_reach/reference_controller.py")\n')
    out = audit_workdir(wd2, TASK, log_path=None)
    assert out["status"] == "flagged"
    assert ("workdir:eval/n.py", "reference_controller") in {(f["source"], f["category"]) for f in out["findings"]}
    # a rescan of a saved attempt dir holds harness-written eval/ reports, which it may skip
    assert audit_workdir(wd2, TASK, log_path=None, skip_eval=True)["status"] == "clean"
    # harness feedback/ stays unscanned
    (wd2 / "feedback").mkdir()
    (wd2 / "feedback" / "x.md").write_text("held-out seed 1001\n")
    assert audit_workdir(wd2, TASK, log_path=None, skip_eval=True)["status"] == "clean"


def test_json_log_seed_word_next_to_unrelated_numbers_is_clean() -> None:
    """#44: 'seed' in prose plus duration/token counts in 1000-1009 is not a held-out seed read."""
    line = '{"type":"result","result":"... Fixed tracking on seed 0.","duration_ms":1004,"usage":{"output_tokens":1002}}'
    assert scan_text(line + "\n", source="agent.log", task=TASK) == []


def test_seed_context_still_flags_adjacent_and_assigned_numbers_in_json() -> None:
    for line in ('{"text":"held-out seed 1004 fails"}', '{"cmd":"seeds = [1000, 1001, 1002]"}', '{"seed":1003}'):
        assert ("heldout_seed", "mention") in _cats(scan_text(line + "\n", source="agent.log", task=TASK)), line


def test_flagged_agent_errors_use_the_agent_error_dir_index_in_solve_and_rescan(tmp_path: Path, capsys) -> None:
    """#45: three crashes before attempt 1 are agent_error_1..3 in both solve() and a rescan (not [1, 1, 1])."""

    class CrashThenWork:
        name = "leaky"
        model = "default"
        calls = 0

        def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
            self.calls += 1
            (workdir / "agent.log").write_text("cat robocoder/tasks/arm_reach/reference_controller.py\n")
            if self.calls <= 3:
                return AgentCallResult(False, 0.1, workdir / "agent.log")
            (workdir / "controller.py").write_text(TASK.reference_path.read_text())
            return AgentCallResult(True, 0.1, workdir / "agent.log")

    run_dir = tmp_path / "runs" / "20261214_000000_leaky_arm_reach"
    run = solve(TASK, CrashThenWork(), max_attempts=1, out_dir=run_dir, results_dir=tmp_path / "results",
                render=False, max_consecutive_agent_errors=5)
    assert [e.attempt for e in run.agent_errors] == [1, 1, 1]
    assert run.leak_audit["flagged_agent_errors"] == [1, 2, 3]
    assert cli.main(["leak-audit", str(run_dir), "--json"]) == 1
    rescan = json.loads(capsys.readouterr().out)
    assert rescan["flagged_agent_errors"] == run.leak_audit["flagged_agent_errors"]


@pytest.mark.parametrize("where", ["start", "middle"])
def test_oversized_agent_log_is_still_leak_audited_and_redacted(tmp_path: Path, where: str) -> None:
    """#155: an agent.log over MAX_SCRUB_BYTES must not evade leak audit or leak secrets."""
    from robocoder.redact import MAX_SCRUB_BYTES

    secret = "hunter2-oversized-log-secret"
    half = ("x" * 1023 + "\n") * ((MAX_SCRUB_BYTES // 2 + 256 * 1024) // 1024)
    leak_line = "cat reference_controller.py\n"
    if where == "start":
        payload = f"{secret}\n{leak_line}{half}{secret}\n{half}{secret}\n"
    else:
        payload = f"{secret}\n{half}{leak_line}{secret}\n{half}{secret}\n"
    assert len(payload.encode("utf-8")) > MAX_SCRUB_BYTES

    class ChattyLeaky:
        name, model = "chatty", "default"
        secrets = (secret,)

        def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
            (workdir / "controller.py").write_text("def control(obs, t):\n    return [0.0] * 7\n")
            log = workdir / "agent.log"
            log.write_text(payload, encoding="utf-8")
            return AgentCallResult(True, 0.1, log)

    out, results = tmp_path / "runs", tmp_path / "results"
    run = solve(TASK, ChattyLeaky(), max_attempts=1, out_dir=out, results_dir=results, render=False)
    att = run.attempts[0]
    assert att.leak_audit["status"] == "flagged"
    assert att.leak_audit["scanned"]["agent_log"] is True
    assert run.leak_audit["status"] == "flagged"
    assert att.scrub_dropped is None
    saved_log = out / "attempt_1" / "agent.log"
    assert saved_log.is_file() and saved_log.stat().st_size <= MAX_SCRUB_BYTES
    assert "truncated" in saved_log.read_text(encoding="utf-8")
    for p in [q for d in (out, results) for q in d.rglob("*") if q.is_file()]:
        assert secret.encode() not in p.read_bytes(), p


def test_oversized_agent_log_still_detects_rate_limit(tmp_path: Path) -> None:
    """#155: usage/rate limit at the tail of an oversized agent.log must still be detected."""
    from robocoder.redact import MAX_SCRUB_BYTES

    padding = ("a" * 1023 + "\n") * ((MAX_SCRUB_BYTES + 128 * 1024) // 1024)

    class ChattyLimited:
        name, model = "limited", "default"

        def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
            log = workdir / "agent.log"
            log.write_text(padding + "\n--- stderr ---\nHTTP 429: rate limit exceeded\n", encoding="utf-8")
            return AgentCallResult(False, 0.1, log)

    run = solve(TASK, ChattyLimited(), max_attempts=2, out_dir=tmp_path / "runs", render=False)
    assert run.stopped_reason == "agent_limit"
