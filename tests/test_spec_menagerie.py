"""TG4: CustomTaskSpec v2, Menagerie rigs and the 3-D D6 terms (docs/TASKGEN.md section 3). Synthetic robots, no network."""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import mujoco
import numpy as np
import pytest

from robocoder import customtasks, menagerie
from robocoder import menagerie_catalog as mc
from robocoder import spec as sp
from robocoder.episode import evaluate
from robocoder.replay import replay_report
from robocoder.safety import SafetyEnvelope, task_safety_config
from robocoder.spec import CustomTaskSpec, SpecError, compile_task, render_english, spec_hash, validate_gate
from robocoder.taskversion import task_hash
from robocoder.types import Sample

BALL = {"name": "ball", "shape": "sphere", "size": [0.05], "pos": [1.0, 1.0, 0.05], "mass": 0.2, "friction": 0.8,
        "movable": True}
WALL = {"name": "wall", "shape": "box", "size": [0.05, 0.4, 0.3], "pos": [-1.0, 0.0, 0.3], "mass": 1, "friction": 1,
        "movable": False}


def reached(**kw):
    return {"op": "reached", "subject": "base", "at": "target", "tol": 0.15, **kw}


UPRIGHT = {"op": "upright", "subject": "base", "max_tilt_rad": 0.4}
ABOVE = {"op": "above_height", "subject": "base", "min_z": 0.5}
CLEAR = {"op": "not_touched", "subject": "base", "other": "floor"}


def held(term, seconds=1.0):
    return {"op": "held_for", "seconds": seconds, "term": term}


def both(*terms):
    return {"op": "all", "terms": list(terms)}


X2 = {"rig": "menagerie:skydio_x2", "goal": "hover", "target": [0.3, 0.2, 1.0], "tolerance": 0.15, "time_limit": 8.0,
      "objects": [BALL, WALL],
      "check": held(both(reached(), reached(at=[0.3, 0.2, 1.0], tol=0.2), ABOVE, UPRIGHT, CLEAR,
                         {**CLEAR, "other": "wall"}))}
STAND = {"rig": "menagerie:booster_t1", "goal": "stand", "time_limit": 6.0}
V1 = [  # canonical JSON, spec_hash and task_hash recorded on main before v2 existed
    ('{"check":{"op":"held_for","seconds":0.5,"term":{"op":"all","terms":[{"at":"target","op":"reached","subject":"ee",'
     '"tol":0.03},{"max":0.05,"op":"within_limit","quantity":"speed","subject":"ee"}]}},"goal":"reach","rig":"arm_reach"'
     ',"target":[0.5,0.0,0.3],"time_limit":5.0,"tolerance":0.03}',
     "868f71f29c80bc9b9dfd55cfd8330ec1828ed9efaccca78a54efeaf4a420cd2a",
     "14cd5a946665db034359d887c7a271706582571a97b71cf3d0eda76d8bd7ef29"),
    ('{"check":{"op":"any","terms":[{"at":[0.2,-0.1],"op":"reached","subject":"block","tol":0.05},{"max":0.1,"op":'
     '"within_limit","quantity":"radius","subject":"pusher"}]},"goal":"push","randomize":{"ranges":{"body_mass_scale":'
     '[0.9,1.1]}},"rig":"block_push","target":[0.2,-0.1,0.0],"time_limit":15.0,"tolerance":0.05}',
     "154eefcc8236f099af043181d3603fb7bf5ed502679f2c1c50cf093170aef688",
     "a5b8ffa46ace0659730f93ca1790ec8da8c165236f4952f079171972078d98f3"),
]


def load(d, **over) -> CustomTaskSpec:
    return CustomTaskSpec.from_json(json.dumps({**d, **over}))


# ---- synthetic robots: same names, actuator counts and conventions as the manifest entries --------------------------
def drone_xml(motor: str = "") -> str:
    spots = [(-.14, -.18, -1), (-.14, .18, 1), (.14, .18, -1), (.14, -.18, 1)]
    sites = "".join(f'<site name="t{i}" pos="{x} {y} .05"/>' for i, (x, y, _) in enumerate(spots))
    motors = "".join(f'<motor name="t{i}" site="t{i}" gear="0 0 1 0 0 {s * .0201}" ctrlrange="0 13" {motor}/>'
                     for i, (_, _, s) in enumerate(spots))
    return f"""<mujoco><compiler autolimits="true"/><option timestep=".01"/>
      <worldbody><body name="x2"><freejoint/><geom type="box" size=".14 .18 .03" mass="1.325"/>{sites}</body></worldbody>
      <actuator>{motors}</actuator><keyframe><key name="hover" qpos="0 0 .3 1 0 0 0" ctrl="3.2 3.2 3.2 3.2"/></keyframe>
    </mujoco>"""


def jointed_xml(robot: mc.RobotEntry, trunk: str, key: str = "", kind: str = "position", site: str = "") -> str:
    """`trunk` (a body's opening) carrying one short hinged link per actuator, side by side."""
    links = "".join(f'<body pos="0 0 {.02 * i}"><joint name="j{i}" axis="0 1 0" damping=".1"/>'
                    f'<geom type="sphere" size=".01" pos=".03 0 0" mass=".02" contype="0" conaffinity="0"/></body>'
                    for i in range(robot.actuators["count"]))
    gains = 'kp="2" kv=".1"' if kind == "position" else ""
    acts = "".join(f'<{kind} name="a{i}" joint="j{i}" ctrlrange="{lo} {hi}" {gains}/>'
                   for i, (lo, hi) in enumerate(sp._ctrl_ranges(robot)))
    return f"""<mujoco><compiler autolimits="true" angle="radian"/><option timestep=".005"/>
      <worldbody>{trunk}{site}{links}</body></worldbody><actuator>{acts}</actuator>{key}</mujoco>"""


def robot_xml(rid: str) -> str:
    robot = mc.get_robot(rid)
    if rid == "skydio_x2":
        return drone_xml()
    if rid in ("booster_t1", "unitree_go2"):  # a tall box on a small foot: it tips over when pushed
        name, n = robot.subjects["base"]["name"], robot.actuators["count"]
        trunk = (f'<body name="{name}"><freejoint/><geom type="box" size=".08 .08 .1" pos="0 0 .2" mass="20"/>'
                 '<geom type="box" size=".02 .02 .33" pos="0 0 -.33" mass=".5"/>')
        key = f'<keyframe><key name="home" qpos="0 0 .66 1 0 0 0{" 0" * n}"/></keyframe>'
        return jointed_xml(robot, trunk, key, robot.actuators["type"])
    names = {s["kind"]: s["name"] for s in robot.subjects.values()}
    trunk = f'<body name="{names.get("body", "arm")}" pos=".3 0 .2"><geom size=".02" mass=".1"/>'
    return jointed_xml(robot, trunk, site=f'<site name="{names["site"]}"/>')


@pytest.fixture(autouse=True)
def robots(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "menagerie"
    for rid in mc.robot_ids():
        entry = mc.get_robot(rid)
        (root / rid).mkdir(parents=True)
        (root / rid / entry.entry_xml).write_text(robot_xml(rid))
        (root / rid / "LICENSE").write_text(" ".join(menagerie.LICENSE_PHRASES[entry.license]))
    monkeypatch.setenv(menagerie.ROOT_ENV, str(root))
    monkeypatch.chdir(tmp_path)  # MuJoCo writes MUJOCO_LOG.TXT here on instability
    for cache in (sp._COMPILED, sp._GATE_OK):
        cache.clear()
    yield root
    sp._COMPILED.clear()


def rollout(task, action=None, steps=1, seed=0):
    model = mujoco.MjModel.from_xml_path(str(task.xml_path))
    data = mujoco.MjData(model)
    task.reset(model, data, np.random.default_rng(seed))
    mujoco.mj_forward(model, data)
    for _ in range(steps):
        task.apply(model, data, data.ctrl.copy() if action is None else np.asarray(action))
        mujoco.mj_step(model, data)
    return model, data, task.observe(model, data)


# ---- parsing --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, want, want_task", V1)
def test_v1_json_and_hashes_are_unchanged(text, want, want_task):
    spec = CustomTaskSpec.from_json(text)
    assert spec.to_json() == text
    assert spec_hash(spec) == want
    assert task_hash(compile_task(spec)) == want_task


@pytest.mark.parametrize("raw", [X2, STAND])
def test_v2_round_trips(raw):
    spec = load(raw)
    again = CustomTaskSpec.from_json(spec.to_json())
    assert again == spec and spec_hash(again) == spec_hash(spec)
    assert set(spec.to_dict()) == set(raw) | {"check"}  # unused keys are omitted


@pytest.mark.parametrize("over, msg", [
    ({"rig": "menagerie:nope"}, "nope"),
    ({"rig": "menagerie:"}, "unknown Menagerie robot"),
    ({"goal": "stand"}, "goal"),
    ({"target": [0.3, 0.2, 9.0]}, "workspace"),
    ({"target": [0.3, 0.2]}, "3 numbers"),
    ({"target": None}, "3 numbers"),
    ({"tolerance": 0.3}, "tolerance"),
    ({"time_limit": 31}, "time_limit"),
    ({"objects": [BALL] * 5}, "at most 4"),
    ({"objects": {}}, "list"),
    ({"objects": [BALL, BALL]}, "ball"),
    ({"objects": [{**BALL, "name": "Ball"}]}, "name"),
    ({"objects": [{**BALL, "name": "ball\n"}]}, "name"),
    ({"objects": [{**BALL, "name": "floor"}]}, "name"),
    ({"objects": [{**BALL, "name": "base"}]}, "name"),
    ({"objects": [{**BALL, "shape": "mesh"}]}, "shape"),
    ({"objects": [{**BALL, "size": [0.05, 0.05]}]}, "size"),
    ({"objects": [{**BALL, "size": [0.6]}]}, "size"),
    ({"objects": [{**BALL, "pos": [1, 1, 0.01]}]}, "floor"),
    ({"objects": [{**BALL, "pos": [3, 1, 0.05]}]}, "workspace"),
    ({"objects": [{**BALL, "mass": 9}]}, "mass"),
    ({"objects": [{**BALL, "friction": 0}]}, "friction"),
    ({"objects": [{**BALL, "movable": 1}]}, "movable"),
    ({"objects": [{**BALL, "euler": 1}]}, "euler"),
    ({"objects": [{k: v for k, v in BALL.items() if k != "mass"}]}, "mass"),
    # contact_a_b_c would mean both (a, b_c) and (a_b, c)
    ({"objects": [{**BALL, "name": n, "pos": [x, 1, .05]} for x, n in enumerate(["a", "a_b", "b_c", "c"], -1)]}, "ambig"),
    ({"check": both(ABOVE, UPRIGHT)}, "reached"),
    ({"check": reached(at=[0.1, 0.2])}, "3 numbers"),
    ({"check": reached(at=[0.1, 0.2, 5.0])}, "workspace"),
    ({"check": reached(subject="ee")}, "subject"),
    ({"check": reached(subject="ball")}, "reached"),  # hovering is about the robot, not a prop
    ({"check": both(reached(), {**CLEAR, "other": "cup"})}, "other"),
    ({"check": both(reached(), {**CLEAR, "subject": "ball", "other": "ball"})}, "other"),
    ({"check": both(reached(), {**CLEAR, "subject": "wall"})}, "never"),  # MuJoCo reports no fixed-fixed contacts
    ({"check": both(reached(), {**UPRIGHT, "max_tilt_rad": 1.3})}, "max_tilt_rad"),
    ({"check": both(reached(), {**ABOVE, "min_z": 3})}, "min_z"),
    ({"check": both(reached(), {**ABOVE, "min_z": 0})}, "min_z"),
    ({"check": held(reached(), 9)}, "time_limit"),
    ({"check": held(held(reached()))}, "held_for"),
])
def test_v2_rejections(over, msg):
    with pytest.raises(SpecError, match=msg):
        load(X2, **over)


@pytest.mark.parametrize("over, msg", [
    ({"target": [0, 0, 1]}, "target"),
    ({"tolerance": 0.1}, "tolerance"),
    ({"check": held(ABOVE)}, "upright"),
    ({"check": both(ABOVE, UPRIGHT)}, "held_for"),
    ({"check": both(ABOVE, held(UPRIGHT))}, "held_for"),
    ({"check": held(both(ABOVE, UPRIGHT, reached()))}, "target"),
])
def test_stand_rejections(over, msg):
    with pytest.raises(SpecError, match=msg):
        load(STAND, **over)


@pytest.mark.parametrize("over", [{"objects": []}, {"check": UPRIGHT}, {"check": reached(subject="ee", at=[.5, 0, .3])}])
def test_v1_rigs_do_not_get_v2_features(over):
    with pytest.raises(SpecError):
        CustomTaskSpec.from_json(json.dumps({**json.loads(V1[0][0]), **over}))


@pytest.mark.parametrize("goal, subject", [("push", "ball"), ("grasp_lift", "ball"), ("reach", "ee")])
def test_goal_templates_are_about_the_right_thing(goal, subject):
    ball = {**BALL, "size": [0.02], "pos": [0.2, 0.2, 0.02]}
    base = {"rig": "menagerie:robotstudio_so101", "goal": goal, "target": [0.3, 0.1, 0.02 if goal == "push" else 0.2],
            "tolerance": 0.03, "time_limit": 10}
    spec = load(base, objects=[ball])
    assert [t["subject"] for t in sp._walk(spec.check) if t["op"] == "reached"] == [subject]
    if goal != "reach":
        with pytest.raises(SpecError, match="movable"):
            load(base, objects=[{**ball, "movable": False}])


@pytest.mark.parametrize("rid, min_z", [("booster_t1", 0.5), ("unitree_go2", 0.2)])
def test_default_stand_height_fits_the_robot(rid, min_z):
    """Too low and a fallen humanoid passes; too high and a standing quadruped fails."""
    spec = load(STAND, rig=f"menagerie:{rid}")
    assert [t["min_z"] for t in sp._walk(spec.check) if t["op"] == "above_height"] == [min_z]


# ---- compiled task --------------------------------------------------------------------------------------------------
def test_compiled_task_dir_is_portable_and_pinned(robots, tmp_path, monkeypatch):
    task = compile_task(load(X2))
    d = task.xml_path.parent
    assert {p.name for p in d.iterdir()} == {"scene.xml", "robot", "manifest_pin.json", "spec.json", "README.md",
                                              "safety.toml", "reference_controller.py"}
    assert (d / "spec.json").read_text() == load(X2).to_json()
    brief = task.readme_path.read_text()
    robot = mc.get_robot("skydio_x2")
    for text in (robot.license, robot.attribution, robot.license_url, "contact_base_wall", "ball", render_english(load(X2))):
        assert text in brief
    first = task_hash(task)
    robots.rename(tmp_path / "moved")
    monkeypatch.setenv(menagerie.ROOT_ENV, str(tmp_path / "moved"))
    sp._COMPILED.clear()
    assert task_hash(compile_task(load(X2))) == first
    assert task_hash(compile_task(load(X2, objects=[BALL, {**WALL, "mass": 2}]))) != first


@pytest.mark.parametrize("rid, want", [
    ("skydio_x2", {"control": "effort", "torque_max": 13.0, "max_action_delta": 4.0}),
    ("unitree_go2", {"control": "effort", "max_action_delta": 20.0, "qd_max": 30.0}),
    ("booster_t1", {"control": "position", "max_relative_target": 0.5, "qd_max": 20.0}),
    ("robotstudio_so101", {"control": "position", "max_relative_target": 0.3, "qd_max": 10.0, "table_z": 0.0}),
    ("shadow_hand", {"control": "position", "max_relative_target": 0.5, "qd_max": 20.0}),
])
def test_safety_matrix(rid, want):
    robot = mc.get_robot(rid)
    if "stand" in robot.allowed_goals:
        raw = {"goal": "stand", "time_limit": 5}
    else:
        box = robot.workspace_box
        raw = {"goal": "hover" if rid == "skydio_x2" else "reach", "tolerance": 0.05, "time_limit": 5,
               "target": [(a + b) / 2 for a, b in zip(box["min"], box["max"])]}
    task = compile_task(load({"rig": f"menagerie:{rid}", **raw}))
    config = task_safety_config(task)
    assert {k: getattr(config, k) for k in want} == want
    assert config.watchdog_s == 0.5
    assert config.uses_fk == (rid == "robotstudio_so101")
    assert (config.qd_max is None) == (rid == "skydio_x2")
    ranges = sp._ctrl_ranges(robot)
    if config.control == "position":
        assert (config.q_min, config.q_max) == tuple(zip(*ranges))
    model, data, obs = rollout(task)
    n = robot.actuators["count"]
    assert task.action_dim == model.nu == n
    assert ("q" in obs) == ("qd" in obs) == (rid != "skydio_x2")
    if "q" in obs:
        assert len(obs["q"]) == len(obs["qd"]) == n
    # The envelope accepts these observations and holds the start pose.
    fk = (lambda q: {s: obs["ee_pos"] for s in config.fk_sites}) if config.uses_fk else None
    envelope = SafetyEnvelope(config, n, fk=fk)
    envelope.filter(obs.get("q", [0.0] * n), obs, 0.0)
    assert not envelope.tripped, envelope.trip_message
    task.apply(model, data, np.full(n, 1e3))  # every actuator is clipped to its own range
    np.testing.assert_allclose(data.ctrl, [hi for _, hi in ranges])


def test_observation_contract():
    task = compile_task(load(X2))
    model, data, obs = rollout(task, action=[4.0] * 4, steps=20)
    floating = {"base_pos", "base_vel", "base_quat", "base_angvel"}
    props = {f"{p}_{k}" for p in ("ball", "wall") for k in ("pos", "vel", "quat")}
    contacts = {f"contact_{a}_{b}" for a in ("base", "ball", "wall") for b in ("floor", "ball", "wall") if a != b}
    contacts -= {"contact_wall_floor"}  # both fixed: MuJoCo never reports it, so it would always read False
    assert set(obs) == floating | props | contacts | {"target"}
    assert obs["target"] == [0.3, 0.2, 1.0]
    assert obs["wall_pos"] == pytest.approx([-1, 0, 0.3])
    assert obs["base_vel"] == pytest.approx(data.qvel[:3].tolist(), abs=0.15)  # world frame; one 10 ms step behind
    assert obs["base_vel"][2] > 0.3
    assert all(type(obs[c]) is bool for c in contacts)
    assert obs["contact_ball_floor"] is True and obs["contact_base_floor"] is False


def test_contacts_are_reported_per_pair():
    ball = {**BALL, "pos": [0.0, 0.0, 0.05]}
    task = compile_task(load(X2, objects=[ball, WALL], check=reached()))
    _, _, obs = rollout(task, action=[0] * 4, steps=60)  # the drone drops onto the ball
    assert obs["contact_base_ball"] and obs["contact_ball_floor"]
    assert not obs["contact_base_wall"]


def test_actuator_order_and_units_of_q():
    task = compile_task(load(STAND))
    model, data, _ = rollout(task)
    data.qpos[7:30] = np.linspace(-0.2, 0.2, 23)
    mujoco.mj_forward(model, data)
    np.testing.assert_allclose(task.observe(model, data)["q"], np.linspace(-0.2, 0.2, 23))


def test_reset_is_seeded_and_perturbs_the_robot_only():
    task = compile_task(load(X2))
    (_, a, _), (_, b, _), (_, c, _) = (rollout(task, steps=0, seed=s) for s in (1, 1, 2))
    np.testing.assert_array_equal(a.qpos, b.qpos)
    np.testing.assert_array_equal(a.qvel, b.qvel)
    assert not np.array_equal(a.qpos[:7], c.qpos[:7]) and not np.array_equal(a.qvel[:6], c.qvel[:6])
    np.testing.assert_array_equal(a.qpos[7:], [1, 1, 0.05, 1, 0, 0, 0])
    assert np.linalg.norm(a.qpos[3:7]) == pytest.approx(1)
    assert not a.ctrl.any()  # thrusters start at zero


# ---- terms ----------------------------------------------------------------------------------------------------------
def obs_at(z=1.0, tilt=0.0, touch=False, x=0.3):
    return {"base_pos": [x, 0.2, z], "base_vel": [0.0, 0.0, 0.0], "contact_base_floor": touch,
            "base_quat": [math.cos(tilt / 2), 0.0, math.sin(tilt / 2), 0.0]}


@pytest.mark.parametrize("term, good, bad", [
    (reached(), {"z": 1.1}, {"z": 1.2}),  # the third axis counts
    (reached(at=[0.0, 0.2, 1.0]), {"x": 0.1}, {"x": 0.2}),
    ({**ABOVE, "min_z": 0.9}, {"z": 0.9}, {"z": 0.89}),
    (UPRIGHT, {"tilt": 0.39}, {"tilt": 0.41}),
    (UPRIGHT, {"tilt": -0.39}, {"tilt": 3.1}),
    (CLEAR, {}, {"touch": True}),
])
def test_term_truth(term, good, bad):
    task = compile_task(load(X2, check={"op": "all", "terms": [term, reached(at=[0.3, 0.2, 1.0], tol=0.25)]}))
    assert task.check([Sample(0.0, obs_at(**good))]).status == "passed"
    assert task.check([Sample(0.0, obs_at(**bad))]).status == "running"


def test_stand_check_and_progress():
    spec = load(STAND, check=held(both(ABOVE, UPRIGHT), 2.0))
    task = compile_task(spec)
    up = lambda t0, t1: [Sample(k / 50, obs_at()) for k in range(round(t0 * 50), round(t1 * 50) + 1)]  # noqa: E731
    down = lambda t0, t1: [Sample(s.t, obs_at(z=0.1, tilt=1.5)) for s in up(t0, t1)]  # noqa: E731
    assert task.check(up(0, 1.9)).status == "running"
    assert task.check(up(0, 2)).status == "passed"
    fell = up(0, 1) + down(1.02, 6)
    verdict = task.check(fell)
    assert (verdict.status, verdict.reason) == ("failed", "timeout")
    assert task.progress(fell) == pytest.approx(0.5)  # best 1 s of the 2 s window
    assert task.progress(down(0, 1)) == 0.0 and task.progress([]) == 0.0
    assert task.progress(up(0, 2)) == 0.99


def test_reach_progress_grows_with_closeness():
    task = compile_task(load(X2))
    far, near, there = (Sample(0.0, obs_at(z=z)) for z in (0.2, 0.7, 1.0))
    assert task.progress([far]) == 0.0
    assert 0.0 < task.progress([far, near]) < task.progress([far, there]) == 0.9


def test_english_states_robot_objects_and_every_term():
    text = render_english(load(X2))
    for part in ("Skydio X2", "(0.3, 0.2, 1) m", "at least 0.5 m", "0.4 rad", "not touching the floor",
                 "not touching the wall", "movable sphere ball", "fixed box wall", "8 seconds"):
        assert part in text
    assert "None" not in render_english(load(STAND))


# ---- gate -----------------------------------------------------------------------------------------------------------
def test_gate_accepts_tasks_a_do_nothing_controller_fails():
    validate_gate(load(X2))
    validate_gate(load(STAND))
    validate_gate(load(X2, randomize={"ranges": {"body_mass_scale": [0.8, 1.2], "latency_steps": [0, 1]}}))


def test_gate_rejects_trivial_goals():
    with pytest.raises(SpecError, match="already holds at reset"):
        validate_gate(load(X2, check=reached(at=[0, 0, 0.3], tol=0.25)))
    with pytest.raises(SpecError, match="trivially"):  # the ball falls to the target by itself
        validate_gate(load({"rig": "menagerie:robotstudio_so101", "goal": "push", "target": [0.2, 0.2, 0.05],
                            "tolerance": 0.03, "time_limit": 3,
                            "objects": [{**BALL, "pos": [0.2, 0.2, 0.3]}]}))


def test_gate_holds_the_reset_command_through_apply(robots):
    """Raw zero ctrl would drop this T1; its reset command keeps it up, so doing nothing passes and the task is trivial."""
    robot = mc.get_robot("booster_t1")
    n = robot.actuators["count"]
    xml = jointed_xml(robot, '<body name="Trunk"><freejoint/><geom type="box" size=".5 .5 .1" pos="0 0 -.1" mass="50"/>',
                      f'<keyframe><key name="home" qpos="0 0 .2 1 0 0 0{" 0" * n}" ctrl="{"0.2 " * n}"/></keyframe>')
    (robots / "booster_t1" / "t1.xml").write_text(xml)
    seen = []
    spec = load(STAND, time_limit=3, check=held(both({**ABOVE, "min_z": 0.1}, UPRIGHT)))
    task = compile_task(spec)
    apply = task.apply
    object.__setattr__(task, "apply", lambda m, d, a: (seen.append(np.array(a)), apply(m, d, a)))
    with pytest.raises(SpecError, match="trivially"):
        validate_gate(spec)
    assert seen and all(np.allclose(a, 0.2) for a in seen)


def test_gate_rejects_overlapping_objects():
    with pytest.raises(SpecError, match="ball.*overlaps"):
        validate_gate(load(X2, objects=[{**BALL, "pos": [0, 0, 0.3]}, WALL]))
    with pytest.raises(SpecError, match="overlaps"):  # two fixed props never make a contact, so this needs geometry
        validate_gate(load(X2, objects=[WALL, {**WALL, "name": "wall2", "pos": [-1, 0.1, 0.3]}], check=reached()))


def test_gate_rejects_unstable_scenes(robots):
    xml = drone_xml().replace('<option timestep=".01"/>', '<option timestep=".01" wind="1e9 0 0" density="1e9"/>')
    (robots / "skydio_x2" / "x2.xml").write_text(xml)
    with pytest.raises(SpecError, match="unstable"):
        validate_gate(load(X2))


def test_gate_has_a_cpu_budget(monkeypatch):
    monkeypatch.setattr(sp, "GATE_CPU_S", 0.0)
    with pytest.raises(SpecError, match="too slow"):
        validate_gate(load(X2))


def test_robot_that_does_not_match_the_manifest_is_refused(robots):
    (robots / "skydio_x2" / "x2.xml").write_text(drone_xml().replace('name="x2"', 'name="other"'))
    with pytest.raises(SpecError, match="x2"):
        compile_task(load(X2))


# ---- registry and download policy -----------------------------------------------------------------------------------
def test_only_reading_a_local_spec_file_may_download(robots, tmp_path, monkeypatch):
    """`POST /api/spec/check` also reaches validate_gate, so compiling must never start a download."""
    monkeypatch.delenv(menagerie.ROOT_ENV)
    monkeypatch.setenv(menagerie.CACHE_ENV, str(tmp_path / "empty"))
    asked = []

    def ensure(self, robot_id):
        asked.append(robot_id)
        monkeypatch.setenv(menagerie.ROOT_ENV, str(robots))
        return robots / robot_id

    monkeypatch.setattr(menagerie.MenagerieStore, "ensure", ensure)
    spec, path = load(X2), tmp_path / "spec.json"
    path.write_text(spec.to_json())
    with pytest.raises(SpecError, match="not downloaded"):
        validate_gate(spec)
    with pytest.raises(customtasks.CustomTaskError, match="not downloaded"):
        customtasks.register_spec(spec, tmp_path / "reg")
    assert not (tmp_path / "reg").exists()
    assert not asked
    assert customtasks.load_spec_file(path) == spec
    assert asked == ["skydio_x2"]


def test_failed_download_is_a_clean_error(tmp_path, monkeypatch):
    monkeypatch.setenv(menagerie.ROOT_ENV, str(tmp_path / "nothing"))
    path = tmp_path / "spec.json"
    path.write_text(load(X2).to_json())
    with pytest.raises(customtasks.CustomTaskError, match="skydio_x2"):
        customtasks.load_spec_file(path)


# ---- the real harness -----------------------------------------------------------------------------------------------
HOVER = '''
def reset(seed):
    pass

def control(obs, t):
    p, v, q, w = obs["base_pos"], obs["base_vel"], obs["base_quat"], obs["base_angvel"]
    goal = obs["target"]
    ax, ay = (max(-2.0, min(2.0, 1.5 * (goal[i] - p[i]) - 2.0 * v[i])) for i in (0, 1))
    lift = 1.325 * (9.81 + 6.0 * (goal[2] - p[2]) - 4.0 * v[2])
    roll, pitch = 2 * q[0] * q[1], 2 * q[0] * q[2]
    tx = 3.0 * (-ay / 9.81 - roll) - 0.5 * w[0]
    ty = 3.0 * (ax / 9.81 - pitch) - 0.5 * w[1]
    a, b = tx / (4 * 0.18), ty / (4 * 0.14)
    return [max(0.0, min(13.0, lift / 4 + s * a + r * b)) for s, r in ((-1, 1), (1, 1), (1, -1), (-1, -1))]
'''
IDLE = "def reset(seed):\n    pass\n\ndef control(obs, t):\n    return [0.0] * 4\n"


def test_evaluate_and_replay_through_the_sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv(customtasks.REGISTRY_ENV, str(tmp_path / "reg"))
    (tmp_path / "spec.json").write_text(load(X2).to_json())
    spec = customtasks.load_spec_file(tmp_path / "spec.json")
    task, _ = customtasks.register_spec(spec, tmp_path / "reg")
    assert customtasks.load_registered(task.name, tmp_path / "reg") is task
    good, idle = tmp_path / "good.py", tmp_path / "idle.py"
    good.write_text(HOVER)
    idle.write_text(IDLE)
    report = evaluate(task, good, [0, 1], tmp_path / "good", render=False)
    assert report.passed, [s.message for s in report.seeds]
    assert report.seeds[0].safety["total_steps"] > 0 and report.score == 1.0
    replayed = replay_report(tmp_path / "good" / "report.json")
    assert replayed and all(r.status == "verified" for r in replayed), replayed
    report = evaluate(task, idle, [0, 1], tmp_path / "idle", render=False)
    assert not report.passed and report.seeds[0].failure_reason == "timeout"
