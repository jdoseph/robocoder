from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from robocoder.agents import ScriptedAgent
from robocoder.cli import main as cli_main
from robocoder.episode import evaluate
from robocoder.heldout import SALT_ENV_VAR, overfit_arm_reach_source, salt_fingerprint
from robocoder.leaderboard import generate as generate_leaderboard, stale_runs_count
from robocoder.loop import save_result, solve
from robocoder.tasks import TASKS, get_task
from robocoder.taskversion import task_fingerprint, task_hash
from robocoder.types import AttemptRecord, EpisodeReport, RunResult


def _make_run(
    *,
    task: str = "cartpole_balance",
    agent: str = "claude",
    model: str = "default",
    solved: bool = True,
    attempts_used: int = 1,
    controller_code: str = "",
    run_id: str = "r0000001",
    stopped_reason: str | None = None,
    heldout_passed: bool | None = True,
    heldout_pass_rate: float | None = 1.0,
    heldout_mode: str | None = "public-dev",
    heldout_round: str | None = None,
    heldout_salt_fingerprint: str | None = None,
    task_version: int | None = None,
    task_hash_val: str | None = None,
) -> RunResult:
    attempts = [
        AttemptRecord(
            attempt=i + 1,
            passed=solved and i + 1 == attempts_used,
            failure_reasons=[] if (solved and i + 1 == attempts_used) else ["timeout"],
            agent_seconds=1.0,
            eval_seconds=1.0,
            message="all seeds passed" if (solved and i + 1 == attempts_used) else "failed",
            controller_code=controller_code if i + 1 == attempts_used else "",
            heldout_passed=heldout_passed if i + 1 == attempts_used else None,
            heldout_pass_rate=heldout_pass_rate if i + 1 == attempts_used else None,
        )
        for i in range(attempts_used)
    ]
    return RunResult(
        agent=agent,
        model=model,
        task=task,
        solved=solved,
        attempts_used=attempts_used,
        attempts=attempts,
        total_wall_seconds=5.0,
        started_at="2026-12-13T00:00:00+00:00",
        harness_version="0.1.0",
        git_commit="old1234",
        run_id=run_id,
        heldout_passed=heldout_passed,
        heldout_pass_rate=heldout_pass_rate,
        stopped_reason=stopped_reason,
        heldout_mode=heldout_mode,
        heldout_round=heldout_round,
        heldout_salt_fingerprint=heldout_salt_fingerprint,
        task_version=task_version,
        task_hash=task_hash_val,
    )


def _cartpole_mid_violation_code() -> str:
    """Keeps the pole up for 5 s then violates angle limit mid-episode (similar to test_cartpole_hold_then_leave_fails)."""
    task = get_task("cartpole_balance")
    return (
        task.reference_path.read_text()
        + "\n_ref = control\n"
        + "def control(obs, t):\n"
        + "    if t >= 5.0:\n"
        + "        return [10.0]\n"
        + "    return _ref(obs, t)\n"
    )


# ---------------------------------------------------------------------------
# 1. Task versions per task
# ---------------------------------------------------------------------------


def test_task_versions_are_explicitly_set() -> None:
    expected = {
        "cartpole_balance": 4,
        "pick_place": 4,
        "biped_balance": 4,
        "arm_reach": 3,
        "so101_reach": 4,
        "so101_pick_place": 4,
        "so101_stack": 1,
        "so101_stack_three": 1,
        "so101_insert": 1,
        "so101_drawer": 1,
        "block_push": 3,
        # ladder tasks, first release
        "cartpole_swingup": 2,
        "block_push_wall": 2,
        "acrobot_swingup": 1,
    }
    assert set(TASKS) == set(expected)
    for name, ver in expected.items():
        assert get_task(name).version == ver


# ---------------------------------------------------------------------------
# 2. Task content hash determinism and sensitivity
# ---------------------------------------------------------------------------


def test_task_hash_is_deterministic_and_sensitive_only_to_grading_files(tmp_path: Path) -> None:
    orig = get_task("cartpole_balance")
    h1 = task_hash(orig)
    h2 = task_hash(orig)
    assert h1 == h2
    assert len(h1) == 64 and all(c in "0123456789abcdef" for c in h1)
    assert task_fingerprint(orig) == {"task_version": orig.version, "task_hash": h1}

    # Copy task directory to tmp_path and build a TaskSpec pointing to the copy
    copy_dir = tmp_path / "cartpole_balance"
    shutil.copytree(orig.xml_path.parent, copy_dir)
    copied_task = replace(
        orig,
        xml_path=copy_dir / "scene.xml",
        readme_path=copy_dir / "README.md",
        reference_path=copy_dir / "reference_controller.py",
    )
    assert task_hash(copied_task) == h1

    # Editing reference_controller.py must NOT change task_hash
    ref_file = copy_dir / "reference_controller.py"
    ref_file.write_text(ref_file.read_text() + "\n# harmless reference edit\n")
    assert task_hash(copied_task) == h1

    # Adding/modifying __pycache__ files or *.pyc must NOT change task_hash
    pycache = copy_dir / "__pycache__"
    pycache.mkdir(exist_ok=True)
    (pycache / "extra.pyc").write_bytes(b"\x00\x01\x02\x03")
    (copy_dir / "stray.pyc").write_bytes(b"\x04\x05")
    assert task_hash(copied_task) == h1

    # Adding a new helper module or nested asset MUST change task_hash
    helper_file = copy_dir / "helper.py"
    helper_file.write_text("VALUE = 1\n")
    h_helper = task_hash(copied_task)
    assert h_helper != h1
    helper_file.unlink()
    assert task_hash(copied_task) == h1

    mesh_dir = copy_dir / "assets"
    mesh_dir.mkdir()
    mesh_file = mesh_dir / "cart.stl"
    mesh_file.write_bytes(b"solid cart\nendsolid cart\n")
    h_mesh = task_hash(copied_task)
    assert h_mesh != h1
    mesh_file.unlink()
    mesh_dir.rmdir()
    assert task_hash(copied_task) == h1

    # Length-prefixing check: digest matches sorted (name + NUL + 8-byte BE len + content)
    import hashlib

    expected_digest = hashlib.sha256()
    for fname in ("README.md", "randomize.toml", "scene.xml", "task.py"):
        data = (copy_dir / fname).read_bytes()
        expected_digest.update(fname.encode("utf-8"))
        expected_digest.update(b"\x00")
        expected_digest.update(len(data).to_bytes(8, "big"))
        expected_digest.update(data)
    assert task_hash(copied_task) == expected_digest.hexdigest()

    # Changing a single byte in task.py, scene.xml, or README.md MUST change task_hash
    for fname in ("task.py", "scene.xml", "README.md"):
        target = copy_dir / fname
        original_bytes = target.read_bytes()
        try:
            target.write_bytes(original_bytes + b" ")
            assert task_hash(copied_task) != h1, f"editing {fname} did not change task_hash"
        finally:
            target.write_bytes(original_bytes)
            assert task_hash(copied_task) == h1


# ---------------------------------------------------------------------------
# 3. Storing task_version / task_hash in solve() and evaluate() + JSON compat
# ---------------------------------------------------------------------------


def test_solve_and_evaluate_store_task_version_and_hash(tmp_path: Path) -> None:
    task = get_task("cartpole_balance")
    expected_hash = task_hash(task)

    report = evaluate(task, task.reference_path, [0], tmp_path / "eval_out", render=False)
    assert report.task_version == 4
    assert report.task_hash == expected_hash
    loaded_report = EpisodeReport.from_json((tmp_path / "eval_out" / "report.json").read_text())
    assert loaded_report.task_version == 4
    assert loaded_report.task_hash == expected_hash

    results_dir = tmp_path / "results"
    run = solve(task, ScriptedAgent(), 1, tmp_path / "runs", results_dir, render=False)
    assert run.task_version == 4
    assert run.task_hash == expected_hash
    assert run.regrades == []

    [saved_json] = list(results_dir.glob("*.json"))
    reloaded = RunResult.from_json(saved_json.read_text())
    assert reloaded.task_version == 4
    assert reloaded.task_hash == expected_hash
    assert reloaded.regrades == []


def test_old_json_without_task_version_hash_or_regrades_loads_and_validates_types() -> None:
    old_run = {
        "agent": "claude",
        "model": "default",
        "task": "cartpole_balance",
        "solved": True,
        "attempts_used": 1,
        "attempts": [
            {
                "attempt": 1,
                "passed": True,
                "failure_reasons": [],
                "agent_seconds": 1.0,
                "eval_seconds": 1.0,
            }
        ],
        "total_wall_seconds": 2.0,
        "started_at": "2026-01-01T00:00:00+00:00",
        "harness_version": "0.1.0",
        "git_commit": None,
        "run_id": "legacy01",
    }
    loaded = RunResult.from_json(json.dumps(old_run))
    assert loaded.task_version is None
    assert loaded.task_hash is None
    assert loaded.regrades == []

    old_report = {
        "task": "cartpole_balance",
        "controller_sha256": "ab" * 32,
        "passed": True,
        "seeds": [],
        "wall_seconds": 1.0,
        "isolation": "audit_hook",
    }
    loaded_rep = EpisodeReport.from_json(json.dumps(old_report))
    assert loaded_rep.task_version is None
    assert loaded_rep.task_hash is None

    # Invalid types rejected in RunResult.from_json
    for bad_patch in (
        {"task_version": "2"},
        {"task_version": True},
        {"task_hash": 12345},
        {"regrades": "not-a-list"},
        {"regrades": ["not-a-dict"]},
    ):
        with pytest.raises(ValueError):
            RunResult.from_json(json.dumps({**old_run, **bad_patch}))


# ---------------------------------------------------------------------------
# 4. `robocoder regrade` CLI behavior
# ---------------------------------------------------------------------------


def test_regrade_flips_exploit_keeps_reference_and_records_audit_trail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    results_dir = tmp_path / "results"
    task = get_task("cartpole_balance")
    current_hash = task_hash(task)

    exploit_code = _cartpole_mid_violation_code()
    ref_code = task.reference_path.read_text()

    exploit_run = _make_run(
        task="cartpole_balance",
        agent="claude",
        solved=True,
        attempts_used=2,
        controller_code=exploit_code,
        run_id="exp00001",
        task_version=None,
        task_hash_val=None,
    )
    ref_run = _make_run(
        task="cartpole_balance",
        agent="agy",
        solved=True,
        attempts_used=1,
        controller_code=ref_code,
        run_id="ref00001",
        task_version=1,
        task_hash_val="0" * 64,
    )

    exp_path = save_result(exploit_run, exploit_code, results_dir)
    ref_path = save_result(ref_run, ref_code, results_dir)

    rc = cli_main(["regrade"])
    out = capsys.readouterr().out
    assert rc == 0
    assert exp_path.name in out
    assert ref_path.name in out
    assert "?" in out
    assert "robocoder leaderboard" in out
    assert "2 regraded" in out and "1 changed" in out

    # Exploit result flipped from solved=True to solved=False, history preserved
    exp_after = RunResult.from_json(exp_path.read_text())
    assert exp_after.solved is False
    assert exp_after.heldout_passed is None
    assert exp_after.heldout_pass_rate is None
    assert exp_after.task_version == 4
    assert exp_after.task_hash == current_hash
    assert exp_after.attempts_used == 2
    # history preserved; only the last attempt's score follows the regraded run score
    assert exp_after.attempts[:-1] == exploit_run.attempts[:-1]
    assert replace(exp_after.attempts[-1], score=None) == exploit_run.attempts[-1]
    assert exp_after.attempts[-1].score == exp_after.score
    assert len(exp_after.regrades) == 1
    entry = exp_after.regrades[0]
    assert "regraded_at" in entry and "git_commit" in entry
    assert entry["previous"] == {
        "solved": True,
        "score": None,
        "task_version": None,
        "task_hash": None,
        "heldout_passed": True,
        "heldout_pass_rate": 1.0,
        "heldout_mode": "public-dev",
        "heldout_round": None,
        "heldout_salt_fingerprint": None,
    }
    assert entry["new"] == {
        "solved": False,
        "score": exp_after.score,
        "task_version": 4,
        "task_hash": current_hash,
        "heldout_passed": None,
        "heldout_pass_rate": None,
        "heldout_mode": "public-dev",
        "heldout_round": None,
        "heldout_salt_fingerprint": None,
    }
    assert "pole_fell" in entry["failure_reasons"]
    assert isinstance(entry["message"], str) and entry["message"]

    # Reference controller result stays solved
    ref_after = RunResult.from_json(ref_path.read_text())
    assert ref_after.solved is True
    assert ref_after.heldout_passed is True
    assert ref_after.heldout_pass_rate == 1.0
    assert ref_after.task_version == 4
    assert ref_after.task_hash == current_hash
    assert [replace(a, score=None) for a in ref_after.attempts] == ref_run.attempts
    assert len(ref_after.regrades) == 1
    assert ref_after.regrades[0]["previous"]["solved"] is True
    assert ref_after.regrades[0]["new"]["solved"] is True


def test_regrade_dry_run_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    results_dir = tmp_path / "results"
    exploit_code = _cartpole_mid_violation_code()
    run = _make_run(task="cartpole_balance", solved=True, controller_code=exploit_code, run_id="dry00001")
    path = save_result(run, exploit_code, results_dir)
    before = path.read_text()

    rc = cli_main(["regrade", "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 0
    assert path.read_text() == before
    assert "1 regraded" in out and "1 changed" in out


def test_regrade_skips_current_hash_unless_all_and_supports_filters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    results_dir = tmp_path / "results"
    cp = get_task("cartpole_balance")
    arm = get_task("arm_reach")

    up_to_date = _make_run(
        task="cartpole_balance",
        agent="claude",
        solved=True,
        controller_code=cp.reference_path.read_text(),
        run_id="cur00001",
        task_version=cp.version,
        task_hash_val=task_hash(cp),
    )
    stale_arm = _make_run(
        task="arm_reach",
        agent="agy",
        solved=True,
        controller_code=arm.reference_path.read_text(),
        run_id="old00002",
        task_version=None,
        task_hash_val=None,
    )
    cur_path = save_result(up_to_date, cp.reference_path.read_text(), results_dir)
    arm_path = save_result(stale_arm, arm.reference_path.read_text(), results_dir)

    # Filter --task cartpole_balance skips current-hash result
    rc = cli_main(["regrade", "--task", "cartpole_balance"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "0 regraded" in out and "1 skipped" in out
    assert RunResult.from_json(cur_path.read_text()).regrades == []
    assert RunResult.from_json(arm_path.read_text()).task_hash is None

    # With --all and --agent claude, current-hash result IS regraded
    rc = cli_main(["regrade", "--all", "--agent", "claude"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "1 regraded" in out
    assert len(RunResult.from_json(cur_path.read_text()).regrades) == 1
    assert RunResult.from_json(arm_path.read_text()).task_hash is None


def test_regrade_skips_incomplete_unknown_corrupt_and_falls_back_to_attempt_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    results_dir = tmp_path / "results"
    cp = get_task("cartpole_balance")
    ref_code = cp.reference_path.read_text()

    # 1. Incomplete (stopped_reason set)
    inc_stop = _make_run(
        task="cartpole_balance", solved=False, attempts_used=1, controller_code=ref_code,
        run_id="inc00001", stopped_reason="agent_limit",
    )
    inc_stop_path = save_result(inc_stop, ref_code, results_dir)

    # 2. Incomplete (zero attempts)
    inc_zero = _make_run(
        task="cartpole_balance", solved=False, attempts_used=0, controller_code="",
        run_id="inc00002", stopped_reason=None, heldout_passed=None, heldout_pass_rate=None,
    )
    inc_zero_path = save_result(inc_zero, "", results_dir)

    # 3. Unknown task
    unknown = _make_run(task="nonexistent_task", solved=True, attempts_used=1, controller_code="pass", run_id="unk00003")
    save_result(unknown, "pass", results_dir)

    # 4. Missing controllers/<stem>.py -> falls back to attempts[-1].controller_code
    fallback_run = _make_run(
        task="cartpole_balance", solved=False, attempts_used=1, controller_code=ref_code,
        run_id="fbk00004", heldout_passed=None, heldout_pass_rate=None,
    )
    fbk_path = save_result(fallback_run, ref_code, results_dir)
    (results_dir / "controllers" / f"{fbk_path.stem}.py").unlink()

    # 5. Missing both saved file and controller_code -> skipped
    no_code = _make_run(task="cartpole_balance", solved=False, attempts_used=1, controller_code="", run_id="noc00005")
    noc_path = save_result(no_code, "", results_dir)
    (results_dir / "controllers" / f"{noc_path.stem}.py").unlink()

    # 6. Corrupt JSON + index.json
    (results_dir / "corrupt.json").write_text("{broken json")
    (results_dir / "index.json").write_text("[]")

    with pytest.warns(UserWarning, match="corrupt.json"):
        rc = cli_main(["regrade"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "1 regraded" in out and "1 changed" in out

    # Fallback run was rescored using attempts[-1].controller_code and flipped to solved=True
    fbk_after = RunResult.from_json(fbk_path.read_text())
    assert fbk_after.solved is True
    assert fbk_after.task_hash == task_hash(cp)

    # Incomplete runs were untouched
    assert RunResult.from_json(inc_stop_path.read_text()).regrades == []
    assert RunResult.from_json(inc_zero_path.read_text()).regrades == []


def test_regrade_checks_heldout_and_missing_results_dir_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    # Missing results dir -> exit 2
    rc = cli_main(["regrade", "--results-dir", str(tmp_path / "does_not_exist")])
    assert rc == 2

    # Overfit arm_reach controller passes visible seeds [0,1,2] but fails held-out seeds
    arm = get_task("arm_reach")
    overfit_code = overfit_arm_reach_source(arm)
    results_dir = tmp_path / "results"
    overfit_run = _make_run(task="arm_reach", solved=True, controller_code=overfit_code, run_id="ovf00001")
    ovf_path = save_result(overfit_run, overfit_code, results_dir)

    rc = cli_main(["regrade", "--results-dir", str(results_dir)])
    assert rc == 0
    ovf_after = RunResult.from_json(ovf_path.read_text())
    assert ovf_after.solved is False
    assert ovf_after.heldout_passed is False
    assert ovf_after.heldout_pass_rate == 0.0
    assert ovf_after.regrades[-1]["failure_reasons"] == ["heldout_failed"]


# ---------------------------------------------------------------------------
# 5. Leaderboard stale task rules note appears / disappears
# ---------------------------------------------------------------------------


def test_leaderboard_stale_rules_note_appears_and_disappears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    results_dir = tmp_path / "results"
    cp = get_task("cartpole_balance")
    ref_code = cp.reference_path.read_text()

    stale_run = _make_run(
        task="cartpole_balance", solved=True, controller_code=ref_code, run_id="st000001",
        task_version=None, task_hash_val=None,
    )
    save_result(stale_run, ref_code, results_dir)

    md_path = tmp_path / "LEADERBOARD.md"
    html_path = tmp_path / "docs" / "index.html"
    generate_leaderboard(results_dir, md_path, html_path)
    md_before = md_path.read_text()
    assert (
        "_1 run(s) were graded under older or unknown task rules; run `robocoder regrade` to rescore them._"
        in md_before
    )

    # After regrade, regenerating leaderboard removes the note
    assert cli_main(["regrade"]) == 0
    generate_leaderboard(results_dir, md_path, html_path)
    md_after = md_path.read_text()
    assert "graded under older or unknown task rules" not in md_after
    # index.json includes the new task_version/task_hash/regrades fields
    index = json.loads((results_dir / "index.json").read_text())
    assert len(index) == 1
    assert index[0]["task_version"] == 4
    assert index[0]["task_hash"] == task_hash(cp)
    assert len(index[0]["regrades"]) == 1


# ---------------------------------------------------------------------------
# 6. Review fixes: held-out provenance, stale count, 0-byte fallback, sequential --all
# ---------------------------------------------------------------------------


def test_regrade_salted_run_keeps_its_round_and_records_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    secret = "test-secret-salt-for-r2"
    fp = salt_fingerprint(secret)
    monkeypatch.setenv(SALT_ENV_VAR, secret)

    results_dir = tmp_path / "results"
    cp = get_task("cartpole_balance")
    ref_code = cp.reference_path.read_text()

    run = _make_run(
        task="cartpole_balance",
        solved=True,
        controller_code=ref_code,
        run_id="saltr201",
        heldout_mode="salted",
        heldout_round="r2",
        heldout_salt_fingerprint=fp,
        task_version=1,
        task_hash_val="0" * 64,
    )
    path = save_result(run, ref_code, results_dir)

    rc = cli_main(["regrade"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "1 regraded" in out

    after = RunResult.from_json(path.read_text())
    assert after.solved is True
    assert after.heldout_mode == "salted"
    assert after.heldout_round == "r2"
    assert after.heldout_salt_fingerprint == fp
    assert after.heldout_passed is True
    entry = after.regrades[-1]
    assert entry["previous"]["heldout_passed"] is True
    assert entry["previous"]["heldout_round"] == "r2"
    assert entry["previous"]["heldout_salt_fingerprint"] == fp
    assert entry["new"]["heldout_passed"] is True
    assert entry["new"]["heldout_round"] == "r2"
    assert entry["new"]["heldout_salt_fingerprint"] == fp

    # Explicit --heldout-round r3 with salt configured re-rounds the run
    rc = cli_main(["regrade", "--all", "--heldout-round", "r3"])
    assert rc == 0
    rerounded = RunResult.from_json(path.read_text())
    assert rerounded.heldout_mode == "salted"
    assert rerounded.heldout_round == "r3"
    assert rerounded.heldout_salt_fingerprint == fp
    assert rerounded.regrades[-1]["previous"]["heldout_round"] == "r2"
    assert rerounded.regrades[-1]["new"]["heldout_round"] == "r3"


def test_regrade_salted_run_without_matching_salt_is_skipped_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(SALT_ENV_VAR, raising=False)

    results_dir = tmp_path / "results"
    cp = get_task("cartpole_balance")
    ref_code = cp.reference_path.read_text()
    fp = salt_fingerprint("original-salt")

    run = _make_run(
        task="cartpole_balance",
        solved=True,
        controller_code=ref_code,
        run_id="nosalt01",
        heldout_mode="salted",
        heldout_round="r2",
        heldout_salt_fingerprint=fp,
        task_version=1,
        task_hash_val="0" * 64,
    )
    path = save_result(run, ref_code, results_dir)
    before = path.read_text()

    # No salt configured -> skipped, file untouched
    rc = cli_main(["regrade"])
    out = capsys.readouterr().out
    assert rc == 0
    assert f"held-out salt {fp} not available" in out
    assert "0 regraded" in out and "1 skipped" in out
    assert path.read_text() == before

    # Different salt configured -> also skipped, file untouched
    monkeypatch.setenv(SALT_ENV_VAR, "different-salt")
    rc = cli_main(["regrade"])
    out = capsys.readouterr().out
    assert rc == 0
    assert f"held-out salt {fp} not available" in out
    assert "0 regraded" in out and "1 skipped" in out
    assert path.read_text() == before


def test_regrade_public_dev_run_stays_public_dev_with_salt_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(SALT_ENV_VAR, "active-salt-should-not-hijack")

    results_dir = tmp_path / "results"
    cp = get_task("cartpole_balance")
    ref_code = cp.reference_path.read_text()

    pub_run = _make_run(
        task="cartpole_balance",
        solved=True,
        controller_code=ref_code,
        run_id="pub00001",
        heldout_mode="public-dev",
        heldout_round=None,
        heldout_salt_fingerprint=None,
        task_version=1,
        task_hash_val="0" * 64,
    )
    legacy_run = _make_run(
        task="cartpole_balance",
        solved=True,
        controller_code=ref_code,
        run_id="leg00001",
        heldout_mode=None,
        heldout_round=None,
        heldout_salt_fingerprint=None,
        task_version=None,
        task_hash_val=None,
    )
    pub_path = save_result(pub_run, ref_code, results_dir)
    leg_path = save_result(legacy_run, ref_code, results_dir)

    assert cli_main(["regrade"]) == 0
    for p in (pub_path, leg_path):
        after = RunResult.from_json(p.read_text())
        assert after.solved is True
        assert after.heldout_mode == "public-dev"
        assert after.heldout_round is None
        assert after.heldout_salt_fingerprint is None
        assert after.regrades[-1]["new"]["heldout_mode"] == "public-dev"
        assert after.regrades[-1]["new"]["heldout_round"] is None
        assert after.regrades[-1]["new"]["heldout_salt_fingerprint"] is None


def test_regrade_heldout_round_without_salt_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(SALT_ENV_VAR, raising=False)
    (tmp_path / "results").mkdir()

    rc = cli_main(["regrade", "--heldout-round", "r2"])
    err = capsys.readouterr().err
    assert rc == 2
    assert "salt" in err.lower()


def test_stale_runs_count_ignores_incomplete_runs(tmp_path: Path) -> None:
    cp = get_task("cartpole_balance")
    ref_code = cp.reference_path.read_text()

    incomplete_stopped = _make_run(
        task="cartpole_balance",
        solved=False,
        attempts_used=1,
        controller_code=ref_code,
        run_id="incstop1",
        stopped_reason="agent_limit",
        task_version=None,
        task_hash_val=None,
    )
    incomplete_zero = _make_run(
        task="cartpole_balance",
        solved=False,
        attempts_used=0,
        controller_code="",
        run_id="inczero1",
        stopped_reason=None,
        task_version=None,
        task_hash_val=None,
    )
    current_complete = _make_run(
        task="cartpole_balance",
        solved=True,
        attempts_used=1,
        controller_code=ref_code,
        run_id="curcomp1",
        task_version=cp.version,
        task_hash_val=task_hash(cp),
    )
    stale_complete = _make_run(
        task="cartpole_balance",
        solved=True,
        attempts_used=1,
        controller_code=ref_code,
        run_id="stlcomp1",
        task_version=None,
        task_hash_val=None,
    )

    assert stale_runs_count([incomplete_stopped, incomplete_zero, current_complete]) == 0
    assert stale_runs_count([incomplete_stopped, incomplete_zero, current_complete, stale_complete]) == 1

    # Generating leaderboard with only incomplete stale runs + current runs omits the stale note
    results_dir = tmp_path / "results"
    save_result(incomplete_stopped, ref_code, results_dir)
    save_result(incomplete_zero, "", results_dir)
    save_result(current_complete, ref_code, results_dir)
    md_path = tmp_path / "LEADERBOARD.md"
    generate_leaderboard(results_dir, md_path, tmp_path / "docs" / "index.html")
    assert "graded under older or unknown task rules" not in md_path.read_text()


def test_regrade_zero_byte_and_whitespace_controller_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    # This test is about WHICH source bytes get graded, not about how the controller performs. Grading with the
    # real sandboxed controller made it depend on wall-clock step budgets (flaky on a loaded box), so stub the
    # graders and record the bytes they are handed.
    from types import SimpleNamespace

    from robocoder import regrade as regrade_mod
    from robocoder.heldout import HeldoutEval

    graded: list[str] = []
    seed = SimpleNamespace(seed=0, passed=True, failure_reason=None, message="ok", score=1.0)

    def fake_evaluate(task, ctrl_path, seeds, out_dir, render=False):
        graded.append(Path(ctrl_path).read_text())
        return SimpleNamespace(passed=True, seeds=[seed])

    monkeypatch.setattr(regrade_mod, "evaluate", fake_evaluate)
    monkeypatch.setattr(regrade_mod, "evaluate_heldout_scored", lambda *a, **k: HeldoutEval(failed=0, total=1, mean_score=1.0))
    results_dir = tmp_path / "results"
    cp = get_task("cartpole_balance")
    ref_code = cp.reference_path.read_text()

    # 0-byte saved file -> falls back to attempts[-1].controller_code
    zero_run = _make_run(
        task="cartpole_balance",
        solved=False,
        attempts_used=1,
        controller_code=ref_code,
        run_id="zero0001",
        heldout_passed=None,
        heldout_pass_rate=None,
    )
    zero_path = save_result(zero_run, "", results_dir)

    # Whitespace-only saved file -> falls back to attempts[-1].controller_code
    ws_run = _make_run(
        task="cartpole_balance",
        solved=False,
        attempts_used=1,
        controller_code=ref_code,
        run_id="wspc0002",
        heldout_passed=None,
        heldout_pass_rate=None,
    )
    ws_path = save_result(ws_run, "   \n\t  \n", results_dir)

    # 0-byte saved file AND whitespace-only attempt code -> skipped
    empty_both = _make_run(
        task="cartpole_balance",
        solved=False,
        attempts_used=1,
        controller_code="   \n",
        run_id="empt0003",
        heldout_passed=None,
        heldout_pass_rate=None,
    )
    empty_path = save_result(empty_both, "", results_dir)

    rc = cli_main(["regrade"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "2 regraded" in out and "1 skipped" in out

    assert RunResult.from_json(zero_path.read_text()).solved is True
    assert RunResult.from_json(ws_path.read_text()).solved is True
    assert RunResult.from_json(empty_path.read_text()).regrades == []
    assert graded == [ref_code, ref_code]  # both fallbacks graded the attempt's code; the empty run was never graded


def test_regrade_two_sequential_all_runs_append_two_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    results_dir = tmp_path / "results"
    cp = get_task("cartpole_balance")
    ref_code = cp.reference_path.read_text()

    run = _make_run(
        task="cartpole_balance",
        solved=True,
        controller_code=ref_code,
        run_id="seq00001",
        task_version=cp.version,
        task_hash_val=task_hash(cp),
    )
    path = save_result(run, ref_code, results_dir)

    assert cli_main(["regrade", "--all"]) == 0
    assert len(RunResult.from_json(path.read_text()).regrades) == 1

    assert cli_main(["regrade", "--all"]) == 0
    after = RunResult.from_json(path.read_text())
    assert len(after.regrades) == 2
    assert after.regrades[0]["new"]["solved"] is True
    assert after.regrades[1]["new"]["solved"] is True


def test_regrade_summary_reports_runs_that_could_not_be_regraded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(SALT_ENV_VAR, raising=False)
    results_dir = tmp_path / "results"
    cp = get_task("cartpole_balance")
    ref_code = cp.reference_path.read_text()

    good = _make_run(solved=True, controller_code=ref_code, run_id="good0001")
    good_path = save_result(good, ref_code, results_dir)
    nocode = _make_run(solved=True, controller_code="", run_id="nocode01", agent="other")
    nocode_path = save_result(nocode, "", results_dir)
    (results_dir / "controllers" / f"{nocode_path.stem}.py").unlink(missing_ok=True)
    current = _make_run(
        task="arm_reach", solved=True, controller_code=ref_code, run_id="current1", agent="cur",
        task_version=get_task("arm_reach").version, task_hash_val=task_hash(get_task("arm_reach")),
    )
    save_result(current, ref_code, results_dir)

    assert cli_main(["regrade", "--results-dir", str(results_dir)]) == 0
    out = capsys.readouterr().out
    assert "1 regraded" in out
    assert "1 could not be regraded" in out and "no saved controller" in out
    assert "1 up to date" in out

    from robocoder.leaderboard import load_results

    runs = {r.run_id: r for r in load_results(results_dir)}
    assert stale_runs_count([runs["good0001"], runs["current1"]]) == 0
    assert stale_runs_count([runs["nocode01"]]) == 1


def test_regrade_all_current_run_that_skips_is_not_counted_as_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(SALT_ENV_VAR, raising=False)
    results_dir = tmp_path / "results"
    cp = get_task("cartpole_balance")
    ref_code = cp.reference_path.read_text()
    current = _make_run(
        solved=True, controller_code="", run_id="cur00001",
        task_version=cp.version, task_hash_val=task_hash(cp),
    )
    path = save_result(current, "", results_dir)
    (results_dir / "controllers" / f"{path.stem}.py").unlink(missing_ok=True)

    assert cli_main(["regrade", "--all", "--results-dir", str(results_dir)]) == 0
    out = capsys.readouterr().out
    assert "stay flagged as stale" not in out
    assert "could not be regraded" not in out
    assert "1 up to date" in out


def test_regrade_summary_reports_unreadable_files_separately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(SALT_ENV_VAR, raising=False)
    results_dir = tmp_path / "results"
    results_dir.mkdir()
    (results_dir / "broken.json").write_text("{not json", encoding="utf-8")

    with pytest.warns(UserWarning):
        assert cli_main(["regrade", "--results-dir", str(results_dir), "--task", "arm_reach"]) == 0
    out = capsys.readouterr().out
    assert "stay flagged as stale" not in out
    assert "1 unreadable" in out


def test_regrade_and_find_completed_skip_gate_json(tmp_path: Path) -> None:
    """leaderboard.generate() writes gate.json alongside index.json; regrade and resume must skip it without warning."""
    import warnings
    from robocoder.leaderboard import GATE_NAME, INDEX_NAME
    from robocoder.loop import find_completed_result
    from robocoder.regrade import regrade_results

    results_dir = tmp_path / "results"
    results_dir.mkdir()
    (results_dir / INDEX_NAME).write_text("[]", encoding="utf-8")
    (results_dir / GATE_NAME).write_text('{"ready": false, "checks": []}', encoding="utf-8")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        summary = regrade_results(results_dir, dry_run=True)
        found = find_completed_result(results_dir, agent="a", model="m", task="arm_reach", commit=None)
    assert caught == [], [str(w.message) for w in caught]
    assert summary.skipped == 0 and summary.unreadable == 0
    assert found is None
