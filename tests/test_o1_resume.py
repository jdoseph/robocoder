from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from robocoder.agents.scripted import ScriptedAgent
from robocoder.cli import main as cli_main
from robocoder.leaderboard import load_results
from robocoder.loop import atomic_write_text, find_completed_result, save_result
from robocoder.types import AttemptRecord, RunResult


def _prov(attempt_memory: bool | None):
    if attempt_memory is None:
        return None
    from robocoder.provenance import collect_provenance
    from robocoder.agents import make_agent

    return collect_provenance(make_agent("scripted", "m1", 10), 1, None, attempt_memory=attempt_memory)


def _make_result(
    *,
    agent: str = "scripted",
    model: str = "default",
    task: str = "cartpole_balance",
    solved: bool = False,
    attempts_used: int = 1,
    git_commit: str | None = "abc1234",
    run_id: str = "r0000001",
    stopped_reason: str | None = None,
    trial: int = 0,
    max_attempts: int | None = 1,
    attempt_memory: bool | None = None,
) -> RunResult:
    attempts = [
        AttemptRecord(
            attempt=i + 1,
            passed=solved and i + 1 == attempts_used,
            failure_reasons=[] if (solved and i + 1 == attempts_used) else ["timeout"],
            agent_seconds=0.0,
            eval_seconds=0.1,
            message="ok" if solved else "failed",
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
        total_wall_seconds=0.2,
        started_at="2026-12-13T00:00:00+00:00",
        harness_version="0.1.0",
        git_commit=git_commit,
        run_id=run_id,
        stopped_reason=stopped_reason,
        trial=trial,
        max_attempts=max_attempts,
        provenance=_prov(attempt_memory),
    )


def _count_scripted_calls(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    calls: list[Path] = []
    orig = ScriptedAgent.write_controller

    def wrapped(self: ScriptedAgent, workdir: Path, prompt: str):
        calls.append(workdir)
        return orig(self, workdir, prompt)

    monkeypatch.setattr(ScriptedAgent, "write_controller", wrapped)
    return calls


def test_resume_skips_completed_and_runs_only_missing_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    calls = _count_scripted_calls(monkeypatch)

    # Initial 2-task suite run.
    cli_main(["run", "--agent", "scripted", "--task", "cartpole_balance,arm_reach", "--max-attempts", "1"])
    assert len(calls) == 2

    results_dir = tmp_path / "results"
    files = sorted(results_dir.glob("*.json"))
    assert len(files) == 2
    by_task = {RunResult.from_json(p.read_text()).task: p for p in files}
    assert set(by_task) == {"cartpole_balance", "arm_reach"}
    kept_run_id = RunResult.from_json(by_task["cartpole_balance"].read_text()).run_id

    # Delete one task's result JSON and rerun with --resume.
    by_task["arm_reach"].unlink()
    calls.clear()
    capsys.readouterr()

    cli_main(["run", "--agent", "scripted", "--task", "cartpole_balance,arm_reach", "--max-attempts", "1", "--resume"])
    out = capsys.readouterr().out
    assert len(calls) == 1
    assert "SKIPPED" in out

    resumed_runs = {r.task: r for r in load_results(results_dir)}
    assert set(resumed_runs) == {"cartpole_balance", "arm_reach"}
    assert resumed_runs["cartpole_balance"].run_id == kept_run_id

    # Re-running with --resume when both are complete makes zero agent calls.
    calls.clear()
    cli_main(["run", "--agent", "scripted", "--task", "cartpole_balance,arm_reach", "--max-attempts", "1", "--resume"])
    assert len(calls) == 0

    # Without --resume, both tasks run again.
    calls.clear()
    cli_main(["run", "--agent", "scripted", "--task", "cartpole_balance,arm_reach", "--max-attempts", "1"])
    assert len(calls) == 2


def test_resume_reruns_incomplete_agent_limit_and_agent_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("robocoder.loop.git_commit", lambda: "deadbeef")
    calls = _count_scripted_calls(monkeypatch)

    results_dir = tmp_path / "results"
    save_result(
        _make_result(
            task="cartpole_balance",
            attempts_used=0,
            git_commit="deadbeef",
            run_id="inc00001",
            stopped_reason="agent_limit",
        ),
        "",
        results_dir,
    )
    save_result(
        _make_result(
            task="arm_reach",
            attempts_used=0,
            git_commit="deadbeef",
            run_id="inc00002",
            stopped_reason="agent_error",
        ),
        "",
        results_dir,
    )

    # Both incomplete runs must be re-run under --resume.
    cli_main(["run", "--agent", "scripted", "--task", "cartpole_balance,arm_reach", "--max-attempts", "1", "--resume"])
    assert len(calls) == 2

    # Now complete results exist alongside the old incomplete ones, so a second --resume skips both.
    calls.clear()
    cli_main(["run", "--agent", "scripted", "--task", "cartpole_balance,arm_reach", "--max-attempts", "1", "--resume"])
    assert len(calls) == 0


def test_resume_matches_agent_model_commit_and_trial_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("robocoder.loop.git_commit", lambda: "commitA")
    calls = _count_scripted_calls(monkeypatch)

    results_dir = tmp_path / "results"
    # Complete result for agent=scripted, model=m1, task=cartpole_balance, commit=commitA, trial=0.
    save_result(
        _make_result(
            agent="scripted",
            model="m1",
            task="cartpole_balance",
            git_commit="commitA",
            run_id="done0000",
            trial=0,
            attempt_memory=True,  # a default run (memory on); results without the flag count as memory-off
        ),
        "",
        results_dir,
    )
    # Complete result for a different agent must not satisfy scripted.
    save_result(
        _make_result(
            agent="claude",
            model="m1",
            task="cartpole_balance",
            git_commit="commitA",
            run_id="donecl01",
            trial=1,
        ),
        "",
        results_dir,
    )

    # Running 2 trials with --resume: trial 0 is skipped, only trial 1 runs.
    cli_main(["run", "--agent", "scripted", "--model", "m1", "--task", "cartpole_balance", "--max-attempts", "1", "--trials", "2", "--resume"])
    assert len(calls) == 1
    assert find_completed_result(results_dir, agent="scripted", model="m1", task="cartpole_balance", commit="commitA", trial=1) is not None

    # Different model does not reuse m1's results.
    calls.clear()
    cli_main(["run", "--agent", "scripted", "--model", "m2", "--task", "cartpole_balance", "--max-attempts", "1", "--trials", "1", "--resume"])
    assert len(calls) == 1

    # Different harness commit does not reuse commitA's results.
    monkeypatch.setattr("robocoder.loop.git_commit", lambda: "commitB")
    calls.clear()
    cli_main(["run", "--agent", "scripted", "--model", "m1", "--task", "cartpole_balance", "--max-attempts", "1", "--trials", "1", "--resume"])
    assert len(calls) == 1


def test_atomic_write_uses_temp_and_replace_and_never_leaves_corrupt_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    results_dir = tmp_path / "results"
    run = _make_result(run_id="atom0001")

    replace_calls: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def spy_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        src_p, dst_p = Path(src), Path(dst)
        replace_calls.append((src_p, dst_p))
        assert src_p.parent == dst_p.parent
        assert src_p.name != dst_p.name
        assert not src_p.name.endswith(".json")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy_replace)
    saved = save_result(run, "def control(obs, t):\n    return [0.0]\n", results_dir)
    assert saved.exists()
    assert RunResult.from_json(saved.read_text()) == run
    assert any(dst == saved for _, dst in replace_calls)
    assert list(results_dir.glob("*.tmp")) == []

    # Simulate an interrupted write before os.replace completes: no corrupt JSON or temp file left behind.
    def fail_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise RuntimeError("simulated kill before replace")

    monkeypatch.setattr(os, "replace", fail_replace)
    run2 = _make_result(run_id="atom0002")
    with pytest.raises(RuntimeError, match="simulated kill"):
        save_result(run2, "def control(obs, t):\n    return [0.0]\n", results_dir)

    assert sorted(p.name for p in results_dir.glob("*.json")) == [saved.name]
    assert list(results_dir.glob("*.tmp")) == []

    # Existing file content stays valid if an overwrite fails mid-write.
    existing = tmp_path / "existing.json"
    existing.write_text(run.to_json())
    with pytest.raises(RuntimeError, match="simulated kill"):
        atomic_write_text(existing, '{"corrupt": ')
    assert RunResult.from_json(existing.read_text()) == run
    assert list(tmp_path.glob("*.tmp")) == []

    # Even if a hard kill left a stray .tmp file behind, resume/load ignore it.
    (results_dir / ".stray_partial.tmp").write_text("{corrupt")
    assert len(load_results(results_dir)) == 1
    assert find_completed_result(
        results_dir,
        agent=run.agent,
        model=run.model,
        task=run.task,
        commit=run.git_commit,
        trial=run.trial,
    ) == run


def test_find_completed_result_handles_legacy_partial_and_corrupt_json(tmp_path: Path) -> None:
    results_dir = tmp_path / "results"
    results_dir.mkdir()

    # Corrupt JSON and index.json must be ignored without crashing.
    (results_dir / "corrupt.json").write_text("{truncated")
    (results_dir / "index.json").write_text("[]")

    # Partial runs (stopped_reason after 1 attempt, or 0 attempts unsolved) must not match.
    save_result(
        _make_result(task="arm_reach", attempts_used=1, stopped_reason="agent_limit", run_id="part0001"),
        "",
        results_dir,
    )
    save_result(
        _make_result(task="arm_reach", attempts_used=0, stopped_reason=None, solved=False, run_id="part0002"),
        "",
        results_dir,
    )
    with pytest.warns(UserWarning, match="corrupt.json"):
        assert find_completed_result(
            results_dir, agent="scripted", model="default", task="arm_reach", commit="abc1234", trial=0
        ) is None

    # Legacy result JSON without a "trial" field defaults to trial=0.
    legacy = json.loads(_make_result(task="cartpole_balance", run_id="legacy01").to_json())
    legacy.pop("trial", None)
    (results_dir / "2026-12-13_scripted_cartpole_balance_legacy01.json").write_text(json.dumps(legacy))
    with pytest.warns(UserWarning, match="corrupt.json"):
        found = find_completed_result(
            results_dir, agent="scripted", model="default", task="cartpole_balance", commit="abc1234", trial=0
        )
    assert found is not None and found.run_id == "legacy01" and found.trial == 0
    with pytest.warns(UserWarning, match="corrupt.json"):
        assert find_completed_result(
            results_dir, agent="scripted", model="default", task="cartpole_balance", commit="abc1234", trial=1
        ) is None
