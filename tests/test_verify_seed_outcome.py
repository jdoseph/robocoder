"""#144: everything a bundle says about the outcome of a seed (passed, failure_reason, steps, score) must come out of the re-run.
Before, a forger could raise the partial score of a failed seed, recompute every hash, and the row still read VERIFIED."""
import gzip
import json
import shutil

import pytest

from robocoder.tasks import get_task
from robocoder.taskversion import task_hash
from robocoder.types import RunResult
from robocoder.verify import verify_result
from tests.test_verify_relaxed import ROWS
from tests.test_verify_timeout_failure import about, edit_seed

FAILED_SEED = "7bd9bfa75924416e"  # arm_reach, attempt 1 seed 0: safety_workspace at step 17, score 0


def real(run_id, tmp_path):
    run = RunResult.from_json(next(ROWS.glob(f"*_{run_id}.json")).read_text())
    if task_hash(get_task(run.task)) != run.task_hash:
        pytest.skip(f"{run.task} changed since the round")
    shutil.copytree(ROWS / "replays" / run_id, tmp_path / "r" / "replays" / run_id)
    return run, tmp_path / "r"


@pytest.mark.parametrize("seed,key,value", [
    (0, "score", 0.1), (0, "score", 1e-4), (0, "failure_reason", "timeout"), (0, "steps", 18), (0, "steps", None), (1, "score", 0.5),
])
def test_forged_outcome_of_an_ordinary_seed_of_a_real_row_is_mismatch(tmp_path, seed, key, value):
    run, res = real(FAILED_SEED, tmp_path)
    rep = verify_result(edit_seed(run, res, 1, seed, **{key: value}), res)
    assert rep.status == "MISMATCH"
    assert any(f"stored {key}=" in p for p in about(rep.problems, f"attempt 1 seed {seed}")), rep.problems


@pytest.fixture(scope="module")
def unsolved(tmp_path_factory):
    """One attempt, not solved: the score of its seeds is the score of the row on the leaderboard."""
    from robocoder.agents import ScriptedAgent
    from robocoder.loop import solve

    class Idle(ScriptedAgent):
        def write_controller(self, workdir, prompt):
            (workdir / "controller.py").write_text("def control(obs, t):\n    return [0.0]\n")
            return super().write_controller(workdir, prompt)

    d = tmp_path_factory.mktemp("unsolved")
    run = solve(get_task("cartpole_balance"), Idle(), 1, d / "runs", d / "results", render=False)
    assert not run.solved and verify_result(run, d / "results").status == "VERIFIED"
    return run, d / "results"


def test_forged_score_cannot_raise_an_unsolved_row_on_the_leaderboard(unsolved, tmp_path):
    run, src = unsolved
    shutil.copytree(src, tmp_path / "r")
    forged = edit_seed(run, tmp_path / "r", 1, 0, score=0.98)
    assert forged.score > run.score + 0.1
    rep = verify_result(forged, tmp_path / "r")
    assert rep.status == "MISMATCH" and any("stored score=0.98" in p for p in about(rep.problems, "attempt 1 seed 0")), rep.problems


def test_forged_score_of_a_stored_wall_timeout_is_mismatch(unsolved, tmp_path):
    from robocoder import chain as C
    from robocoder.replay_record import ReplayRecorder, action_log_hash

    run, src = unsolved
    shutil.copytree(src, tmp_path / "r")
    f = tmp_path / "r" / run.chain["attempts"][0]["replay_file"]
    b = json.loads(gzip.decompress(f.read_bytes()))
    rec = b["seeds"]["0"]
    rr = ReplayRecorder()
    rr.obs, rr.actions = rec["replay"]["obs"][:10], rec["replay"]["actions"][:9]
    rec["replay"].update(obs=rr.obs, actions=rr.actions)
    rec.update(trajectory_sha256=rr.chain()[-1], action_log_sha256=action_log_hash(rr.actions))
    f.write_bytes(C.encode_bundle(b))
    cut = dict(passed=False, failure_reason="wall_timeout", steps=9)
    honest = edit_seed(run, tmp_path / "r", 1, 0, score=0.0, **cut)
    assert verify_result(honest, tmp_path / "r").status == "VERIFIED"
    rep = verify_result(edit_seed(honest, tmp_path / "r", 1, 0, score=0.9), tmp_path / "r")
    assert rep.status == "MISMATCH" and any("stored score=0.9" in p for p in about(rep.problems, "attempt 1 seed 0")), rep.problems
