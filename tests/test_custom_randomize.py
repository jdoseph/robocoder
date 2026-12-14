"""Domain randomization for custom specs: a `randomize` section, validated, same semantics as randomize.toml."""

from __future__ import annotations

import json

import pytest

from robocoder.episode import evaluate
from robocoder.randomize import load_config, nominal_params, sample_params
from robocoder.spec import CustomTaskSpec, SpecError, compile_task, spec_hash
from robocoder.tasks import TASKS

ARM = {"rig": "arm_reach", "goal": "reach", "target": [0.4, 0.0, 0.5], "tolerance": 0.04, "time_limit": 6.0}
PUSH = {"rig": "block_push", "goal": "push", "target": [0.2, -0.1, 0.0], "tolerance": 0.05, "time_limit": 15.0}
RAND = {"ranges": {"body_mass_scale": [0.8, 1.2], "actuator_gain_scale": [0.9, 1.1], "sensor_noise_q_std": [0.0, 0.002]}}


def mk(base=ARM, **over):
    return CustomTaskSpec.from_json(json.dumps({**base, **over}))


def test_no_randomize_section_keeps_hash_and_has_no_config():
    s = mk()
    assert "randomize" not in s.to_dict()
    assert load_config(compile_task(s)) is None


def test_randomize_changes_hash_and_round_trips():
    a, b = mk(), mk(randomize=RAND)
    assert spec_hash(a) != spec_hash(b)
    assert CustomTaskSpec.from_json(b.to_json()) == b
    assert spec_hash(CustomTaskSpec.from_json(b.to_json())) == spec_hash(b)


def test_ranges_become_a_randomize_config():
    cfg = load_config(compile_task(mk(randomize=RAND)))
    assert cfg is not None
    assert cfg.ranges["body_mass_scale"] == (0.8, 1.2)
    assert cfg.ranges["geom_friction_scale"] == (1.0, 1.0)  # unlisted -> nominal
    assert cfg.ranges["latency_steps"] == (0, 0)
    assert cfg.q_keys == ("ee",) or "q" in cfg.q_keys  # observation keys come from the rig


@pytest.mark.parametrize("base,q", [(ARM, "q"), (PUSH, "pusher")])
def test_noise_keys_come_from_rig(base, q):
    cfg = load_config(compile_task(mk(base, randomize=RAND)))
    assert q in cfg.q_keys


def test_sampling_deterministic_in_range_and_salted():
    t = compile_task(mk(randomize=RAND))
    p1, p2 = sample_params(t, 7, "s"), sample_params(t, 7, "s")
    assert p1 == p2 and p1 != nominal_params()
    assert 0.8 <= p1["body_mass_scale"] <= 1.2 and p1["geom_friction_scale"] == 1.0
    assert sample_params(t, 8, "s") != p1 and sample_params(t, 7, "t") != p1


@pytest.mark.parametrize(
    "bad,msg",
    [
        ("yes", "randomize must be an object"),
        ({}, "ranges"),
        ({"ranges": {"mass": [1, 2]}}, "unknown"),
        ({"ranges": {"body_mass_scale": [1.2, 0.8]}}, "lo"),
        ({"ranges": {"body_mass_scale": [0, 1]}}, "out of"),
        ({"ranges": {"body_mass_scale": [0.1, 1]}}, "out of"),
        ({"ranges": {"body_mass_scale": [1]}}, "two numbers"),
        ({"ranges": {"body_mass_scale": ["a", "b"]}}, "number"),
        ({"ranges": {"body_mass_scale": [float("nan"), 1]}}, "number"),
        ({"ranges": {"latency_steps": [0, 1.5]}}, "whole"),
        ({"ranges": {"latency_steps": [0, 9]}}, "out of"),
        ({"ranges": {"sensor_noise_q_std": [-1, 0]}}, "out of"),
        ({"ranges": {"sensor_noise_q_std": [0, 5]}}, "out of"),
        ({"ranges": {"body_mass_scale": [0.9, 1.1]}, "extra": 1}, "unknown"),
    ],
)
def test_invalid_randomize_rejected(bad, msg):
    raw = json.dumps({**ARM, "randomize": bad}, allow_nan=True)
    with pytest.raises(SpecError, match=msg):
        CustomTaskSpec.from_json(raw)


def test_enabled_false_is_not_a_thing_but_all_nominal_is_rejected():
    with pytest.raises(SpecError, match="nominal|at least one"):
        mk(randomize={"ranges": {"body_mass_scale": [1.0, 1.0]}})


def test_heldout_evaluate_randomizes_custom_task(tmp_path):
    t = compile_task(mk(randomize={"ranges": {"body_mass_scale": [0.9, 1.1], "actuator_gain_scale": [0.9, 1.1]}}))
    ref = TASKS["arm_reach"].reference_path
    rep = evaluate(t, ref, [3, 4], tmp_path / "h", render=False, rand_salt="")
    assert all(s.randomization and s.randomization["body_mass_scale"] != 1.0 for s in rep.seeds)
    assert all(s.randomization["body_mass_scale"] != 1.0 for s in rep.seeds)
    vis = evaluate(t, ref, [3], tmp_path / "v", render=False)
    assert vis.seeds[0].randomization is None


def test_ranges_finer_than_sampler_rounding_rejected():
    # sample_params rounds to 6 dp; such a range would sample outside [lo, hi] / collapse to nominal and break replay
    with pytest.raises(SpecError, match="decimal"):
        mk(randomize={"ranges": {"sensor_noise_q_std": [1e-7, 2e-7]}})
    with pytest.raises(SpecError, match="decimal"):
        mk(randomize={"ranges": {"body_mass_scale": [1.0000006, 1.0000009]}})


def test_explicit_nominal_entries_hash_like_omitted():
    a = mk(randomize={"ranges": {"body_mass_scale": [0.9, 1.1]}})
    b = mk(randomize={"ranges": {"body_mass_scale": [0.9, 1.1], "geom_friction_scale": [1.0, 1.0]}})
    assert spec_hash(a) == spec_hash(b)
