import json

import pytest

from robocoder.spec import (
    CustomTaskSpec,
    SpecError,
    arm_workspace,
    render_english,
    spec_hash,
    validate_gate,
)

GOOD = {"rig": "arm_reach", "goal": "reach", "target": [0.5, 0.0, 0.3], "tolerance": 0.03, "time_limit": 5.0}


def make(**over):
    return json.dumps({**GOOD, **over})


def test_valid_roundtrip():
    s = CustomTaskSpec.from_json(make())
    assert s.target == (0.5, 0.0, 0.3)
    assert CustomTaskSpec.from_json(s.to_json()) == s


def test_workspace_derived():
    lo, hi = arm_workspace()
    assert hi == pytest.approx(0.9)
    assert 0.2 < lo < 0.3


@pytest.mark.parametrize(
    "text, msg",
    [
        ("not json", "invalid JSON"),
        ("[1]", "JSON object"),
        (make(extra=1), "unknown keys"),
        (json.dumps({k: v for k, v in GOOD.items() if k != "goal"}), "missing keys"),
        (make(rig="humanoid"), "unsupported rig"),
        (make(goal="push"), "unsupported goal"),
        (make(rig=3), "rig must be a string"),
        (make(target=[0.5, 0.0]), "3 numbers"),
        (make(target="abc"), "3 numbers"),
        (make(target=[0.5, 0.0, "x"]), "must be a number"),
        (make(target=[0.5, 0.0, True]), "must be a number"),
        (make(tolerance="0.03"), "tolerance must be a number"),
        (make(tolerance=0.0001), "tolerance"),
        (make(tolerance=5), "tolerance"),
        (make(time_limit=0.1), "time_limit"),
        (make(time_limit=1000), "time_limit"),
        (make(target=[0.5, 0.2, 0.3]), "target y"),
        (make(target=[2.0, 0.0, 0.0]), "reachable band"),
        (make(target=[0.05, 0.0, 0.05]), "reachable band"),
        (make(target=[0.9, 0.0, 0.0]), "reachable band"),
        ('{"rig":"arm_reach","goal":"reach","target":[0.5,0,0.3],"tolerance":NaN,"time_limit":5}', "non-finite"),
        ('{"rig":"arm_reach","goal":"reach","target":[Infinity,0,0.3],"tolerance":0.03,"time_limit":5}', "non-finite"),
    ],
)
def test_rejections(text, msg):
    with pytest.raises(SpecError, match=msg):
        CustomTaskSpec.from_json(text)


def test_direct_nan_rejected():
    with pytest.raises(SpecError, match="finite"):
        CustomTaskSpec(target=(float("nan"), 0.0, 0.3), tolerance=0.03, time_limit=5.0)


def test_hash_stable_and_sensitive():
    a = CustomTaskSpec.from_json(make())
    b = CustomTaskSpec.from_json(json.dumps(dict(reversed(list(GOOD.items())))))
    assert spec_hash(a) == spec_hash(b)
    assert len(spec_hash(a)) == 64
    # int vs float spellings of the same value hash identically
    assert spec_hash(CustomTaskSpec.from_json(make(time_limit=5))) == spec_hash(a)
    for over in ({"target": [0.5, 0.0, 0.31]}, {"tolerance": 0.04}, {"time_limit": 6.0}):
        assert spec_hash(CustomTaskSpec.from_json(make(**over))) != spec_hash(a)


def test_negative_zero_canonical():
    ref = spec_hash(CustomTaskSpec.from_json(make(target=[0.5, 0, 0.3])))
    for y in ("-0.0", "0", "0.0", "-0"):
        text = make().replace('"target": [0.5, 0.0, 0.3]', f'"target": [0.5, {y}, 0.3]')
        s = CustomTaskSpec.from_json(text)
        assert spec_hash(s) == ref
        assert "-0.0" not in s.to_json()
    # -0.0 in x / z (reachable target with x = -0.0) also normalises
    a = CustomTaskSpec(target=(-0.0, 0.0, 0.5), tolerance=0.03, time_limit=5)
    b = CustomTaskSpec(target=(0, 0, 0.5), tolerance=0.03, time_limit=5.0)
    assert spec_hash(a) == spec_hash(b) and a == b


def test_tiny_y_within_plane_tol_canonical():
    a = CustomTaskSpec.from_json(make(target=[0.5, 1e-10, 0.3]))
    assert spec_hash(a) == spec_hash(CustomTaskSpec.from_json(make()))
    assert a.target[1] == 0.0


def test_huge_int_is_spec_error():
    with pytest.raises(SpecError, match="finite"):
        CustomTaskSpec.from_json('{"rig":"arm_reach","goal":"reach","target":[0.5,0,0.3],"tolerance":0.03,"time_limit":1' + "0" * 400 + "}")


def test_english():
    s = CustomTaskSpec.from_json(make())
    text = render_english(s)
    assert text == (
        "Move the 2-link arm's end effector to within 0.03 m of the point (0.5, 0, 0.3) m "
        "and hold it there, moving slower than 0.05 m/s for 0.5 s, all within 5 seconds."
    )
    assert render_english(s) == text


def test_gate_accepts_reasonable_spec():
    validate_gate(CustomTaskSpec.from_json(make()))


def test_gate_rejects_trivial_target():
    # Zero action: the damped arm settles hanging straight down (ee at z=-0.9) on every seed, so a target
    # just inside the safety region there, with a loose tolerance and long time limit, is met by doing nothing.
    trivial = CustomTaskSpec(target=(0.0, 0.0, -0.76), tolerance=0.2, time_limit=30.0)
    with pytest.raises(SpecError, match="trivially satisfied"):
        validate_gate(trivial)


# --- review round: safety box, step count, from_json robustness, duplicate keys, english, boundaries ---


@pytest.mark.parametrize("target", [[-0.5, 0.0, 0.3], [0.2, 0.0, -0.82], [0.0, 0.0, -0.87]])
def test_target_outside_safety_box_rejected(target):
    with pytest.raises(SpecError, match="safety"):
        CustomTaskSpec.from_json(make(target=target))


def test_safety_bounds_read_from_toml(tmp_path, monkeypatch):
    import robocoder.spec as S

    S.safety_ee_bounds.cache_clear()
    p = tmp_path / "safety.toml"
    p.write_text('ee_box_min=[0.0,-0.1,-0.5]\nee_box_max=[0.88,0.1,0.88]\ntable_z=-0.4\n')
    monkeypatch.setattr(S, "SAFETY_TOML", p)
    try:
        with pytest.raises(SpecError, match="safety"):
            CustomTaskSpec.from_json(make(target=[0.5, 0.0, -0.45]))
    finally:
        S.safety_ee_bounds.cache_clear()


def test_zero_action_respects_non_multiple_time_limit():
    from robocoder.spec import zero_action_satisfies

    def sat(limit):
        return zero_action_satisfies(CustomTaskSpec(target=(0.0, 0.0, -0.76), tolerance=0.2, time_limit=limit), 0)

    # smallest step budget n (episode.py: max_steps = round(time_limit * 50)) at which the hanging arm meets the goal
    lo, hi = 50, 1500
    assert sat(hi / 50) and not sat(lo / 50)
    while hi - lo > 1:
        mid = (lo + hi) // 2
        lo, hi = (lo, mid) if sat(mid / 50) else (mid, hi)
    first = hi
    assert sat((first - 0.4) / 50)  # rounds to `first` steps
    assert not sat((first - 1 + 0.4) / 50)  # rounds to first-1 steps: must not run an extra step


@pytest.mark.parametrize("bad", [None, b'{"a":1}', 5, ["x"], "1" * 5000, '{"rig":"arm_reach","goal":"reach","target":[0.5,0,0.3],"tolerance":0.03,"time_limit":' + "9" * 5000 + "}"])
def test_from_json_only_raises_spec_error(bad):
    with pytest.raises(SpecError):
        CustomTaskSpec.from_json(bad)


def test_duplicate_keys_rejected():
    text = '{"rig":"arm_reach","goal":"reach","target":[0.5,0,0.3],"tolerance":0.03,"tolerance":0.1,"time_limit":5}'
    with pytest.raises(SpecError, match="duplicate"):
        CustomTaskSpec.from_json(text)


def test_english_plural_hold_and_no_sci_notation():
    from robocoder.tasks.arm_reach import task as T

    one = render_english(CustomTaskSpec(target=(0.5, 0.0, 0.3), tolerance=0.03, time_limit=1.0))
    assert "1 seconds" not in one and "within 1 second." in one
    s = render_english(CustomTaskSpec(target=(0.5, 0.0, 0.3), tolerance=0.01, time_limit=30.0))
    assert f"{T.HOLD_TIME:g} s" in s and f"{T.SPEED_TOL:g} m/s" in s
    tiny = render_english(CustomTaskSpec(target=(0.5, 1e-10, 0.3), tolerance=0.01, time_limit=30.0))
    assert "e-" not in tiny and "e+" not in tiny
    big = render_english(CustomTaskSpec(target=(0.5, 0.0, 0.3000001), tolerance=0.01, time_limit=2.5))
    assert "e-" not in big


@pytest.mark.parametrize("tol, tl", [(0.01, 1), (0.2, 30), (0.01, 30), (0.2, 1)])
def test_boundary_valid(tol, tl):
    s = CustomTaskSpec.from_json(make(tolerance=tol, time_limit=tl))
    assert s.tolerance == tol and s.time_limit == tl


@pytest.mark.parametrize("rig,goal,target,subject", [
    ("arm_reach", "reach", [0.4, 0.0, 0.3], "ee"),
    ("block_push", "push", [0.2, 0.1, 0.0], "block"),
])
def test_v1_rig_rejects_nested_held_for_and_hold_longer_than_time_limit(rig, goal, target, subject):
    nested = {
        "rig": rig, "goal": goal, "target": target, "tolerance": 0.05, "time_limit": 5.0,
        "check": {
            "op": "all",
            "terms": [
                {"op": "held_for", "seconds": 1.0, "term": {"op": "held_for", "seconds": 1.0, "term": {"op": "reached", "subject": subject, "at": "target", "tol": 0.05}}},
            ],
        },
    }
    with pytest.raises(SpecError, match="held_for cannot contain another held_for"):
        CustomTaskSpec.from_json(json.dumps(nested))

    too_long = {
        "rig": rig, "goal": goal, "target": target, "tolerance": 0.05, "time_limit": 2.0,
        "check": {"op": "held_for", "seconds": 5.0, "term": {"op": "reached", "subject": subject, "at": "target", "tol": 0.05}},
    }
    with pytest.raises(SpecError, match="longer than time_limit"):
        CustomTaskSpec.from_json(json.dumps(too_long))
