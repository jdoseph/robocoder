"""#140: a stored pass whose re-run hits a real-time limit is run once more with relaxed limits, and accepted only if both
hashes equal the stored ones. Real row 68ef8e4927a04757 (so101_reach, round r20261228): the first call of the attempt 2
controller plans for about 0.7 s of CPU, so its stored pass on seed 2 trips the 0.5 s watchdog on most hosts."""
import gzip
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

import robocoder.episode as ep
from robocoder import chain as C
from robocoder.sandbox import ControllerFailure, ControllerProcess
from robocoder.tasks import get_task
from robocoder.taskversion import task_hash
from robocoder.types import RunResult
from robocoder.verify import verify_result

ROWS = Path(__file__).parent / "fixtures" / "round_r20261228_bf34d87"
ROW = "68ef8e4927a04757"


@pytest.fixture(scope="session")
def same_maths(tmp_path_factory):
    """#143: on some CPUs glibc picks other maths routines, and no stored hash of the row can be reproduced there. Checked without
    verify, on a seed far from any time limit, so that a fault of verify still fails the tests."""
    run = RunResult.from_json(next(ROWS.glob(f"*_{ROW}.json")).read_text())
    b = json.loads(gzip.decompress((ROWS / "replays" / ROW / "attempt_1.json.gz").read_bytes()))
    d = tmp_path_factory.mktemp("maths")
    (d / "controller.py").write_text(b["controller"])
    r = ep.run_episode(get_task(run.task), d / "controller.py", 0, False, d / "seed_0", wall_scale=10, deadline_scale=10)
    if task_hash(get_task(run.task)) == run.task_hash and r.passed and r.trajectory_sha256 != b["seeds"]["0"]["trajectory_sha256"]:
        pytest.skip("this CPU does not reproduce the row bit by bit (#143)")


@pytest.fixture
def row(same_maths, tmp_path, monkeypatch):
    run = RunResult.from_json(next(ROWS.glob(f"*_{ROW}.json")).read_text())
    if task_hash(get_task(run.task)) != run.task_hash:
        pytest.skip("so101_reach changed since the round")
    shutil.copytree(ROWS / "replays" / ROW, tmp_path / "r" / "replays" / ROW)
    # A tighter watchdog stands in for a slower host, so that a fast one trips it too (task_hash reads the file, not this).
    real = ep.task_safety_config
    monkeypatch.setattr(ep, "task_safety_config", lambda t: replace(real(t), watchdog_s=0.2))
    return run, tmp_path / "r"


def tamper(run, res, old, new):
    """Replace code in the attempt 2 controller of the row and its bundle and recompute every hash, as a forger would."""
    code = run.attempts[1].controller_code
    assert old in code
    code = code.replace(old, new, 1)
    entries = list(run.chain["attempts"])
    f = res / entries[1]["replay_file"]
    b = json.loads(gzip.decompress(f.read_bytes()))
    b.update(controller=code, controller_sha256=C.sha256_hex(code))
    b["report"]["controller_sha256"] = C.sha256_hex(code)
    b["report_sha256"] = C.sha256_hex(C.canonical(b["report"]))
    blob = C.encode_bundle(b)
    f.write_bytes(blob)
    entries[1] = {**entries[1], "controller_sha256": b["controller_sha256"], "report_sha256": b["report_sha256"], "replay_sha256": C.sha256_hex(blob)}
    run = replace(run, attempts=[run.attempts[0], replace(run.attempts[1], controller_code=code), *run.attempts[2:]])
    out = replace(run, chain=C.build_chain(run.run_id, run.task_hash, entries, C.result_digest(run)))
    assert C.verify_chain(out, res) == []
    return out


def test_real_row_that_trips_the_watchdog_on_the_rerun_verifies(row):
    rep = verify_result(*row)
    assert rep.status == "VERIFIED", rep.problems
    assert rep.seeds_replayed == 9
    notes = [n for n in rep.notes if "safety_watchdog" in n]
    assert any("attempt 2 seed 2" in n and "deadline" in n for n in notes)
    assert not any("attempt 2 seed 0" in n or "attempt 2 seed 1" in n for n in notes)  # stored failures get no second chance


def test_tampered_controller_that_passes_only_with_the_relaxed_limit_is_mismatch(row):
    run, res = row
    rep = verify_result(tamper(run, res, "MAX_STEP = 0.04 ", "MAX_STEP = 0.039 "), res)
    assert rep.status == "MISMATCH"
    said = [p for p in rep.problems if "relaxed" in p]
    assert len(said) == 1 and "attempt 2 seed 2" in said[0] and "passed=True" in said[0], rep.problems
    assert "trajectory_sha256" in said[0] and "action_log_sha256" in said[0]


def test_known_limit_a_slow_controller_with_true_hashes_is_accepted_with_a_note(row):
    """The documented trade-off: extra work that changes no action keeps both hashes, so only the note tells."""
    run, res = row
    rep = verify_result(tamper(run, res, 'if "cmd" not in _state:', 'if "cmd" not in _state:\n        sum(range(3_000_000))'), res)
    assert rep.status == "VERIFIED", rep.problems
    assert any("attempt 2 seed 2" in n and "taken from the record" in n for n in rep.notes)


def test_tampered_controller_that_hangs_is_mismatch(row):
    run, res = row
    rep = verify_result(tamper(run, res, 'if "cmd" not in _state:', 'if "cmd" not in _state:\n        while True: pass\n    if "cmd" not in _state:'), res)
    assert rep.status == "MISMATCH"
    assert any("relaxed" in p and "passed=False" in p for p in rep.problems), rep.problems


@pytest.fixture(scope="module")
def cartpole(tmp_path_factory):
    from robocoder.agents import ScriptedAgent
    from robocoder.loop import solve

    task = get_task("cartpole_balance")

    class ReferenceAgent(ScriptedAgent):
        def write_controller(self, workdir, prompt):
            (workdir / "controller.py").write_text(task.reference_path.read_text())
            return super().write_controller(workdir, prompt)

    d = tmp_path_factory.mktemp("relaxed")
    run = solve(task, ReferenceAgent(), 1, d / "runs", d / "results", render=False)
    assert run.solved
    return run, d / "results"


@pytest.mark.parametrize("reason,relaxed_runs", [("wall_timeout", True), ("step_timeout", True), ("controller_exception", False)])
def test_only_real_time_limits_are_relaxed_and_the_cpu_limit_of_the_episode_stays(cartpole, monkeypatch, reason, relaxed_runs):
    relaxed = []

    class Slow(ControllerProcess):
        def step(self, obs, t):
            if self.wall_scale < 10:
                raise ControllerFailure(reason, "too slow")
            if t == 0:
                relaxed.append((self.cpu_limit, self.wall_limit, self.step_timeout, self.step_wall_backstop))
            return super().step(obs, t)

    monkeypatch.setattr(ep, "ControllerProcess", Slow)
    run, res = cartpole
    rep = verify_result(run, res)
    limit = ep.wall_limit_for(get_task(run.task))
    assert relaxed == ([(limit, 10 * limit, 5.0, 5.0)] * 3 if relaxed_runs else [])  # three stored passes; wall_scale stretches the backstop to 50 s
    assert len([n for n in rep.notes if reason in n]) == len(relaxed)
    assert any("re-run passed=False" in p for p in rep.problems) is not relaxed_runs
