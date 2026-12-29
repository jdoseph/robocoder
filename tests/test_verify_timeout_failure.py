"""#142: a seed stored as failed by a reply deadline (safety_watchdog, step_timeout) can meet it on the re-run. Verify then replays it
to the recorded step, where the controller must miss a deadline 4 times as short, and compares the whole outcome. Real row
68ef8e4927a04757: its attempt 2 controller plans for about 0.7 s of CPU in its first call, against a watchdog of 0.5 s."""
import gzip
import json
import shutil
from dataclasses import replace

import pytest

import robocoder.episode as ep
from robocoder import chain as C
from robocoder.sandbox import ControllerProcess
from robocoder.tasks import get_task
from robocoder.taskversion import task_hash
from robocoder.types import RunResult
from robocoder.verify import HASHES, verify_result
from tests.test_verify_relaxed import PATIENT_S, ROW, ROWS, slow_host, tamper  # noqa: F401  (slow_host is a fixture)

PLAN = 'if "cmd" not in _state:'
ROUNDING = "not bit-exact on this host"  # the note of #143


@pytest.fixture
def fast_host(monkeypatch):
    """A host on which every controller meets the normal and the relaxed deadline, whatever the speed of this one. The short
    deadline that verify sets at the recorded step comes later and stays."""
    class Fast(ControllerProcess):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.step_timeout = self.step_wall_backstop = PATIENT_S

    monkeypatch.setattr(ep, "ControllerProcess", Fast)


@pytest.fixture
def row(tmp_path):
    run = RunResult.from_json(next(ROWS.glob(f"*_{ROW}.json")).read_text())
    if task_hash(get_task(run.task)) != run.task_hash:
        pytest.skip("so101_reach changed since the round")
    shutil.copytree(ROWS / "replays" / ROW, tmp_path / "r" / "replays" / ROW)
    return run, tmp_path / "r"


def edit_seed(run, res, n, seed, **changes):
    """Change the stored outcome of one seed of attempt n and recompute every hash and derived field, as a forger would."""
    entries = list(run.chain["attempts"])
    f = res / entries[n - 1]["replay_file"]
    b = json.loads(gzip.decompress(f.read_bytes()))
    seeds = b["report"]["seeds"]
    seeds[seed].update(changes)
    b["report_sha256"] = C.sha256_hex(C.canonical(b["report"]))
    blob = C.encode_bundle(b)
    f.write_bytes(blob)
    entries[n - 1] = {**entries[n - 1], "report_sha256": b["report_sha256"], "replay_sha256": C.sha256_hex(blob)}
    a = replace(run.attempts[n - 1], score=sum(s["score"] for s in seeds) / len(seeds),
                failure_reasons=sorted({s["failure_reason"] for s in seeds if s["failure_reason"]}))
    attempts = [a if x.attempt == n else x for x in run.attempts]
    run = replace(run, attempts=attempts, score=attempts[-1].score)
    out = replace(run, chain=C.build_chain(run.run_id, run.task_hash, entries, C.result_digest(run)))
    assert C.verify_chain(out, res) == []
    return out


def about(lines, where):
    return [x for x in lines if where in x]


def test_real_row_whose_stored_watchdog_failures_meet_the_deadline_verifies_with_a_note(row, fast_host, tmp_path):
    run, res = row
    rep = verify_result(run, res)
    assert rep.status == "VERIFIED", rep.problems
    assert rep.seeds_replayed == 9
    for seed in (0, 1):
        [note] = [n for n in about(rep.notes, f"attempt 2 seed {seed}") if ROUNDING not in n]
        assert "stored as safety_watchdog at step 0" in note and "taken from the record" in note
    # Seed 2 is a stored pass that passes here too. It gets a note only on a CPU that rounds differently (#143), and only that one.
    ctrl = tmp_path / "controller.py"
    ctrl.write_text(run.attempts[1].controller_code)
    s = ep.run_episode(get_task(run.task), ctrl, 2, False, tmp_path / "seed_2")
    assert s.passed, s.message
    bundle = json.loads(gzip.decompress((res / run.chain["attempts"][1]["replay_file"]).read_bytes()))
    exact = all(bundle["seeds"]["2"][key] == getattr(s, key) for key in HASHES)
    notes = about(rep.notes, "attempt 2 seed 2")
    assert len(notes) == (0 if exact else 1) and all(ROUNDING in n for n in notes), notes


def test_controller_that_answers_at_once_cannot_be_behind_a_watchdog_failure(row, fast_host):
    """At step 0 the hashes cover only the first observation, so they agree here. The time of the reply gives it away."""
    run, res = row
    rep = verify_result(tamper(run, res, PLAN, "return [0.0] * 6\n    " + PLAN), res)
    assert rep.status == "MISMATCH"
    for seed in (0, 1):
        assert any("does not miss" in p for p in about(rep.problems, f"attempt 2 seed {seed}")), rep.problems


def test_tampered_controller_that_is_as_slow_is_caught_by_the_seed_that_ran(row, fast_host):
    run, res = row
    rep = verify_result(tamper(run, res, "MAX_STEP = 0.04 ", "MAX_STEP = 0.039 "), res)
    assert rep.status == "MISMATCH" and about(rep.problems, "attempt 2 seed 2")


@pytest.mark.parametrize("changes", [
    {"score": 0.9}, {"steps": 3}, {"steps": None}, {"steps": 10**9}, {"failure_reason": "step_timeout"}, {"passed": True},
], ids=str)
def test_every_outcome_field_of_the_record_must_be_what_a_missed_deadline_gives(row, fast_host, changes):
    run, res = row
    rep = verify_result(edit_seed(run, res, 2, 0, **changes), res)
    assert rep.status == "MISMATCH" and about(rep.problems, "attempt 2 seed 0"), rep.problems


def test_forged_score_is_mismatch_also_when_the_rerun_misses_the_deadline(row, slow_host, monkeypatch):
    run, res = row
    real = ep.task_safety_config
    monkeypatch.setattr(ep, "task_safety_config", lambda t: replace(real(t), watchdog_s=0.2))  # a slower host
    rep = verify_result(run, res)
    assert rep.status == "VERIFIED", rep.problems
    rep = verify_result(edit_seed(run, res, 2, 0, score=0.9), res)
    assert rep.status == "MISMATCH" and about(rep.problems, "attempt 2 seed 0"), rep.problems


def test_seed_that_ran_cannot_be_relabelled_as_a_watchdog_failure(row, fast_host):
    """Attempt 3 solved the row. Its replies take milliseconds, so no step of it can have missed the deadline."""
    run, res = row
    rep = verify_result(edit_seed(run, res, 3, 0, passed=False, failure_reason="safety_watchdog", score=0.0), res)
    assert rep.status == "MISMATCH" and any("ends with no failure" in p for p in about(rep.problems, "attempt 3 seed 0")), rep.problems


# ---- a stop after step 0, on a task without a safety envelope ----
SLOW_AT_5 = """
n = 0

def control(obs, t):
    global n
    n += 1
    if n == 6:
        sum(range(100_000_000))
    return [GAIN * n]
"""


@pytest.fixture(scope="module")
def late(tmp_path_factory):
    from robocoder.agents import ScriptedAgent
    from robocoder.loop import solve

    class Late(ScriptedAgent):
        def write_controller(self, workdir, prompt):
            (workdir / "controller.py").write_text(SLOW_AT_5.replace("GAIN", "0.01"))
            return super().write_controller(workdir, prompt)

    d = tmp_path_factory.mktemp("late")
    run = solve(get_task("cartpole_balance"), Late(), 1, d / "runs", d / "results", render=False)
    assert run.attempts[0].failure_reasons == ["step_timeout"]
    return run, d / "results"


def test_step_timeout_after_some_steps_verifies_with_a_note(late, fast_host):
    rep = verify_result(*late)
    assert rep.status == "VERIFIED", rep.problems
    assert len(about(rep.notes, "stored as step_timeout at step 5")) == 3


def test_step_timeout_with_other_actions_before_the_stop_is_mismatch(late, fast_host, tmp_path):
    run, src = late
    shutil.copytree(src, tmp_path / "r")
    code = run.attempts[0].controller_code.replace("0.01 * n", "0.011 * n")
    [entry] = run.chain["attempts"]
    f = tmp_path / "r" / entry["replay_file"]
    b = json.loads(gzip.decompress(f.read_bytes()))
    b.update(controller=code, controller_sha256=C.sha256_hex(code))
    b["report"]["controller_sha256"] = C.sha256_hex(code)
    b["report_sha256"] = C.sha256_hex(C.canonical(b["report"]))
    blob = C.encode_bundle(b)
    f.write_bytes(blob)
    entry = {**entry, "controller_sha256": b["controller_sha256"], "report_sha256": b["report_sha256"], "replay_sha256": C.sha256_hex(blob)}
    run = replace(run, attempts=[replace(run.attempts[0], controller_code=code)])
    run = replace(run, chain=C.build_chain(run.run_id, run.task_hash, [entry], C.result_digest(run)))
    assert C.verify_chain(run, tmp_path / "r") == []
    rep = verify_result(run, tmp_path / "r")
    assert rep.status == "MISMATCH"
    assert any("differs: trajectory_sha256, action_log_sha256" in p for p in about(rep.problems, "attempt 1 seed 0")), rep.problems
