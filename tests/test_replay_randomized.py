"""Issue #15: replaying a domain-randomized (held-out) episode must verify bit-exact, not falsely diverge."""
import dataclasses
import shutil
from pathlib import Path

import pytest

from robocoder import replay as rp
from robocoder.episode import evaluate, run_episode
from robocoder.heldout import derive_heldout_seeds
from robocoder.randomize import nominal_params
from robocoder.replay_record import dump_json, load_json
from robocoder.tasks import get_task
from robocoder.types import EpisodeReport


def _record(tmp_path: Path, name: str, count: int) -> Path:
    t = get_task(name)
    seeds = derive_heldout_seeds(t.name, "x", "r1", count=count)
    out = tmp_path / name
    evaluate(t, t.reference_path, seeds, out, render=False, rand_salt="x")
    return out


@pytest.mark.parametrize("name,count", [("cartpole_balance", 4), ("block_push", 2), ("pick_place", 2)])
def test_randomized_replay_verifies(tmp_path, name, count):
    out = _record(tmp_path, name, count)
    report = EpisodeReport.from_json((out / "report.json").read_text())
    assert all(s.randomization for s in report.seeds)
    results = rp.replay(out, write=False)
    assert [r.status for r in results] == ["verified"] * count, [r.differences for r in results]
    assert all(r.mode == "bit-exact" for r in results)
    assert rp.summarize(results)["status"] == "verified"


def test_forced_latency_and_physics_verify(tmp_path):
    t = get_task("cartpole_balance")
    params = {**nominal_params(), "body_mass_scale": 1.05, "joint_damping_scale": 1.15, "actuator_gain_scale": 0.92,
              "latency_steps": 1}
    res = run_episode(t, t.reference_path, 5, False, tmp_path / "seed_5", randomization=params)
    report = EpisodeReport(task=t.name, controller_sha256="", passed=res.passed, seeds=[res], wall_seconds=0,
                           isolation="none", task_version=t.version, task_hash=__import__("robocoder.taskversion", fromlist=["x"]).task_hash(t))
    (tmp_path / "report.json").write_text(report.to_json())
    (r,) = rp.replay(tmp_path, write=False)
    assert r.status == "verified", r.differences


def test_tampered_randomized_log_still_diverges(tmp_path):
    out = _record(tmp_path, "cartpole_balance", 2)
    seed_dir = next(p for p in sorted(out.glob("seed_*")))
    f = seed_dir / "replay.json.gz"
    data = load_json(f)
    data["actions"][30][0] += 1.0
    dump_json(f, data)
    results = rp.replay(out, write=False)
    bad = [r for r in results if r.status == "diverged"]
    assert len(bad) == 1 and bad[0].tampered
    assert any(r.status == "verified" for r in results)


def test_tampered_randomization_params_diverge(tmp_path):
    out = _record(tmp_path, "cartpole_balance", 1)
    report = EpisodeReport.from_json((out / "report.json").read_text())
    s0 = report.seeds[0]
    report.seeds[0] = dataclasses.replace(s0, randomization={**s0.randomization, "body_mass_scale": 2.0, "latency_steps": 0})
    (out / "report.json").write_text(report.to_json())
    (r,) = rp.replay(out, write=False)
    assert r.status == "diverged"
