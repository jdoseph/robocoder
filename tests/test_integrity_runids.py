"""Bug 7: run ids are 16 hex chars; 8-char ids from old results still load everywhere."""

import json
import re
import shutil
from pathlib import Path

from robocoder.agents import ScriptedAgent
from robocoder.leaderboard import load_results
from robocoder.loop import find_completed_result, new_run_id, solve
from robocoder.tasks import get_task
from robocoder.types import RunResult

LEGACY = Path(__file__).resolve().parent / "fixtures" / "legacy_results"  # frozen 8-hex rows; never the live results/


def test_new_run_ids_are_16_hex_and_unique():
    ids = {new_run_id() for _ in range(500)}
    assert len(ids) == 500
    assert all(re.fullmatch(r"[0-9a-f]{16}", i) for i in ids)


def test_solve_uses_long_run_id_in_every_filename(tmp_path: Path):
    res = tmp_path / "results"
    run = solve(get_task("cartpole_balance"), ScriptedAgent(), 1, tmp_path / "runs", res, render=False)
    assert re.fullmatch(r"[0-9a-f]{16}", run.run_id)
    [saved] = res.glob("*.json")
    assert saved.stem.endswith(run.run_id)
    assert (res / "controllers" / f"{saved.stem}.py").is_file()
    assert RunResult.from_json(saved.read_text()) == run


def test_old_8_hex_results_still_load(tmp_path: Path):
    src = sorted(p for p in LEGACY.glob("*.json"))
    assert src, "repo ships legacy results"
    res = tmp_path / "results"
    res.mkdir()
    for p in src:
        assert re.search(r"_[0-9a-f]{8}\.json$", p.name)
        shutil.copy(p, res / p.name)
        run = RunResult.from_json(p.read_text())
        assert len(run.run_id) == 8
        assert run.provenance is None and run.chain is None  # old results: new fields default to None
    runs = load_results(res)
    assert len(runs) == len(src)
    assert {len(r.run_id) for r in runs} == {8}
    old = runs[0]
    assert find_completed_result(res, agent=old.agent, model=old.model, task=old.task, commit=old.git_commit,
                                 trial=old.trial) is not None or not old.solved


def test_mixed_old_and_new_ids_coexist(tmp_path: Path):
    res = tmp_path / "results"
    run = solve(get_task("cartpole_balance"), ScriptedAgent(), 1, tmp_path / "runs", res, render=False)
    old = next(p for p in LEGACY.glob("*_scripted_cartpole_balance_*.json"))
    shutil.copy(old, res / old.name)
    ids = {r.run_id for r in load_results(res)}
    assert run.run_id in ids and len(ids) == 2
