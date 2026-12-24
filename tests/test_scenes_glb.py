"""The Blender-built scenes (web/scenes): small, complete and smooth. Reads the committed files; no Blender."""

import math
import re
from pathlib import Path

import pytest

from test_foreman_glb import BONES, GLB, Glb, angle, gap, primitives, rest, value_and_speed

SCENES = GLB.parents[1] / "scenes"
MAX_BYTES = 300 * 1000
PARTS = {  # node -> parent; web/scenes3d.js and the clips rely on these names
    "cartpole": {"root": "cartpole_rig", "cart": "root", "pole": "cart", "wheel_left": "cart", "wheel_right": "cart", "status_light": "cart"},
    "arm": {
        "root": "arm_rig", "shoulder_pan": "root", "shoulder_lift": "shoulder_pan", "elbow_flex": "shoulder_lift", "wrist_flex": "elbow_flex",
        "wrist_roll": "wrist_flex", "gripper": "wrist_roll", "cube": "root", "target": "root", "status_light": "root",
    },
    "clipboard": {**{k: v or "clipboard_rig" for k, v in BONES.items()}, "clipboard": "arm_hand", "clipboard_mesh": "clipboard"},
}  # fmt: skip
CLIPS = {("cartpole", "balance"): 9.6, ("arm", "pick_place"): 9.6, ("arm", "reach"): 9.6, ("clipboard", "inspect"): 9.6}
FILES = {name: Glb((SCENES / f"{name}.glb").read_bytes()) for name in PARTS}


def at(curve, t):
    return value_and_speed(curve, t)[0]


def spin(q, v):
    """v turned by the quaternion q."""
    x, y, z, w = q
    n = x * x + y * y + z * z + w * w
    a = (y * v[2] - z * v[1], z * v[0] - x * v[2], x * v[1] - y * v[0])
    b = (y * a[2] - z * a[1], z * a[0] - x * a[2], x * a[1] - y * a[0])
    return tuple(p + 2 * (w * s + r) / n for p, s, r in zip(v, a, b))


def world(glb, curves, node, t, point=(0, 0, 0)):
    """Where a point on a node is at time t."""
    i = next(i for i, n in enumerate(glb.nodes) if n["name"] == node)
    while i is not None:
        name = glb.nodes[i]["name"]
        move, turn = (at(curves[name, p], t) if (name, p) in curves else rest(glb, name, p) for p in ("translation", "rotation"))
        point = tuple(a + b for a, b in zip(spin(turn, point), move))
        i = glb.parent.get(i)
    return point


def test_no_scene_is_left_untested():
    assert {p.stem for p in SCENES.glob("*.glb")} == set(PARTS)


@pytest.mark.parametrize("name", PARTS)
def test_is_a_small_self_contained_file_with_the_expected_parts(name):
    glb = FILES[name]
    assert (SCENES / f"{name}.glb").stat().st_size < MAX_BYTES
    # No Draco, no meshopt, no textures, no extra requests: GLTFLoader alone reads it.
    assert "extensionsRequired" not in glb.json and "images" not in glb.json
    assert all("uri" not in buffer for buffer in glb.json["buffers"])
    names = [n["name"] for n in glb.nodes]
    assert len(set(names)) == len(names), "duplicate node names: clips bind by name"
    parents = {n["name"]: glb.nodes[glb.parent[i]]["name"] for i, n in enumerate(glb.nodes) if i in glb.parent}
    assert PARTS[name].items() <= parents.items()
    triangles = 0
    for node, primitive, _ in primitives(glb):
        points, normals = (glb.read(primitive["attributes"][k]) for k in ("POSITION", "NORMAL"))
        flat = [i for (i,) in glb.read(primitive["indices"])]
        assert max(flat) < len(points) == len(normals), node["name"]
        triangles += len(flat) // 3
    assert 100 < triangles < 8_000


def test_clip_names_and_lengths():
    found = {
        (name, a["name"]): max(glb.json["accessors"][s["input"]]["max"][0] for s in a["samplers"])
        for name, glb in FILES.items() for a in glb.json["animations"]
    }  # fmt: skip
    assert found == pytest.approx(CLIPS, abs=0.02)


@pytest.mark.parametrize(("name", "clip"), CLIPS)
def test_clips_loop_without_a_seam_and_never_jump(name, clip):
    end = CLIPS[name, clip]
    curves = FILES[name].curves(clip)
    for (bone, path), curve in curves.items():
        assert bone in PARTS[name]
        assert curve[1] == "CUBICSPLINE"
        (first, v0), (last, v1) = value_and_speed(curve, 0), value_and_speed(curve, end)
        assert gap(path, first, last) < 0.1, (bone, path)
        assert v0 == pytest.approx(v1, abs=0.01), (bone, path)
        if path == "scale":
            continue  # a blink is meant to be quick
        frames = [at(curve, i / 60) for i in range(int(end * 60) + 1)]
        step = max(angle(a, b) if path == "rotation" else math.dist(a, b) for a, b in zip(frames, frames[1:]))
        assert step < (8 if path == "rotation" else 0.03), (bone, path)


def test_the_cart_stays_on_its_rail_and_leans_the_pole_into_every_move():
    glb = FILES["cartpole"]
    curves = glb.curves("balance")
    times = [i / 30 for i in range(int(9.6 * 30))]
    x = [world(glb, curves, "cart", t)[0] for t in times]
    lean = [world(glb, curves, "pole", t, (0, 0.7, 0))[0] - world(glb, curves, "pole", t)[0] for t in times]
    assert max(map(abs, x)) < 0.875 - 0.025 - 0.186  # rail end, stop, half a cart
    assert max(x) - min(x) > 0.6
    assert 0.05 < max(lean) < 0.25 and 0.05 < -min(lean) < 0.25  # it sways both ways and never falls
    push = [x[i - 10] - 2 * x[i] + x[i + 10 - len(x)] for i in range(len(x))]  # acceleration over a third of a second
    assert sum(p * a for p, a in zip(push, lean)) > 0.6 * math.hypot(*push) * math.hypot(*lean)
    # wheels roll without slipping
    t0, t1 = 0.6, 1.0
    turned = angle(at(curves["wheel_left", "rotation"], t0), at(curves["wheel_left", "rotation"], t1))
    moved = world(glb, curves, "cart", t1)[0] - world(glb, curves, "cart", t0)[0]
    assert math.radians(turned) * 0.06 == pytest.approx(abs(moved), abs=0.004)
    up = lambda t: spin(at(curves["wheel_left", "rotation"], t), (0, 1, 0))  # noqa: E731
    (x0, y0, _), (x1, y1, _) = up(t0), up(t1)
    assert (x1 * y0 - x0 * y1) * moved > 0  # and forwards: clockwise from the front when the cart goes right


TIP = (0, -0.24, 0)  # from the wrist_roll joint to between the fingertips


def test_the_arm_carries_the_cube_both_ways_and_leaves_it_still():
    glb = FILES["arm"]
    curves = glb.curves("pick_place")
    centre = lambda t: world(glb, curves, "cube", t)  # noqa: E731
    tip = lambda t: world(glb, curves, "wrist_roll", t, TIP)  # noqa: E731
    for start in (0, 4.8):
        for k in range(45):  # carried: it moves with the fingers
            t = start + 1.24 + k * 0.05
            off = [a - b for a, b in zip(centre(t), tip(t))]
            assert abs(off[1] - 0.027) < 0.01 and math.hypot(off[0], off[2]) < 0.02, (t, off)
        jaw = [angle(at(curves["gripper", "rotation"], start + t), (0, 0, 0, 1)) for t in (0.5, 1.3, 2.4, 3.4, 4.6)]
        assert jaw[0] > 15 and max(jaw[1:4]) < 1 and jaw[4] > 15, jaw  # open, closed on the cube, open
        a, b = centre(start + 3.6), centre(start + 4.7)
        assert math.dist(a, b) < 0.003 and a[1] == pytest.approx(0.055, abs=0.003)  # put down: flat and still
    assert math.dist(centre(0.5), centre(4.7)) > 0.7
    low = min(tip(i / 30)[1] for i in range(288))
    assert low > 0.01, "the fingers go through the table"


def test_the_arm_reaches_every_target_and_holds():
    glb = FILES["arm"]
    curves = glb.curves("reach")
    spots = set()
    for k in range(4):
        goal = world(glb, curves, "target", k * 2.4 + 1.5)
        tips = [world(glb, curves, "wrist_roll", k * 2.4 + 1.5 + i * 0.05, TIP) for i in range(7)]  # 1.5 to 1.8 s
        assert all(0.042 < math.dist(tip, goal) < 0.06 for tip in tips), k  # at its skin, radius 0.042
        assert max(math.dist(tip, tips[0]) for tip in tips) < 0.005, k  # and still
        spots.add(tuple(round(v, 1) for v in goal))
    assert len(spots) == 4


def test_the_clipboard_clip_fits_foremans_own_skeleton():
    """The clip moves the bones of foreman.glb, so both files need the same rest pose."""
    foreman = Glb(GLB.read_bytes())
    prop = FILES["clipboard"]
    for bone in BONES:
        for path in ("translation", "rotation"):
            assert gap(path, rest(prop, bone, path), rest(foreman, bone, path)) < 0.01, bone


def test_foreman_watches_the_cart():
    prop, robot = FILES["clipboard"].curves("inspect"), FILES["cartpole"].curves("balance")
    yaw = lambda t, bone="head": spin(at(prop[bone, "rotation"], t), (0, 0, 1))[0]  # noqa: E731
    assert at(robot["cart", "translation"], 1.9)[0] > 0.3 and at(robot["cart", "translation"], 4.4)[0] < -0.3
    assert yaw(1.9) > yaw(4.4) + 0.1 and yaw(1.9, "eyes") > yaw(4.4, "eyes") + 0.05


def test_every_robot_scene_has_a_small_poster_and_every_model_exists():
    script = (SCENES.parent / "scenes3d.js").read_text(encoding="utf-8")
    scenes = set(re.findall(r'^  (\w+): \{(?: models|$)', script, re.M))
    assert scenes == {"cartpole", "reach", "pick_place", "inspect"}
    assert set(re.findall(r'\["(\w+)", "(\w+)", \d\]', script)) == set(CLIPS)
    assert set(re.findall(r'\["(\w+)", \[', script)) == {"cartpole", "arm", "foreman"}  # the models that show
    assert {p.stem for p in SCENES.glob("*.png")} == scenes - {"inspect"}  # there the 2D foreman and the cart-pole stand in
    for poster in SCENES.glob("*.png"):
        data = poster.read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) < 80_000
        assert (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")) == (600, 400)
