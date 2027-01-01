from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from robocoder.agents.base import AgentCallResult
from robocoder.cli import main as cli_main
from robocoder.heldout import (
    DEFAULT_HELDOUT,
    DEFAULT_ROUND_ID,
    DEFAULT_SALT_PATH,
    ROUND_ENV_VAR,
    SALT_ENV_VAR,
    VISIBLE_SEEDS,
    derive_heldout_seeds,
    heldout_seeds,
    overfit_arm_reach_source,
    resolve_heldout_config,
    salt_fingerprint,
)
from robocoder.loop import solve
from robocoder.tasks import TASKS, get_task
from robocoder.types import RunResult

REPO_ROOT = Path(__file__).resolve().parents[1]


class FileAgent:
    name = "fake"
    model = "default"

    def __init__(self, source: Path | str) -> None:
        self.source = source
        self.feedback: list[str] = []
        self.seen_salt_env: list[str | None] = []

    def write_controller(self, workdir: Path, prompt: str) -> AgentCallResult:
        self.feedback.append((workdir / "FEEDBACK.md").read_text())
        self.seen_salt_env.append(os.environ.get(SALT_ENV_VAR))
        if isinstance(self.source, Path):
            shutil.copy(self.source, workdir / "controller.py")
        else:
            (workdir / "controller.py").write_text(self.source)
        (workdir / "agent.log").write_text("x")
        return AgentCallResult(True, 0.1, workdir / "agent.log", 1, 1, 0.0)


def test_salted_seeds_differ_between_salts_and_rounds() -> None:
    a = derive_heldout_seeds("arm_reach", "salt-alpha", "round-1")
    b = derive_heldout_seeds("arm_reach", "salt-beta", "round-1")
    c = derive_heldout_seeds("arm_reach", "salt-alpha", "round-2")
    d = derive_heldout_seeds("cartpole_balance", "salt-alpha", "round-1")

    assert a != b
    assert a != c
    assert b != c
    assert a != d
    assert set(a).isdisjoint(set(b))
    assert set(a).isdisjoint(set(c))


def test_salted_seeds_stable_for_same_salt_and_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "stable-secret-salt-value-0123456789"
    round_id = "2026-w50"
    first = derive_heldout_seeds("arm_reach", secret, round_id)
    second = derive_heldout_seeds("arm_reach", secret, round_id)
    assert first == second

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(SALT_ENV_VAR, secret)
    monkeypatch.setenv(ROUND_ENV_VAR, round_id)
    from_env = heldout_seeds("arm_reach")
    assert from_env == first

    monkeypatch.delenv(SALT_ENV_VAR)
    salt_file = tmp_path / DEFAULT_SALT_PATH
    salt_file.parent.mkdir(parents=True)
    salt_file.write_text(secret + "\n")
    from_file = heldout_seeds("arm_reach")
    assert from_file == first

    # Env var takes precedence over the salt file.
    monkeypatch.setenv(SALT_ENV_VAR, "override-env-salt")
    assert heldout_seeds("arm_reach") != from_file
    assert heldout_seeds("arm_reach") == derive_heldout_seeds("arm_reach", "override-env-salt", round_id)


def test_salted_seeds_never_overlap_visible_seeds() -> None:
    visible = set(VISIBLE_SEEDS)
    for salt in ("salt-1", "salt-2", "0" * 64, "f" * 64):
        for round_id in ("default", "round-1", "round-2", "2026-q4"):
            for task_name in TASKS:
                seeds = derive_heldout_seeds(task_name, salt, round_id)
                assert len(seeds) == len(DEFAULT_HELDOUT)
                assert len(set(seeds)) == len(seeds)
                assert visible.isdisjoint(seeds)
                assert all(s >= 10_000 and s < 2**31 for s in seeds)


def test_public_dev_fallback_when_no_salt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(SALT_ENV_VAR, raising=False)
    monkeypatch.delenv(ROUND_ENV_VAR, raising=False)

    cfg = resolve_heldout_config()
    assert cfg.mode == "public-dev"
    assert cfg.round_id is None
    assert cfg.salt_fingerprint is None
    assert heldout_seeds("arm_reach") == DEFAULT_HELDOUT

    task = get_task("arm_reach")
    results_dir = tmp_path / "results"
    run = solve(task, FileAgent(task.reference_path), 1, tmp_path / "runs", results_dir, render=False)
    assert run.solved
    assert run.heldout_mode == "public-dev"
    assert run.heldout_round is None
    assert run.heldout_salt_fingerprint is None

    [saved] = [p for p in results_dir.glob("*.json")]
    raw = json.loads(saved.read_text())
    assert raw["heldout_mode"] == "public-dev"
    assert raw["heldout_round"] is None
    assert raw["heldout_salt_fingerprint"] is None
    assert RunResult.from_json(saved.read_text()) == run


def test_reference_solved_with_full_heldout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    secret = "reference-test-salt-abcdef123456"
    monkeypatch.setenv(SALT_ENV_VAR, secret)
    monkeypatch.setenv(ROUND_ENV_VAR, "r-ref")

    task = get_task("arm_reach")
    results_dir = tmp_path / "results"
    run = solve(task, FileAgent(task.reference_path), 1, tmp_path / "runs", results_dir, render=False)
    assert run.solved and run.heldout_passed is True and run.heldout_pass_rate == 1.0
    assert run.attempts[0].heldout_pass_rate == 1.0
    assert run.heldout_mode == "salted"
    assert run.heldout_round == "r-ref"
    expected_fp = hashlib.sha256(secret.encode("utf-8")).hexdigest()[:8]
    assert run.heldout_salt_fingerprint == expected_fp
    assert salt_fingerprint(secret) == expected_fp

    [saved] = [p for p in results_dir.glob("*.json")]
    saved_text = saved.read_text()
    assert secret not in saved_text
    raw = json.loads(saved_text)
    assert raw["heldout_mode"] == "salted"
    assert raw["heldout_round"] == "r-ref"
    assert raw["heldout_salt_fingerprint"] == expected_fp
    assert RunResult.from_json(saved_text) == run


def test_overfit_controller_not_solved_and_seeds_hidden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    secret = "TOP_SECRET_HELDOUT_SALT_9f8e7d6c5b4a3210"
    round_id = "round-leak-check"
    monkeypatch.setenv(SALT_ENV_VAR, secret)
    monkeypatch.setenv(ROUND_ENV_VAR, round_id)

    task = get_task("arm_reach")
    agent = FileAgent(overfit_arm_reach_source(task))
    run = solve(task, agent, 2, tmp_path / "runs", tmp_path / "results", render=False)

    assert not run.solved
    assert run.attempts_used == 2
    assert run.heldout_mode == "salted"
    assert run.heldout_round == round_id
    assert run.heldout_salt_fingerprint == salt_fingerprint(secret)
    assert agent.seen_salt_env == [None, None]
    assert os.environ.get(SALT_ENV_VAR) == secret

    a = run.attempts[0]
    assert a.passed is False and a.heldout_passed is False and a.heldout_pass_rate < 1.0
    active_seeds = heldout_seeds(task.name)
    failed = round((1 - a.heldout_pass_rate) * len(active_seeds))
    assert a.message == f"This controller passed the visible seeds but failed {failed} of {len(active_seeds)} held-out seeds."
    assert a.message in agent.feedback[1]

    seed_strs = [str(s) for s in active_seeds]
    for path in (tmp_path / "runs").rglob("*"):
        if path.is_file():
            text = path.read_text(errors="replace")
            assert secret not in text, f"salt leaked into workdir file {path}"
            if path.suffix in {".md", ".py", ".json", ".log"} and "eval" not in path.parts:
                assert not any(s in text for s in seed_strs), path

    for seed in active_seeds:
        assert not (tmp_path / "runs" / "attempt_1" / "eval" / f"seed_{seed}").exists()

    result_files = list((tmp_path / "results").rglob("*"))
    assert any(p.suffix == ".json" for p in result_files)
    for path in result_files:
        if path.is_file():
            text = path.read_text(errors="replace")
            assert secret not in text, f"salt leaked into results file {path}"
            if path.suffix == ".json":
                assert not any(s in text for s in seed_strs), f"held-out seed leaked into {path}"


def test_cli_heldout_salt_new_creates_0600_file_if_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(SALT_ENV_VAR, raising=False)
    monkeypatch.delenv(ROUND_ENV_VAR, raising=False)

    # Status before creation reports public-dev.
    assert cli_main(["heldout-salt"]) == 0
    out = capsys.readouterr().out
    assert "public-dev" in out

    # --new creates .robocoder/heldout_salt with 0600 permissions and never prints the raw salt.
    assert cli_main(["heldout-salt", "--new"]) == 0
    out_new = capsys.readouterr().out
    salt_path = tmp_path / DEFAULT_SALT_PATH
    assert salt_path.is_file()
    assert stat.S_IMODE(salt_path.stat().st_mode) == 0o600
    first_salt = salt_path.read_text().strip()
    assert len(first_salt) >= 32
    first_fp = salt_fingerprint(first_salt)
    assert first_fp in out_new
    assert first_salt not in out_new

    # Second --new without --force leaves existing salt untouched.
    assert cli_main(["heldout-salt", "--new"]) == 0
    out_existing = capsys.readouterr().out
    assert salt_path.read_text().strip() == first_salt
    assert first_fp in out_existing
    assert first_salt not in out_existing

    # Status now reports salted with default round and fingerprint, without the salt.
    assert cli_main(["heldout-salt"]) == 0
    out_status = capsys.readouterr().out
    assert "salted" in out_status
    assert DEFAULT_ROUND_ID in out_status
    assert first_fp in out_status
    assert first_salt not in out_status

    # --new --force rotates the salt and preserves 0600 permissions.
    assert cli_main(["heldout-salt", "--new", "--force"]) == 0
    out_rot = capsys.readouterr().out
    rotated_salt = salt_path.read_text().strip()
    assert rotated_salt != first_salt
    assert stat.S_IMODE(salt_path.stat().st_mode) == 0o600
    assert salt_fingerprint(rotated_salt) in out_rot
    assert rotated_salt not in out_rot

    # --force without --new is rejected.
    assert cli_main(["heldout-salt", "--force"]) == 2
    assert "requires --new" in capsys.readouterr().err


def test_salt_from_file_and_config_repr_never_leak_salt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(SALT_ENV_VAR, raising=False)
    monkeypatch.delenv(ROUND_ENV_VAR, raising=False)

    # Whitespace-only env var falls back cleanly to public-dev when no file exists.
    monkeypatch.setenv(SALT_ENV_VAR, "   \n")
    assert resolve_heldout_config().mode == "public-dev"
    monkeypatch.delenv(SALT_ENV_VAR)

    secret = "FILE_BASED_SECRET_SALT_778899aabbccdd"
    salt_file = tmp_path / DEFAULT_SALT_PATH
    salt_file.parent.mkdir(parents=True)
    salt_file.write_text(secret + "\n")
    salt_file.chmod(0o600)

    cfg = resolve_heldout_config(round_id="file-round-1")
    assert cfg.mode == "salted"
    assert cfg.source == "file"
    assert cfg.round_id == "file-round-1"
    assert cfg.salt_fingerprint == salt_fingerprint(secret)
    assert secret not in repr(cfg)

    task = get_task("arm_reach")
    results_dir = tmp_path / "results"
    run = solve(task, FileAgent(task.reference_path), 1, tmp_path / "runs", results_dir, render=False, heldout_round="file-round-1")
    assert run.solved
    assert run.heldout_mode == "salted"
    assert run.heldout_round == "file-round-1"
    assert run.heldout_salt_fingerprint == salt_fingerprint(secret)
    [saved] = [p for p in results_dir.glob("*.json")]
    assert secret not in saved.read_text()
    assert RunResult.from_json(saved.read_text()) == run


def test_salt_file_is_gitignored() -> None:
    proc = subprocess.run(
        ["git", "check-ignore", ".robocoder/heldout_salt"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f".robocoder/heldout_salt is not gitignored: {proc.stderr}"
    assert ".robocoder/heldout_salt" in proc.stdout


def test_old_results_load_with_none_defaults() -> None:
    old = {
        "agent": "a", "model": "default", "task": "t", "solved": True, "attempts_used": 1,
        "attempts": [{"attempt": 1, "passed": True, "failure_reasons": [], "agent_seconds": 1.0, "eval_seconds": 1.0}],
        "total_wall_seconds": 1.0, "started_at": "2026-01-01T00:00:00", "harness_version": "0", "git_commit": None,
    }
    run = RunResult.from_json(json.dumps(old))
    assert run.heldout_pass_rate is None and run.attempts[0].heldout_passed is None
    assert run.heldout_mode is None and run.heldout_round is None and run.heldout_salt_fingerprint is None


def test_heldout_report_does_not_chmod_unrelated_parent_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Passing out_dir outside heldout_reports_dir() must chmod out_dir to 0o700 without altering out_dir.parent."""
    from robocoder.heldout import heldout_report

    parent = tmp_path / "shared_parent"
    parent.mkdir(mode=0o755)
    parent.chmod(0o755)
    out_dir = parent / "ho_out"
    task = get_task("cartpole_balance")
    # Short-circuit evaluate so test runs instantly while still exercising out_dir creation/chmod.
    monkeypatch.setattr("robocoder.heldout.evaluate", lambda *a, **k: "ok")
    assert heldout_report(task, task.reference_path, salt="", out_dir=out_dir) == "ok"
    assert stat.S_IMODE(out_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(parent.stat().st_mode) == 0o755
