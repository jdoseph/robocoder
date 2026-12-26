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
    "biped": {
        "root": "biped_rig", "torso": "root", "thigh_l": "torso", "shin_l": "thigh_l", "foot_l": "shin_l", "thigh_r": "torso", "shin_r": "thigh_r",
        "foot_r": "shin_r", "ram_left": "root", "ram_right": "root", "status_light": "torso",
    },
    "push": {"root": "push_rig", "bridge": "root", "carriage": "bridge", "block": "root", "goal": "root", "wall": "root", "wall_mesh": "wall", "status_light": "carriage"},
    "swingup": {"root": "swingup_rig", "cart": "root", "pole": "cart", "wheel_left": "cart", "wheel_right": "cart", "status_light": "cart"},
    "acrobot": {"root": "acrobot_rig", "link1": "root", "link2": "link1", "goal_mesh": "root", "status_light": "root"},
    "gantry": {
        "root": "gantry_rig", "carriage": "root", "gripper": "carriage", "finger_l": "gripper", "finger_r": "gripper", "box": "root",
        "pad_left": "root", "pad_right": "root", "wall_mesh": "root", "status_light": "carriage",
    },
    "insert": {
        "root": "insert_rig", "shoulder_pan": "root", "shoulder_lift": "shoulder_pan", "elbow_flex": "shoulder_lift", "wrist_flex": "elbow_flex",
        "wrist_roll": "wrist_flex", "gripper": "wrist_roll", "peg": "root", "peg_mesh": "peg", "socket": "root", "socket_mesh": "socket",
    },
    "clipboard": {**{k: v or "clipboard_rig" for k, v in BONES.items()}, "clipboard": "arm_hand", "clipboard_mesh": "clipboard"},
}  # fmt: skip
CLIPS = {("cartpole", "balance"): 9.6, ("arm", "pick_place"): 9.6, ("arm", "reach"): 9.6, ("biped", "recover"): 9.6, ("push", "push"): 9.6, ("swingup", "swingup"): 9.6, ("acrobot", "acrobot"): 12.0, ("gantry", "gantry"): 9.6, ("insert", "insert"): 12.0, ("clipboard", "inspect"): 9.6}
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
        fast = 20 if (name, bone[:5]) == ("swingup", "wheel") else 8  # small wheels under a quick cart
        assert step < (fast if path == "rotation" else 0.03), (bone, path)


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


def extent(glb, node, axis):
    """Smallest and largest coordinate of a node's mesh along an axis, at rest."""
    points = [p for n, primitive, _ in primitives(glb) if n["name"] == node for p in glb.read(primitive["attributes"]["POSITION"])]
    i = next(i for i, n in enumerate(glb.nodes) if n["name"] == node)
    base = 0.0
    while i is not None:
        base += glb.nodes[i].get("translation", (0, 0, 0))[axis]
        i = glb.parent.get(i)
    return base + min(p[axis] for p in points), base + max(p[axis] for p in points)


def test_the_biped_is_pushed_twice_steps_and_stays_up():
    glb = FILES["biped"]
    curves = glb.curves("recover")
    sole = extent(glb, "foot_l_mesh", 1)[0] - world(glb, {}, "foot_l", 0)[1]
    deck = 0.03
    times = [i / 30 for i in range(288)]
    steps = {"foot_l": set(), "foot_r": set()}
    for t in times:
        up = [a - b for a, b in zip(world(glb, curves, "torso", t, (0, 1, 0)), world(glb, curves, "torso", t))]
        assert abs(math.degrees(math.atan2(up[0], up[1]))) < 28  # the task fails at 0.5 rad
        for foot in steps:
            for x in (-0.13, 0.13):  # heel and toe: flat, and never through the deck
                assert world(glb, curves, foot, t, (x, sole, 0))[1] > deck - 0.004, (foot, t)
        ankles = {foot: world(glb, curves, foot, t) for foot in steps}
        low = [f for f in ankles if ankles[f][1] + sole < deck + 0.004]
        assert low, t  # one foot always stands
        for f in low:
            steps[f].add(round(ankles[f][0], 2))
        for side in "lr":  # knees bend forwards only, like the task's
            x, y, z, w = at(curves[f"shin_{side}", "rotation"], t)
            assert -90 < math.degrees(2 * math.atan2(z, w)) < -5, (side, t)
    assert max(steps["foot_l"]) - min(steps["foot_l"]) < 0.02  # planted: no sliding
    assert min(steps["foot_r"]) == pytest.approx(-0.13, abs=0.011) and max(steps["foot_r"]) == pytest.approx(0.13, abs=0.011)


def test_the_rams_touch_the_biped_push_him_away_and_never_enter_him_or_leave_their_sleeves():
    glb = FILES["biped"]
    curves = glb.curves("recover")
    chest_y, pad_half, chest_half = 0.27, 0.03, 0.092
    for ram, side, start in (("ram_left", 1, 1.3), ("ram_right", -1, 6.1)):
        gaps = []
        for i in range(288):
            chest = world(glb, curves, "torso", i / 30, (0, chest_y, 0))
            gaps.append(side * (chest[0] - world(glb, curves, ram, i / 30)[0]) - pad_half - chest_half)
        assert -0.006 < min(gaps) < 0.004, ram  # it touches, no more
        touch = next(i for i, g in enumerate(gaps) if g < 0.006) / 30
        assert start - 0.2 < touch < start + 0.3 and gaps[0] > 0.1, ram
        lean = lambda t: world(glb, curves, "torso", t, (0, 1, 0))[0] - world(glb, curves, "torso", t)[0]  # noqa: E731
        assert side * (lean(start + 0.35) - lean(start - 0.2)) > 0.15, ram  # away from the push
        tail = max(extent(glb, f"{ram}_mesh", 0), key=abs)
        stroke = max(side * at(curves[ram, "translation"], i / 30)[0] - side * rest(glb, ram, "translation")[0] for i in range(288))
        assert abs(tail) - stroke > 0.55, ram  # still inside


def test_the_pusher_moves_the_block_by_contact_onto_the_goal_and_through_the_gap():
    glb = FILES["push"]
    curves = glb.curves("push")
    ball_r, half = 0.042, 0.085
    ball = lambda t: world(glb, curves, "carriage", t)  # noqa: E731

    def offset(t):
        """The ball's place seen from the block."""
        x, y, z, w = at(curves["block", "rotation"], t)
        return spin((-x, -y, -z, w), [a - b for a, b in zip(ball(t), world(glb, curves, "block", t))])

    moved = 0
    for i in range(1, 576):
        t = i / 60
        x, _, z = offset(t)
        apart = math.hypot(max(abs(x) - half, 0), max(abs(z) - half, 0)) - ball_r
        assert apart > -0.004, t  # never inside the block
        a, b = world(glb, curves, "block", t - 1 / 60), world(glb, curves, "block", t)
        if math.dist(a, b) > 0.001:
            moved += 1
            assert apart < 0.005, t  # it moves only while touched
            assert (b[0] - a[0]) * (b[0] - ball(t)[0]) > 0, t  # and away from the ball
    assert moved > 150
    for t in (3.0, 7.8):  # both pushes end on the goal, and the goal waits for them
        assert math.dist(world(glb, curves, "block", t)[::2], world(glb, curves, "goal", t)[::2]) < 0.005
    assert math.dist(world(glb, curves, "block", 3.0), world(glb, curves, "block", 7.8)) > 0.75

    # block_push_wall shows the same clip with the wall
    points = [p for n, primitive, _ in primitives(glb) if n["name"] == "wall_mesh" for p in glb.read(primitive["attributes"]["POSITION"])]
    gap, thick = min(abs(p[2]) for p in points), max(abs(p[0]) for p in points)
    for i in range(576):
        t = i / 60
        turned = at(curves["block", "rotation"], t)
        centre = world(glb, curves, "block", t)
        corners = [spin(turned, (sx * half, 0, sz * half)) for sx in (-1, 1) for sz in (-1, 1)]
        if min(centre[0] + c[0] for c in corners) < thick and max(centre[0] + c[0] for c in corners) > -thick:
            assert max(abs(centre[2] + c[2]) for c in corners) < gap - 0.01, t
        x, _, z = ball(t)
        if abs(x) < thick + ball_r:
            assert abs(z) + ball_r < gap - 0.01, t


def tilt(glb, curves, node, t):
    """How far a link that hangs down at rest is turned about z, in radians from -pi to pi."""
    (x0, y0, _), (x1, y1, _) = world(glb, curves, node, t), world(glb, curves, node, t, (0, -1, 0))
    return math.atan2(x1 - x0, y0 - y1)


def rate(f, t, h=0.03):
    """First derivative; f may return angles that wrap."""
    return math.remainder(f(t + h) - f(t - h), 2 * math.pi) / (2 * h)


def broken_law(momentum, force, end, window):
    """How far a clip is from momentum' = force, relative to the force: 0 obeys it. Compared over windows of time, because
    the sparse keys of a clip make second derivatives noisy."""
    starts = [0.1 + i * (end - 0.2 - window) / 100 for i in range(100)]
    gained = [momentum(t + window) - momentum(t) for t in starts]
    given = [sum(force(t + window * (k + 0.5) / 40) for k in range(40)) * window / 40 for t in starts]
    return math.dist(gained, given) / math.hypot(*given)


def test_the_cart_swings_the_hanging_pole_up_balances_it_and_lets_it_down():
    glb = FILES["swingup"]
    curves = glb.curves("swingup")
    x = lambda t: world(glb, curves, "cart", t)[0]  # noqa: E731
    q = lambda t: tilt(glb, curves, "pole", t)  # noqa: E731
    length = 0.55
    assert abs(q(0)) < 0.01 and abs(x(0)) < 0.005
    assert all(abs(q(4.3 + i / 10)) > math.pi - 0.02 for i in range(11))  # it stands for a second
    assert max(q(i / 30) for i in range(120)) > 0.5 and min(q(i / 30) for i in range(100)) < -0.8  # it needs more than one swing
    ball = 0.043
    for i in range(288):
        t = i / 30
        assert abs(x(t)) < 0.875 - 0.025 - 0.186, t  # rail end, stop, half a cart
        assert world(glb, curves, "pole", t, (0, -length, 0))[1] - ball > 0.04 + 0.01, t  # over the feet of the stand
        assert at(curves["wheel_left", "rotation"], t) == pytest.approx(at(curves["wheel_right", "rotation"], t), abs=0.01)
    # Only the cart moves the pole: length q'' = -g sin q - x'' cos q, for one gravity g.
    g = length * (11 / 3.9) ** 2
    pushed = lambda t: (rate(x, t + 0.02) - rate(x, t - 0.02)) / 0.04  # noqa: E731
    force = lambda t: -g * math.sin(q(t)) - pushed(t) * math.cos(q(t))  # noqa: E731
    assert broken_law(lambda t: length * rate(q, t), force, 9.6, 0.4) < 0.08
    # wheels roll without slipping
    turned = angle(at(curves["wheel_left", "rotation"], 2.0), at(curves["wheel_left", "rotation"], 2.2))
    assert math.radians(turned) * 0.06 == pytest.approx(abs(x(2.2) - x(2.0)), abs=0.004)


def test_the_acrobot_swings_its_tip_over_the_line_with_its_elbow_alone():
    glb = FILES["acrobot"]
    curves = glb.curves("acrobot")
    link, pivot = 0.36, 0.84
    q1, q12 = (lambda t: tilt(glb, curves, "link1", t)), (lambda t: tilt(glb, curves, "link2", t))
    tip = lambda t: world(glb, curves, "link2", t, (0, -link, 0))  # noqa: E731
    low, high = extent(glb, "goal_mesh", 1)
    assert (low + high) / 2 == pytest.approx(pivot + 1.6 * link, abs=0.002)  # the task's line
    assert tip(0)[1] == pytest.approx(pivot - 2 * link, abs=0.002)
    assert all(tip(5.2 + i / 10)[1] > high + 0.1 for i in range(17))  # it stays up there
    assert min(tip(i / 30)[1] for i in range(360)) - 0.034 > 0.04  # over the floor and the feet
    # The link planes are apart, so the links pass each other, the frame and the line.
    assert extent(glb, "link1_mesh", 2)[0] > extent(glb, "goal_mesh", 2)[1]
    ball_back = 0.085 - 0.034
    hub_front = max(p[2] for n, primitive, _ in primitives(glb) if n["name"] == "link1_mesh" for p in glb.read(primitive["attributes"]["POSITION"]) if p[1] > -link / 2)
    assert hub_front < ball_back

    # The shoulder has no motor: the angular momentum about the pivot changes by gravity alone.
    def momentum(t):
        a, b, wa, wb = q1(t), q12(t), rate(q1, t), rate(q12, t)
        return (4 / 3) * wa + (1 / 3) * wb + 0.5 * math.cos(b - a) * (wa + wb)

    g = (15 / 5.2) ** 2
    assert broken_law(momentum, lambda t: -g * (1.5 * math.sin(q1(t)) + 0.5 * math.sin(q12(t))), 12.0, 0.6) < 0.1


def test_the_gantry_lifts_the_box_over_the_wall_onto_the_pad_and_lets_go():
    glb = FILES["gantry"]
    curves = glb.curves("gantry")
    half, thick, tall = 0.057, 0.019, 0.076  # box; finger
    top = 0.12
    wall_x, wall_y = extent(glb, "wall_mesh", 0)[1], extent(glb, "wall_mesh", 1)[1]
    assert wall_y - top == pytest.approx(0.19, abs=0.002)
    size = lambda pad, t: at(curves[pad, "scale"], t)[0]  # noqa: E731
    for i in range(576):
        t = i / 60
        crate, left, right = (world(glb, curves, n, t) for n in ("box", "finger_l", "finger_r"))
        gaps = (crate[0] - half - left[0] - thick, right[0] - thick - crate[0] - half)
        assert min(gaps) > -0.003 or min(left[1], right[1]) - tall > crate[1] + half, t  # fingers never enter the box
        assert min(left[1], right[1]) - tall > top + 0.002 and crate[1] - half > top - 0.002, t
        if crate[1] - half > top + 0.004:
            assert max(gaps) < 0.004 and abs(crate[1] - left[1]) < 0.04, t  # in the air only when held
        bottom = min(crate[1] - half, left[1] - tall)
        if min(abs(left[0]), abs(right[0]), abs(crate[0])) < wall_x + half + 0.01 or left[0] < 0 < right[0]:
            assert bottom > wall_y + 0.02, t
        if t > 0:
            before = world(glb, curves, "box", t - 1 / 60)
            if math.dist(before, crate) > 0.001:
                assert max(gaps) < 0.004, t
    for t, pad, other in ((3.7, "pad_right", "pad_left"), (8.5, "pad_left", "pad_right")):  # let go on the lit pad, resting
        x, y, _ = world(glb, curves, "box", t + 0.3)
        assert x == pytest.approx(world(glb, curves, pad, t)[0], abs=0.003) and y - half == pytest.approx(top, abs=0.002)
        assert size(pad, t + 0.3) > 0.98 and abs(size(other, t)) < 0.02
        assert x - half - world(glb, curves, "finger_l", t + 0.4)[0] - thick > 0.05


def test_the_arm_turns_the_peg_to_match_the_socket_and_drops_it_in():
    glb, arm = FILES["insert"], FILES["arm"]
    for bone in ("shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"):  # the clip moves the bones of arm.glb
        assert math.dist(rest(glb, bone, "translation"), rest(arm, bone, "translation")) < 1e-5, bone
    curves = glb.curves("insert")
    left, right = extent(glb, "peg_mesh", 0)
    low, top = extent(glb, "peg_mesh", 1)
    half, tall = (right - left) / 2, top - low
    assert tall / (2 * half) == pytest.approx(2.5, abs=0.03)  # the proportions of the task's 2 x 2 x 5 cm
    floor, rim = extent(glb, "socket_mesh", 1)
    offset = [world(glb, {}, "socket_mesh", 0)[k] - world(glb, {}, "socket", 0)[k] for k in range(3)]
    walls = [[a + b for a, b in zip(p, offset)] for n, primitive, _ in primitives(glb) if n["name"] == "socket_mesh" for p in glb.read(primitive["attributes"]["POSITION"])]
    hole = min(max(abs(x), abs(z)) for x, y, z in walls if y > 0.01)
    assert floor == pytest.approx(0, abs=1e-4) and hole / half == pytest.approx(1.1, abs=0.02)  # and of its 2.2 cm hole
    peg = lambda t: world(glb, curves, "peg", t)  # noqa: E731
    tip = lambda t: world(glb, curves, "wrist_roll", t, TIP)  # noqa: E731

    def yaw(node, t):
        x, y, z = (a - b for a, b in zip(world(glb, curves, node, t, (1, 0, 0)), world(glb, curves, node, t)))
        assert abs(y) < 0.01, (node, t)  # upright
        return math.degrees(math.atan2(-z, x))

    def apart(a, b):
        """Between two squares: modulo 90 degrees."""
        return abs(math.remainder(a - b, 90))

    socket = world(glb, curves, "socket", 0)
    assert apart(yaw("peg", 0), yaw("socket", 0)) > 25
    inside = 0
    for i in range(720):
        t = i / 60
        x, y, z = peg(t)
        assert math.dist(world(glb, curves, "socket", t), socket) < 1e-4 and y - tall / 2 > -0.003, t
        assert apart(yaw("wrist_roll", t), yaw("peg", t)) < 1.5 or tip(t)[1] > y + tall / 2, t  # jaws flat on the peg
        if y - tall / 2 > 0.004:  # in the air only when held
            assert angle(at(curves["gripper", "rotation"], t), (0, 0, 0, 1)) < 1.5, t
            assert math.dist((x, z), tip(t)[::2]) < 0.012 and abs(tip(t)[1] - y - tip(1.3)[1] + peg(1.3)[1]) < 0.012, t
        near = math.hypot(x - socket[0], z - socket[2]) < 1.5 * (hole + half)
        if near and y - tall / 2 < rim + 0.002:  # in the hole, never in its walls
            inside += 1
            turn_back = math.radians(yaw("peg", t) - yaw("socket", t))
            wide = half * (abs(math.cos(turn_back)) + abs(math.sin(turn_back)))
            s = math.radians(yaw("socket", t))
            dx, dz = x - socket[0], z - socket[2]
            assert max(abs(dx * math.cos(s) - dz * math.sin(s)), abs(dx * math.sin(s) + dz * math.cos(s))) + wide < hole, t
        if near:
            assert tip(t)[1] > rim + 0.01, t  # the fingers stay above the socket
    assert inside > 120
    for t in (5.6, 6.0, 6.4):  # let go: it stands in the hole on the table
        assert math.dist(peg(t), (socket[0], tall / 2, socket[2])) < 0.003 and tip(t)[1] > peg(t)[1]
        assert angle(at(curves["gripper", "rotation"], t), (0, 0, 0, 1)) > 15
    # the wrist alone turns it, over the socket
    over = [i / 60 for i in range(360) if math.dist(peg(i / 60)[::2], socket[::2]) < 0.004]
    rolled = angle(at(curves["wrist_roll", "rotation"], over[0]), at(curves["wrist_roll", "rotation"], over[-1]))
    assert rolled > 25 and peg(over[0])[1] - tall / 2 > rim + 0.03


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
    assert scenes == {"cartpole", "reach", "pick_place", "biped", "push", "push_wall", "swingup", "acrobot", "gantry", "insert", "inspect"}
    assert set(re.findall(r'\["(\w+)", "(\w+)", \d\]', script)) == set(CLIPS)
    assert set(re.findall(r'\["(\w+)", \[', script)) == {"cartpole", "arm", "biped", "push", "swingup", "acrobot", "gantry", "foreman"}  # the models that show
    assert {p.stem for p in SCENES.glob("*.png")} == scenes - {"inspect"}  # there the 2D foreman and the cart-pole stand in
    for poster in SCENES.glob("*.png"):
        data = poster.read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) < 80_000
        assert (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")) == (600, 400)
