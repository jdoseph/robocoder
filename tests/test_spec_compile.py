"""Slice 2: check-term AST (D6), push goal on the block_push rig, compile() to a runnable TaskSpec."""

import json
from pathlib import Path

import pytest

from robocoder.episode import evaluate
from robocoder.spec import (
    CustomTaskSpec,
    SpecError,
    compile_task,
    render_english,
    spec_hash,
    validate_gate,
)
from robocoder.tasks import TASKS

ARM = {"rig": "arm_reach", "goal": "reach", "target": [0.5, 0.0, 0.3], "tolerance": 0.03, "time_limit": 5.0}
PUSH = {"rig": "block_push", "goal": "push", "target": [0.2, -0.1, 0.0], "tolerance": 0.05, "time_limit": 15.0}


def js(base, **over):
    return json.dumps({**base, **over})


def reached(**kw):
    return {"op": "reached", "subject": "ee", "at": "target", "tol": 0.03, **kw}


SPEED = {"op": "within_limit", "subject": "ee", "quantity": "speed", "max": 0.05}


# ---- term AST: validation ----
@pytest.mark.parametrize(
    "check, msg",
    [
        ({"op": "eval", "code": "1"}, "unknown op"),
        ({"op": "reached", "subject": "ee", "at": "target"}, "missing keys"),
        (reached(extra=1), "unknown keys"),
        (reached(subject="block"), "subject"),
        (reached(tol=5), "tol"),
        (reached(at=[1.0]), "at"),
        (reached(at=[1.0, float("nan")]), "finite"),
        ({"op": "held_for", "term": reached(), "seconds": 0}, "seconds"),
        ({"op": "held_for", "term": reached(), "seconds": 99}, "seconds"),
        ({"op": "all", "terms": []}, "terms"),
        ({"op": "all", "terms": [reached()] * 9}, "terms"),
        ({"op": "within_limit", "subject": "ee", "quantity": "mass", "max": 1}, "quantity"),
        ({"op": "within_limit", "subject": "ee", "quantity": "speed", "max": -1}, "max"),
        (SPEED, "reached"),  # a goal with no reached term is meaningless
        ("reached", "object"),
        ([reached()], "object"),
    ],
)
def test_term_rejections(check, msg):
    text = json.dumps({**ARM, "check": check}, allow_nan=True)
    with pytest.raises(SpecError, match=msg):
        CustomTaskSpec.from_json(text)


def test_term_depth_and_size_bounded():
    t = reached()
    for _ in range(6):
        t = {"op": "all", "terms": [t]}
    with pytest.raises(SpecError, match="depth"):
        CustomTaskSpec.from_json(json.dumps({**ARM, "check": t}))
    wide = {"op": "all", "terms": [{"op": "any", "terms": [reached(), reached(), reached(), reached(), reached(), reached(), reached(), reached()]}] * 4}
    with pytest.raises(SpecError, match="too many"):
        CustomTaskSpec.from_json(json.dumps({**ARM, "check": wide}))


def test_term_duplicate_keys_rejected():
    text = '{"rig":"arm_reach","goal":"reach","target":[0.5,0,0.3],"tolerance":0.03,"time_limit":5,' \
           '"check":{"op":"reached","op":"reached","subject":"ee","at":"target","tol":0.03}}'
    with pytest.raises(SpecError, match="duplicate"):
        CustomTaskSpec.from_json(text)


def test_default_check_is_derived_and_hashed():
    s = CustomTaskSpec.from_json(js(ARM))
    d = s.to_dict()
    assert d["check"]["op"] == "held_for"
    assert CustomTaskSpec.from_json(s.to_json()) == s
    explicit = CustomTaskSpec.from_json(json.dumps({**ARM, "check": d["check"]}))
    assert spec_hash(explicit) == spec_hash(s)
    changed = {"op": "held_for", "term": d["check"]["term"], "seconds": 1.0}
    assert spec_hash(CustomTaskSpec.from_json(json.dumps({**ARM, "check": changed}))) != spec_hash(s)
    # key order in the check does not matter
    shuffled = json.loads(json.dumps(d["check"]))
    shuffled = {k: shuffled[k] for k in reversed(list(shuffled))}
    assert spec_hash(CustomTaskSpec.from_json(json.dumps({**ARM, "check": shuffled}))) == spec_hash(s)


def test_check_with_explicit_at_hashes_and_renders():
    chk = {"op": "reached", "subject": "ee", "at": [0.5, 0.3], "tol": 0.04}
    s = CustomTaskSpec.from_json(json.dumps({**ARM, "check": chk}))
    assert "0.04" in render_english(s) and "(0.5, 0.3)" in render_english(s)


def test_english_default_unchanged_and_terms_rendered():
    s = CustomTaskSpec.from_json(js(ARM, check={"op": "all", "terms": [reached(), SPEED]}))
    text = render_english(s)
    assert "end effector" in text and "0.05 m/s" in text and "5 seconds" in text
    assert "all of" in text


# ---- push ----
def test_push_spec_valid_and_english():
    s = CustomTaskSpec.from_json(js(PUSH))
    assert s.rig == "block_push" and s.goal == "push"
    e = render_english(s)
    assert "block" in e and "0.2" in e and "-0.1" in e and "15 seconds" in e


@pytest.mark.parametrize(
    "over, msg",
    [
        ({"rig": "arm_reach"}, "unsupported goal"),
        ({"target": [0.2, -0.1, 0.5]}, "target z"),
        ({"target": [0.5, 0.0, 0.0]}, "push target"),
        ({"target": [0.0, -0.5, 0.0]}, "push target"),
    ],
)
def test_push_rejections(over, msg):
    with pytest.raises(SpecError, match=msg):
        CustomTaskSpec.from_json(js(PUSH, **over))


def test_arm_reach_rig_rejects_push_goal_and_reach_on_block_push():
    with pytest.raises(SpecError, match="unsupported goal"):
        CustomTaskSpec.from_json(js(ARM, goal="push"))
    with pytest.raises(SpecError, match="unsupported goal"):
        CustomTaskSpec.from_json(js(PUSH, goal="reach"))


# ---- compile ----
def zero_ctrl(tmp_path, dim):
    p = tmp_path / "zero.py"
    p.write_text(f"def control(obs, t):\n    return [0.0] * {dim}\n")
    return p


def test_compile_identity_and_registry_untouched():
    s = CustomTaskSpec.from_json(js(ARM))
    before = list(TASKS)
    before_n = len(before)
    task = compile_task(s)
    h = spec_hash(s)
    assert task.name == f"custom_{h[:12]}" and task.version == int(h[:12], 16)
    assert list(TASKS) == before and len(TASKS) == before_n and task.name not in TASKS
    assert compile_task(s).name == task.name
    from robocoder.taskversion import task_hash
    other = compile_task(CustomTaskSpec.from_json(js(ARM, tolerance=0.04)))
    assert task_hash(task) != task_hash(other)
    assert task_hash(task) != task_hash(TASKS["arm_reach"])


def test_existing_task_versions_untouched():
    assert TASKS["arm_reach"].version == 3 and TASKS["block_push"].version == 3


def test_arm_reference_passes_and_zero_fails_through_runner(tmp_path):
    s = CustomTaskSpec.from_json(js(ARM))
    validate_gate(s)
    task = compile_task(s)
    ref = evaluate(task, TASKS["arm_reach"].reference_path, [0, 1, 2], tmp_path / "ref", render=False)
    assert ref.passed, [r.message for r in ref.seeds]
    assert ref.task == task.name and ref.task_version == int(spec_hash(s)[:12], 16)
    zero = evaluate(task, zero_ctrl(tmp_path, task.action_dim), [0, 1, 2], tmp_path / "zero", render=False)
    assert not zero.passed and all(r.failure_reason in ("timeout", "safety_floor") for r in zero.seeds)


def test_push_reference_passes_and_zero_fails_through_runner(tmp_path):
    s = CustomTaskSpec.from_json(js(PUSH))
    validate_gate(s)
    task = compile_task(s)
    ref = evaluate(task, TASKS["block_push"].reference_path, [0, 1, 2], tmp_path / "ref", render=False)
    assert ref.passed, [r.message for r in ref.seeds]
    zero = evaluate(task, zero_ctrl(tmp_path, task.action_dim), [0, 1, 2], tmp_path / "zero", render=False)
    assert not zero.passed


def test_compound_check_enforced(tmp_path):
    # an `all` with a second, contradictory reached term can never hold; `any` needs only the first
    tight = {"op": "reached", "subject": "ee", "at": [-0.5, 0.3], "tol": 0.03}
    s = CustomTaskSpec.from_json(js(ARM, check={"op": "all", "terms": [reached(), tight]}))
    task = compile_task(s)
    ref = evaluate(task, TASKS["arm_reach"].reference_path, [0], tmp_path / "r", render=False)
    assert not ref.passed
    any_s = CustomTaskSpec.from_json(js(ARM, check={"op": "any", "terms": [reached(), tight]}))
    assert evaluate(compile_task(any_s), TASKS["arm_reach"].reference_path, [0], tmp_path / "a", render=False).passed


def test_held_for_requires_duration(tmp_path):
    chk = {"op": "held_for", "term": reached(), "seconds": 3.0}
    s = CustomTaskSpec.from_json(js(ARM, time_limit=3.2, check=chk))
    r = evaluate(compile_task(s), TASKS["arm_reach"].reference_path, [0], tmp_path, render=False)
    assert not r.passed  # cannot be inside the tolerance for 3 s of a 3.2 s episode


def test_non_multiple_time_limit_still_terminates(tmp_path):
    s = CustomTaskSpec.from_json(js(ARM, time_limit=1.01))
    r = evaluate(compile_task(s), zero_ctrl(tmp_path, 2), [0], tmp_path / "o", render=False)
    assert not r.passed and r.seeds[0].failure_reason in ("timeout", "safety_floor")


# ---- gate ----
def test_gate_rejects_goal_satisfied_at_reset():
    always = {"op": "any", "terms": [reached(), {"op": "within_limit", "subject": "ee", "quantity": "speed", "max": 2.0}]}
    s = CustomTaskSpec.from_json(js(ARM, check=always))
    with pytest.raises(SpecError, match="trivially satisfied.*at reset"):
        validate_gate(s)


def test_gate_rejects_trivial_push():
    always = {"op": "any", "terms": [{"op": "reached", "subject": "block", "at": "target", "tol": 0.05},
                                      {"op": "within_limit", "subject": "block", "quantity": "speed", "max": 2.0}]}
    with pytest.raises(SpecError, match="trivially satisfied"):
        validate_gate(CustomTaskSpec.from_json(js(PUSH, check=always)))


def test_push_block_never_starts_on_target():
    import mujoco
    import numpy as np

    for x, y in [(0.0, 0.0), (0.3, 0.3), (-0.3, 0.1)]:
        task = compile_task(CustomTaskSpec.from_json(js(PUSH, target=[x, y, 0.0])))
        model = mujoco.MjModel.from_xml_path(str(task.xml_path))
        data = mujoco.MjData(model)
        for seed in range(200):
            task.reset(model, data, np.random.default_rng(seed))
            obs = task.observe(model, data)
            assert np.hypot(obs["block"][0] - x, obs["block"][1] - y) > 0.3
            assert obs["goal"] == [x, y]


# ---- CLI ----
def test_cli_spec_check(tmp_path, capsys):
    from robocoder.cli import main
    good = tmp_path / "g.json"
    good.write_text(js(ARM))
    assert main(["spec", "check", str(good)]) == 0
    out = capsys.readouterr().out
    assert spec_hash(CustomTaskSpec.from_json(js(ARM))) in out and "end effector" in out
    bad = tmp_path / "b.json"
    bad.write_text(js(ARM, tolerance=9))
    assert main(["spec", "check", str(bad)]) == 2
    assert "tolerance" in capsys.readouterr().err
    triv = tmp_path / "t.json"
    triv.write_text(js(ARM, check={"op": "any", "terms": [reached(), SPEED]}))
    assert main(["spec", "check", str(triv)]) == 2


def test_cli_list_shows_every_builtin_task(capsys):
    from robocoder.cli import main
    assert main(["list"]) == 0
    assert len(capsys.readouterr().out.strip().splitlines()) == len(TASKS)
