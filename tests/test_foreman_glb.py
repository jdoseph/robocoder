"""The 3D foreman (web/mascot/foreman.glb): small, rigged and smoothly animated. Reads the committed file; no Blender."""

import json
import math
import struct
from pathlib import Path

import pytest

GLB = Path(__file__).resolve().parents[1] / "web" / "mascot" / "foreman.glb"
MAX_BYTES = 300 * 1000

# bone -> parent bone. web/foreman3d.js and docs/MASCOT.md rely on these names.
BONES = {
    "root": None,
    "wheel": "root",
    "body": "root",
    "head": "body",
    "eyes": "head",
    "hat": "head",
    "antenna": "hat",
    "arm_shoulder": "body",
    "arm_elbow": "arm_shoulder",
    "arm_hand": "arm_elbow",
    "claw_inner": "arm_hand",
    "claw_outer": "arm_hand",
}
MATERIALS = {"shell", "terracotta", "graphite", "rubber", "screen", "eyes", "chest_light", "antenna_tip"}
GLOWS = {"eyes", "chest_light"}
LOOPS = {"idle": 12.8, "thinking": 4.8, "sleepy": 8.0}
ONE_SHOTS = {"pass": 3.6, "fail": 4.8, "retry": 3.0, "wave": 3.0}
CLIPS = LOOPS | ONE_SHOTS
WIDTH = {"SCALAR": 1, "VEC3": 3, "VEC4": 4, "MAT4": 16}
CODE = {5121: "B", 5123: "H", 5125: "I", 5126: "f"}


class Glb:
    def __init__(self, data):
        magic, version, length = struct.unpack_from("<4sII", data)
        assert (magic, version, length) == (b"glTF", 2, len(data))
        size, kind = struct.unpack_from("<I4s", data, 12)
        assert kind == b"JSON"
        self.json = json.loads(data[20 : 20 + size])
        assert data[24 + size : 28 + size] == b"BIN\0"
        self.blob = data[28 + size :]
        self.nodes = self.json["nodes"]
        self.parent = {c: i for i, n in enumerate(self.nodes) for c in n.get("children", [])}

    def read(self, index):
        accessor = self.json["accessors"][index]
        view = self.json["bufferViews"][accessor["bufferView"]]
        assert "byteStride" not in view and "sparse" not in accessor
        n, code = WIDTH[accessor["type"]], CODE[accessor["componentType"]]
        start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
        flat = struct.unpack_from(f"<{accessor['count'] * n}{code}", self.blob, start)
        return [flat[i : i + n] for i in range(0, len(flat), n)]

    def curves(self, clip):
        """{(bone, path): (times, interpolation, values)}"""
        animation = next(a for a in self.json["animations"] if a["name"] == clip)
        out = {}
        for channel in animation["channels"]:
            sampler = animation["samplers"][channel["sampler"]]
            key = (self.nodes[channel["target"]["node"]]["name"], channel["target"]["path"])
            times = [t for (t,) in self.read(sampler["input"])]
            out[key] = (times, sampler.get("interpolation", "LINEAR"), self.read(sampler["output"]))
        return out


@pytest.fixture(scope="module")
def glb():
    return Glb(GLB.read_bytes())


def rest(glb, bone, path):
    node = next(n for n in glb.nodes if n.get("name") == bone)
    return node.get(path, {"translation": (0, 0, 0), "rotation": (0, 0, 0, 1), "scale": (1, 1, 1)}[path])


def value_and_speed(curve, t):
    """Value and derivative of a cubic spline curve (glTF 2.0, appendix C)."""
    times, _, values = curve
    t = min(max(t, times[0]), times[-1])
    i = next((k for k in range(len(times) - 1) if t <= times[k + 1]), len(times) - 2)
    d = times[i + 1] - times[i]
    s = (t - times[i]) / d
    p0, m0 = values[3 * i + 1], values[3 * i + 2]
    m1, p1 = values[3 * i + 3], values[3 * i + 4]
    value = tuple(
        (2 * s**3 - 3 * s**2 + 1) * a + d * (s**3 - 2 * s**2 + s) * u + (3 * s**2 - 2 * s**3) * b + d * (s**3 - s**2) * v
        for a, u, b, v in zip(p0, m0, p1, m1)
    )
    speed = tuple(
        (6 * s**2 - 6 * s) * (a - b) / d + (3 * s**2 - 4 * s + 1) * u + (3 * s**2 - 2 * s) * v
        for a, u, b, v in zip(p0, m0, p1, m1)
    )
    return value, speed


def angle(q, r):
    """Degrees between two quaternions."""
    dot = sum(a * b for a, b in zip(q, r)) / math.hypot(*q) / math.hypot(*r)
    return math.degrees(2 * math.acos(min(1.0, abs(dot))))


def gap(path, a, b):
    """How far two values are apart, in units where 1 is just visible: a degree, 5 mm, 1% of size."""
    if path == "rotation":
        return angle(a, b)
    return math.dist(a, b) / (0.005 if path == "translation" else 0.01)


def test_is_small_self_contained_gltf2(glb):
    assert GLB.stat().st_size < MAX_BYTES
    assert glb.json["asset"]["version"] == "2.0"
    # No Draco, no meshopt, no textures, no extra requests: GLTFLoader alone reads it.
    assert "extensionsRequired" not in glb.json
    assert "images" not in glb.json
    assert all("uri" not in buffer for buffer in glb.json["buffers"])


def test_one_armature_with_the_documented_bones(glb):
    (skin,) = glb.json["skins"]
    joints = skin["joints"]
    names = {i: glb.nodes[i]["name"] for i in joints}
    assert {names[i]: names.get(glb.parent.get(i)) for i in joints} == BONES
    assert len(joints) == len(BONES)
    all_names = [n["name"] for n in glb.nodes]
    assert len(set(all_names)) == len(all_names), "duplicate node names: clips bind by name"
    for i in joints:  # rest axes are the world's, so rotation.x is the same turn on every bone
        assert angle(glb.nodes[i].get("rotation", (0, 0, 0, 1)), (0, 0, 0, 1)) < 0.01
        assert glb.nodes[i].get("scale", (1, 1, 1)) == pytest.approx((1, 1, 1), abs=1e-4)


def primitives(glb):
    for node in glb.nodes:
        if "mesh" in node:
            for primitive in glb.json["meshes"][node["mesh"]]["primitives"]:
                yield node, primitive, glb.json["materials"][primitive["material"]]["name"]


def test_every_mesh_hangs_from_a_bone_and_the_shell_bends(glb):
    joints = set(glb.json["skins"][0]["joints"])
    skinned = set()
    for i, node in enumerate(glb.nodes):
        if "mesh" in node and "skin" in node:
            skinned.add(node["name"])
        elif "mesh" in node:
            bone = {"chest_light": "body", "eye_left": "eyes", "eye_right": "eyes"}.get(node["name"], node["name"].removesuffix("_mesh"))
            assert glb.parent[i] in joints
            assert glb.nodes[glb.parent[i]]["name"] == bone
    assert skinned == {"shell"}
    names = [glb.nodes[j]["name"] for j in glb.json["skins"][0]["joints"]]
    blended = 0
    for node, primitive, _ in primitives(glb):
        if node["name"] != "shell":
            continue
        a = primitive["attributes"]
        for js, ws in zip(glb.read(a["JOINTS_0"]), glb.read(a["WEIGHTS_0"])):
            assert sum(ws) == pytest.approx(1, abs=1e-3)
            assert {names[j] for j, w in zip(js, ws) if w} <= {"body", "head"}
            blended += 0.05 < max(ws) < 0.95
    assert blended > 100


def test_glowing_parts_have_their_own_materials(glb):
    materials = {m["name"]: m for m in glb.json["materials"]}
    assert set(materials) == MATERIALS
    users = {}
    for node, _, material in primitives(glb):
        users.setdefault(material, set()).add(node["name"])
    assert users["chest_light"] == {"chest_light"}
    assert users["eyes"] == {"eye_left", "eye_right"}
    assert users["antenna_tip"] == {"antenna_mesh"}
    # Lit from within: emission only, so setting `emissive` sets the visible colour.
    for name in GLOWS:
        assert max(materials[name]["emissiveFactor"]) > 0.5
        assert materials[name]["pbrMetallicRoughness"]["baseColorFactor"][:3] == [0, 0, 0]


def test_eyes_have_the_expression_shapes(glb):
    eyes = [m for m in glb.json["meshes"] if m["name"].startswith("eye")]
    assert len(eyes) == 2
    for mesh in eyes:
        assert mesh["extras"]["targetNames"] == ["happy", "dot", "narrow", "tilt"]
        assert len(mesh["primitives"][0]["targets"]) == 4
        assert not any(mesh.get("weights", []))


def test_geometry_is_well_formed_and_smooth(glb):
    triangles = 0
    for node, primitive, material in primitives(glb):
        a = primitive["attributes"]
        points, normals = glb.read(a["POSITION"]), glb.read(a["NORMAL"])
        flat = [i for (i,) in glb.read(primitive["indices"])]
        assert max(flat) < len(points) == len(normals)
        assert all(math.hypot(*n) == pytest.approx(1, abs=1e-2) for n in normals)
        triangles += len(flat) // 3
        aligned = 0
        for i, j, k in zip(*[iter(flat)] * 3):
            u = [q - p for p, q in zip(points[i], points[j])]
            v = [q - p for p, q in zip(points[i], points[k])]
            face = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
            aligned += sum(f * sum(c) for f, c in zip(face, zip(normals[i], normals[j], normals[k]))) > 0
        assert aligned / (len(flat) / 3) > 0.98, f"{node['name']}/{material}: normals and winding disagree"
        # Smooth shading shares vertices; flat shading would need three per triangle.
        assert len(points) < 1.5 * len(flat) / 3 + 8, f"{node['name']}/{material} is faceted"
    assert 6_000 < triangles < 20_000


def test_clip_names_and_lengths(glb):
    lengths = {
        a["name"]: max(glb.json["accessors"][s["input"]]["max"][0] for s in a["samplers"])
        for a in glb.json["animations"]
    }
    assert lengths == pytest.approx(CLIPS, abs=0.02)


@pytest.mark.parametrize("clip", CLIPS)
def test_curves_are_cubic_on_bones_only(glb, clip):
    curves = glb.curves(clip)
    assert {bone for bone, _ in curves} <= set(BONES)
    for key, (times, interpolation, values) in curves.items():
        assert interpolation == "CUBICSPLINE", key
        assert len(values) == 3 * len(times)
        assert times[0] == pytest.approx(0, abs=1e-4)
        assert times == sorted(set(times))
        # One tangent per key: speed never jumps, so there is no visible kink between keys.
        for i in range(1, len(times) - 1):
            assert values[3 * i] == pytest.approx(values[3 * i + 2], abs=0.002), (key, times[i])


@pytest.mark.parametrize("clip", LOOPS)
def test_loops_are_seamless(glb, clip):
    for (bone, path), curve in glb.curves(clip).items():
        (first, v0), (last, v1) = value_and_speed(curve, 0), value_and_speed(curve, CLIPS[clip])
        assert gap(path, first, last) < 0.1, (bone, path)
        assert v0 == pytest.approx(v1, abs=0.002), (bone, path)


@pytest.mark.parametrize("clip", ONE_SHOTS)
def test_one_shots_start_and_end_at_rest(glb, clip):
    for (bone, path), curve in glb.curves(clip).items():
        for t in (0, CLIPS[clip]):
            value, speed = value_and_speed(curve, t)
            assert gap(path, value, rest(glb, bone, path)) < 0.3, (bone, path, t)
            assert max(map(abs, speed)) < 0.05, (bone, path, t)
        # It leaves the rest pose from a standstill: next to nothing in the first frame.
        if path == "translation":
            assert gap(path, value_and_speed(curve, 1 / 60)[0], rest(glb, bone, path)) < 0.2, bone


@pytest.mark.parametrize("clip", CLIPS)
def test_no_bone_jumps_between_frames(glb, clip):
    """At 60 fps nothing turns more than 8 degrees or moves more than 3 cm in one frame."""
    for (bone, path), curve in glb.curves(clip).items():
        if path == "scale":
            continue  # a blink is meant to be quick
        frames = [value_and_speed(curve, i / 60)[0] for i in range(int(CLIPS[clip] * 60) + 1)]
        step = max(angle(a, b) if path == "rotation" else math.dist(a, b) for a, b in zip(frames, frames[1:]))
        assert step < (8 if path == "rotation" else 0.03), (bone, path)


def extent(glb, clip, bone, path):
    """The furthest a bone gets from its rest pose, and when."""
    curve = glb.curves(clip)[bone, path]
    r = rest(glb, bone, path)
    return max((gap(path, value_and_speed(curve, i / 60)[0], r), i / 60) for i in range(int(CLIPS[clip] * 60) + 1))


def brim(glb, clip, t):
    """Height of the front of the brim over the middle of the hat."""
    curves = glb.curves(clip)
    x, y, z, w = value_and_speed(curves["hat", "rotation"], t)[0]
    drop = value_and_speed(curves["hat", "translation"], t)[0][1] - rest(glb, "hat", "translation")[1]
    return drop + (1 - 2 * (x * x + z * z)) * 0.144 + 2 * (y * z - w * x) * 0.359


def test_each_state_moves_the_hat_at_its_documented_time(glb):
    """docs/MASCOT.md, "Hat motion per state": positions are fractions of the clip."""
    lift = {clip: extent(glb, clip, "hat", "translation") for clip in ("pass", "retry")}
    assert lift["pass"][0] * 0.005 > 0.2 and 0.66 < lift["pass"][1] / 3.6 < 0.82
    assert lift["retry"][0] * 0.005 > 0.03 and 0.66 < lift["retry"][1] / 3.0 < 0.76
    # Fail and sleepy tip the front of the brim down to the eyes (0.1 below the hat's centre), then lift it clear.
    for clip, (start, end) in {"fail": (0.26, 0.5), "sleepy": (0.62, 0.84)}.items():
        assert all(brim(glb, clip, k / 20 * CLIPS[clip]) < -0.05 for k in range(21) if start < k / 20 < end), clip
        assert brim(glb, clip, 0) > 0.1 and brim(glb, clip, CLIPS[clip]) > 0.1
    assert extent(glb, "thinking", "hat", "rotation")[0] > 7
    assert extent(glb, "idle", "hat", "rotation")[0] > 2


def test_arm_acts_in_pass_fail_retry_and_wave(glb):
    for clip in ("pass", "fail", "retry", "wave"):
        assert extent(glb, clip, "arm_shoulder", "rotation")[0] > 45, clip
        assert extent(glb, clip, "arm_elbow", "rotation")[0] > 25, clip


def test_antenna_follows_through_in_every_clip(glb):
    """Nothing keys the antenna by hand: it is dragged by the hat, so it moves in every clip, and a little."""
    for clip in CLIPS:
        assert 0.3 < extent(glb, clip, "antenna", "rotation")[0] < 45, clip
