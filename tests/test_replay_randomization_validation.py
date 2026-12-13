"""Issue #27: replay must validate recorded randomization against the task's randomize.toml and keep the tampered flag."""
import dataclasses
from pathlib import Path

import pytest

from robocoder import replay as rp
from robocoder.episode import evaluate
from robocoder.heldout import derive_heldout_seeds
from robocoder.randomize import PARAM_KEYS, load_config
from robocoder.replay_record import dump_json, load_json
from robocoder.tasks import get_task
from robocoder.types import EpisodeReport

TASK = "cartpole_balance"


def _record(tmp_path: Path, count: int = 1) -> Path:
    t = get_task(TASK)
    seeds = derive_heldout_seeds(t.name, "x", "r1", count=count)
    out = tmp_path / TASK
    evaluate(t, t.reference_path, seeds, out, render=False, rand_salt="x")
    return out


def _edit(out: Path, fn):
    """Replace seed 0's recorded randomization with fn(old) and rewrite report.json."""
    report = EpisodeReport.from_json((out / "report.json").read_text())
    s0 = report.seeds[0]
    report.seeds[0] = dataclasses.replace(s0, randomization=fn(dict(s0.randomization)))
    (out / "report.json").write_text(report.to_json())


def _tamper_log(out: Path):
    f = next(iter(sorted(out.glob("seed_*")))) / "replay.json.gz"
    data = load_json(f)
    data["actions"][30][0] += 1.0
    dump_json(f, data)


def _replay1(out):
    (r,) = rp.replay(out, write=False)
    return r


def test_honest_randomized_replay_still_verifies(tmp_path):
    out = _record(tmp_path)
    assert _replay1(out).status == "verified"


@pytest.mark.parametrize("key,value", [("joint_damping_scale", 1e6), ("latency_steps", 500),
                                       ("body_mass_scale", 1e-9), ("actuator_gain_scale", float("inf"))])
def test_out_of_range_param_diverges_and_is_named(tmp_path, key, value):
    out = _record(tmp_path)
    _edit(out, lambda p: {**p, key: value})
    r = _replay1(out)
    assert r.status == "diverged"
    assert any(key in d for d in r.differences), r.differences


def test_disabled_randomization_diverges(tmp_path, monkeypatch):
    out = _record(tmp_path)
    monkeypatch.setattr(rp, "load_config", lambda task: None, raising=False)
    r = _replay1(out)
    assert r.status == "diverged"
    assert any("random" in d for d in r.differences), r.differences


def test_unknown_key_diverges(tmp_path):
    out = _record(tmp_path)
    _edit(out, lambda p: {**p, "mass_scale": 2.0})
    r = _replay1(out)
    assert r.status == "diverged" and any("mass_scale" in d for d in r.differences)


@pytest.mark.parametrize("key", PARAM_KEYS)
def test_missing_key_diverges(tmp_path, key):
    out = _record(tmp_path)
    _edit(out, lambda p: {k: v for k, v in p.items() if k != key})
    r = _replay1(out)
    assert r.status == "diverged" and any(key in d for d in r.differences), r.differences


def test_negative_sensor_noise_diverges(tmp_path):
    out = _record(tmp_path)
    _edit(out, lambda p: {**p, "sensor_noise_q_std": -5.0})
    r = _replay1(out)
    assert r.status == "diverged" and any("sensor_noise_q_std" in d for d in r.differences)


def test_issue_repro(tmp_path):
    out = _record(tmp_path)
    _edit(out, lambda p: {**p, "sensor_noise_q_std": -5.0, "mass_scale": 2.0})
    assert load_config(get_task(TASK)) is not None
    assert _replay1(out).status == "diverged"


@pytest.mark.parametrize("bad", [lambda p: {**p, "body_mass_scale": "heavy"}, lambda p: [1, 2, 3],
                                 lambda p: {**p, "latency_steps": 1e6}])
def test_malformed_randomization_keeps_tampered_flag(tmp_path, bad):
    out = _record(tmp_path)
    _tamper_log(out)
    _edit(out, bad)
    r = _replay1(out)
    assert r.status == "diverged"
    assert r.tampered is True
    assert any("action log tampered" in d for d in r.differences), r.differences
    assert not any("could not be evaluated" in d for d in r.differences), r.differences


def test_tampered_trajectory_hash_with_bad_params_keeps_flag(tmp_path):
    out = _record(tmp_path)
    _edit(out, lambda p: {**p, "joint_damping_scale": 1e6})
    report = EpisodeReport.from_json((out / "report.json").read_text())
    report.seeds[0] = dataclasses.replace(report.seeds[0], trajectory_sha256="0" * 64)
    (out / "report.json").write_text(report.to_json())
    r = _replay1(out)
    assert r.status == "diverged" and r.tampered
    assert any("trajectory_sha256" in d for d in r.differences)
    assert any("joint_damping_scale" in d for d in r.differences)


def test_huge_int_param_keeps_tampered_flag(tmp_path):
    # JSON allows integers like 10**400; math.isfinite() on them raises OverflowError,
    # which must not escape into the generic except and clear the tampered flag.
    out = _record(tmp_path)
    _edit(out, lambda p: {**p, "joint_damping_scale": 10**400})
    report = EpisodeReport.from_json((out / "report.json").read_text())
    assert report.seeds[0].randomization["joint_damping_scale"] == 10**400
    report.seeds[0] = dataclasses.replace(report.seeds[0], trajectory_sha256="0" * 64)
    (out / "report.json").write_text(report.to_json())
    r = _replay1(out)
    assert r.status == "diverged" and r.tampered
    assert any("trajectory_sha256" in d for d in r.differences)
    assert any("joint_damping_scale" in d for d in r.differences)
