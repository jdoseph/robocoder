"""#143: the hashes of a row cover exact floating-point values, and glibc, numpy and OpenBLAS pick their maths routines by CPU. On
another CPU an honest row differs in the last bits. Verify then drives the simulation with the recorded actions and accepts
the seed, with a note, only if every stored observation and every answer of the controller stays within CLOSE_TOL of the record.

The other CPU is simulated by switching routines off, in a child process because glibc reads the variable when it starts."""
import gzip
import json
import os
import shutil
import subprocess
import sys
from dataclasses import replace

import pytest

from robocoder import chain as C
from robocoder.chain import SAMPLE_OBS_MAX
from robocoder.episode import run_episode
from robocoder.replay_record import action_log_hash, load_json
from robocoder.tasks import get_task
from robocoder.verify import verify_result
from tests.test_verify_relaxed import ROW, tamper
from tests.test_verify_seed_outcome import FAILED_SEED, real, unsolved  # noqa: F401  (unsolved is a fixture)
from tests.test_verify_timeout_failure import about, edit_seed

OTHER_LIBM = "glibc.cpu.hwcaps=-FMA,-AVX2,-FMA4"
NOTE = "#143"


def reseal(run, res, n, change):
    """change(bundle) edits the bundle of attempt n; every hash is then recomputed, as a forger would."""
    entries = list(run.chain["attempts"])
    f = res / entries[n - 1]["replay_file"]
    b = json.loads(gzip.decompress(f.read_bytes()))
    change(b)
    b["report_sha256"] = C.sha256_hex(C.canonical(b["report"]))
    blob = C.encode_bundle(b)
    f.write_bytes(blob)
    entries[n - 1] = {**entries[n - 1], "report_sha256": b["report_sha256"], "replay_sha256": C.sha256_hex(blob)}
    out = replace(run, chain=C.build_chain(run.run_id, run.task_hash, entries, C.result_digest(run)))
    assert C.verify_chain(out, res) == []
    return out


def edit_trajectory(what, step, delta, seed=1, keep="full"):
    """Move one recorded value and rehash. keep: the truncation level of the seed in the bundle."""
    def change(b):
        rec = b["seeds"][str(seed)]
        r = rec["replay"]
        r[what][step][0] += delta
        rehash(b, seed)
        truncate(b, seed, keep)
    return change


def rehash(b, seed):
    rec = b["seeds"][str(seed)]
    prev = C.CHAIN_SEED
    for k, o in enumerate(rec["replay"]["obs"]):
        prev = C.chain_link(prev, o, rec["replay"]["actions"][k] if k < len(rec["replay"]["actions"]) else None)
    rec.update(trajectory_sha256=prev.hex(), action_log_sha256=action_log_hash(rec["replay"]["actions"]))
    s = next(x for x in b["report"]["seeds"] if x["seed"] == seed)
    s.update(trajectory_sha256=rec["trajectory_sha256"], action_log_sha256=rec["action_log_sha256"])


def truncate(b, seed, keep):
    r = b["seeds"][str(seed)]["replay"]
    if keep == "full":
        return
    obs = r.pop("obs")
    r.pop("chain", None)
    if keep == "sampled":
        stride = max(1, -(-len(obs) // SAMPLE_OBS_MAX))
        idx = list(range(0, len(obs), stride))
        r["obs_sample"] = {"stride": stride, "steps": idx, "obs": [obs[i] for i in idx]}
    else:
        r.pop("actions")


@pytest.mark.parametrize("keep", ["full", "sampled"])
@pytest.mark.parametrize("what", ["obs", "actions"])
def test_rounding_differences_are_accepted_with_a_note(tmp_path, what, keep):
    run, res = real(FAILED_SEED, tmp_path)
    rep = verify_result(reseal(run, res, 1, edit_trajectory(what, 40, 1e-9, keep=keep)), res)
    assert rep.status == "VERIFIED", rep.problems
    assert any(NOTE in n and "not bit-exact" in n for n in about(rep.notes, "attempt 1 seed 1")), rep.notes


@pytest.mark.parametrize("keep", ["full", "sampled"])
@pytest.mark.parametrize("what", ["obs", "actions"])
def test_tampered_trajectory_is_mismatch_through_the_fallback(tmp_path, what, keep):
    run, res = real(FAILED_SEED, tmp_path)
    rep = verify_result(reseal(run, res, 1, edit_trajectory(what, 40, 1e-3, keep=keep)), res)
    assert rep.status == "MISMATCH"
    said = about(rep.problems, "attempt 1 seed 1")
    assert any("differs on re-run" in p for p in said) and any("more than rounding explains" in p for p in said), rep.problems


@pytest.mark.parametrize("stalls,status", [(1, "VERIFIED"), (99, "MISMATCH")])
def test_host_stall_in_the_guided_rerun_is_run_again(tmp_path, monkeypatch, stalls, status):
    """Seen on row d705d19512d04990: a stall failed a step of a few milliseconds even with 10 times the deadline."""
    import robocoder.episode as ep
    from robocoder.sandbox import ControllerFailure, ControllerProcess

    guided, plain = [], ep.run_episode

    class Stalled(ControllerProcess):
        def step(self, obs, t):
            raise ControllerFailure("step_timeout", "stalled")

    def run_episode(*args, **kwargs):
        with monkeypatch.context() as m:
            if kwargs.get("guide") is not None:
                guided.append(1)
                if len(guided) <= stalls:
                    m.setattr(ep, "ControllerProcess", Stalled)
            return plain(*args, **kwargs)

    monkeypatch.setattr(ep, "run_episode", run_episode)
    run, res = real(FAILED_SEED, tmp_path)
    rep = verify_result(reseal(run, res, 1, edit_trajectory("obs", 40, 1e-9)), res)
    assert rep.status == status, rep.problems


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 1e300], ids=str)
@pytest.mark.parametrize("keep", ["full", "sampled"])
@pytest.mark.parametrize("at", [0, -1])
def test_stored_value_that_is_no_number_is_not_close(tmp_path, monkeypatch, at, keep, value):
    """max() skips a NaN that does not come first. encode_bundle refuses NaN, but a forger's own writer does not."""
    def change(b):
        b["seeds"]["1"]["replay"]["obs"][40][at] = value
        rehash(b, 1)
        truncate(b, 1, keep)
    monkeypatch.setattr(C, "encode_bundle", lambda b: gzip.compress(json.dumps(b).encode()))
    run, res = real(FAILED_SEED, tmp_path)
    rep = verify_result(reseal(run, res, 1, change), res)
    assert rep.status == "MISMATCH" and any("more than rounding explains" in p for p in rep.problems), rep.problems


def test_bundle_that_keeps_only_hashes_needs_bit_equality(tmp_path):
    run, res = real(FAILED_SEED, tmp_path)
    rep = verify_result(reseal(run, res, 1, edit_trajectory("obs", 40, 1e-9, keep="hashes_only")), res)
    assert rep.status == "MISMATCH" and any("only the hashes" in p for p in rep.problems), rep.problems


def test_made_up_trajectory_hash_of_a_sampled_bundle_is_mismatch(unsolved, tmp_path):
    """Every stored value is bit-equal to the re-run, so rounding cannot explain another hash. The row is recorded here: on
    another CPU nothing else would tell, because a sampled bundle does not hold what the hash covers."""
    def change(b):
        truncate(b, 1, "sampled")
        b["seeds"]["1"]["trajectory_sha256"] = "0" * 64
    run, src = unsolved
    res = tmp_path / "r"
    shutil.copytree(src, res)
    rep = verify_result(reseal(run, res, 1, change), res)
    assert rep.status == "MISMATCH" and any("trajectory_sha256 differs" in p for p in about(rep.problems, "attempt 1 seed 1")), rep.problems


def test_action_log_hash_must_be_that_of_the_stored_actions(tmp_path):
    def change(b):
        b["seeds"]["1"]["action_log_sha256"] = "0" * 64
    run, res = real(FAILED_SEED, tmp_path)
    rep = verify_result(reseal(run, res, 1, change), res)
    assert rep.status == "MISMATCH" and any("do not hash" in p for p in rep.problems), rep.problems


@pytest.mark.parametrize("change", [
    lambda r: r["obs_sample"].update(steps=[0] * len(r["obs_sample"]["steps"])),
    lambda r: r["obs_sample"].update(steps=[0], obs=r["obs_sample"]["obs"][:1]),
    lambda r: r.pop("obs_sample"),
], ids=["steps", "fewer", "none"])
def test_sampled_bundle_must_hold_the_official_samples(tmp_path, change):
    def edit(b):
        edit_trajectory("actions", 40, 1e-9, keep="sampled")(b)
        change(b["seeds"]["1"]["replay"])
    run, res = real(FAILED_SEED, tmp_path)
    rep = verify_result(reseal(run, res, 1, edit), res)
    assert rep.status == "MISMATCH" and about(rep.problems, "attempt 1 seed 1"), rep.problems


def test_outcome_must_come_from_the_controller_alone_not_from_the_recorded_actions(unsolved, tmp_path):
    """The recorded actions of a solving controller are put behind one that does nothing."""
    run, src = unsolved
    shutil.copytree(src, tmp_path / "r")
    task = get_task(run.task)
    good = run_episode(task, task.reference_path, 0, False, tmp_path / "good")
    assert good.passed
    rp = load_json(tmp_path / "good" / "replay.json.gz")

    def change(b):
        b["seeds"]["0"]["replay"].update(obs=rp["obs"], actions=rp["actions"])
        rehash(b, 0)
    forged = edit_seed(run, tmp_path / "r", 1, 0, passed=True, failure_reason=None, steps=good.steps, score=1.0)
    rep = verify_result(reseal(forged, tmp_path / "r", 1, change), tmp_path / "r")
    assert rep.status == "MISMATCH" and any("stored passed=True" in p for p in rep.problems), rep.problems


# ---- the reproduction of the issue: the row was recorded with the FMA routines, the re-run has none ----
CHILD = """
import sys
from pathlib import Path
from robocoder.types import RunResult
from robocoder.verify import verify_result
rep = verify_result(RunResult.from_json(Path(sys.argv[1]).read_text()), Path(sys.argv[2]))
print(rep.status, sum("#143" in n for n in rep.notes), rep.problems)
"""


def verify_without_fma(run, res):
    f = res / "row.json"
    f.write_text(run.to_json())
    p = subprocess.run([sys.executable, "-c", CHILD, str(f), str(res)], env={**os.environ, "GLIBC_TUNABLES": OTHER_LIBM},
                       capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stderr
    status, notes, problems = p.stdout.split(" ", 2)
    return status, int(notes), problems


@pytest.mark.parametrize("run_id", [FAILED_SEED, "7a4d2c29ed604e3b", ROW])
def test_honest_real_row_verifies_with_other_maths_routines(tmp_path, run_id):
    status, _, problems = verify_without_fma(*real(run_id, tmp_path))
    assert status == "VERIFIED", problems


def test_tampered_real_row_is_mismatch_with_other_maths_routines(tmp_path):
    run, res = real(ROW, tmp_path)
    status, _, problems = verify_without_fma(tamper(run, res, "MAX_STEP = 0.04 ", "MAX_STEP = 0.039 "), res)
    assert status == "MISMATCH" and "attempt 2 seed 2" in problems, problems


def test_forged_score_is_mismatch_with_other_maths_routines(tmp_path):
    run, res = real(FAILED_SEED, tmp_path)
    status, _, problems = verify_without_fma(edit_seed(run, res, 1, 0, score=0.1), res)
    assert status == "MISMATCH" and "stored score=0.1" in problems, problems
