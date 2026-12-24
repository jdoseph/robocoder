"""The 3D foreman (web/mascot/foreman.glb): valid, small, animatable and reproducible."""

import importlib.util
import json
import math
import struct
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GLB = ROOT / "web" / "mascot" / "foreman.glb"
GENERATOR = ROOT / "scripts" / "make_foreman_glb.py"
MAX_BYTES = 300 * 1000

# child -> parent. The site animates these by name, so renaming one is a breaking change.
PARENTS = {
    "foreman": None,
    "wheel": "foreman",
    "body": "foreman",
    "chest_light": "body",
    "head": "body",
    "face": "head",
    "eye_left": "face",
    "eye_right": "face",
    "hat": "head",
    "antenna": "hat",
    "arm_shoulder": "body",
    "arm_elbow": "arm_shoulder",
    "arm_hand": "arm_elbow",
    "claw_inner": "arm_hand",
    "claw_outer": "arm_hand",
}
MATERIALS = {"shell", "terracotta", "graphite", "rubber", "screen", "eyes", "chest_light"}


def parse(data):
    magic, version, length = struct.unpack_from("<4sII", data)
    assert (magic, version, length) == (b"glTF", 2, len(data))
    chunks, pos = [], 12
    while pos < length:
        size, kind = struct.unpack_from("<I4s", data, pos)
        assert size % 4 == 0 and pos + 8 + size <= length
        chunks.append((kind, data[pos + 8 : pos + 8 + size]))
        pos += 8 + size
    assert [kind for kind, _ in chunks] == [b"JSON", b"BIN\0"]
    return json.loads(chunks[0][1]), chunks[1][1]


@pytest.fixture(scope="module")
def glb():
    assert GLB.is_file(), f"missing {GLB}; run python scripts/make_foreman_glb.py"
    return parse(GLB.read_bytes())


def materials_of(gltf, node):
    if "mesh" not in node:
        return set()
    primitives = gltf["meshes"][node["mesh"]]["primitives"]
    return {gltf["materials"][p["material"]]["name"] for p in primitives}


def test_is_small_self_contained_gltf2(glb):
    gltf, _ = glb
    assert GLB.stat().st_size < MAX_BYTES
    assert gltf["asset"]["version"] == "2.0"
    # No loader plugins, no extra requests.
    assert "extensionsRequired" not in gltf
    assert "images" not in gltf
    assert all("uri" not in buffer for buffer in gltf["buffers"])


def test_named_nodes_and_hierarchy(glb):
    nodes = glb[0]["nodes"]
    parents = {node["name"]: None for node in nodes}
    assert len(parents) == len(nodes), "duplicate node names"
    for node in nodes:
        for child in node.get("children", []):
            assert parents[nodes[child]["name"]] is None, "a node has two parents"
            parents[nodes[child]["name"]] = node["name"]
    assert parents == PARENTS
    scene = glb[0]["scenes"][glb[0]["scene"]]
    assert [nodes[i]["name"] for i in scene["nodes"]] == ["foreman"]
    for node in nodes:
        assert "mesh" in node or node["name"] == "foreman", f"{node['name']} draws nothing"
        # Rest pose is baked into the meshes: animation starts from rotation 0, scale 1.
        assert not {"rotation", "scale", "matrix"} & node.keys()


def test_chest_light_and_eyes_have_their_own_material(glb):
    gltf, _ = glb
    assert {m["name"] for m in gltf["materials"]} == MATERIALS
    users = {}
    for node in gltf["nodes"]:
        for name in materials_of(gltf, node):
            users.setdefault(name, set()).add(node["name"])
    assert users["chest_light"] == {"chest_light"}
    assert users["eyes"] == {"eye_left", "eye_right"}
    by_name = {node["name"]: node for node in gltf["nodes"]}
    assert materials_of(gltf, by_name["chest_light"]) == {"chest_light"}
    # Lit from within: emission only, so setting `emissive` sets the visible colour.
    for material in gltf["materials"]:
        glows = material["name"] in {"chest_light", "eyes"}
        assert (max(material.get("emissiveFactor", [0])) > 0.5) == glows
        assert (material["pbrMetallicRoughness"]["baseColorFactor"][:3] == [0, 0, 0]) == glows


def read(glb, index):
    gltf, blob = glb
    accessor = gltf["accessors"][index]
    view = gltf["bufferViews"][accessor["bufferView"]]
    code, width = {5126: ("f", 4), 5123: ("H", 2)}[accessor["componentType"]]
    n = {"SCALAR": 1, "VEC3": 3}[accessor["type"]]
    assert view["byteOffset"] % 4 == 0
    assert accessor["count"] * n * width <= view["byteLength"]
    flat = struct.unpack_from(f"<{accessor['count'] * n}{code}", blob, view["byteOffset"])
    return [flat[i : i + n] for i in range(0, len(flat), n)]


def primitives(glb):
    """(node name, material name, positions, normals, triangles) for everything drawn."""
    gltf, _ = glb
    for mesh in gltf["meshes"]:
        for primitive in mesh["primitives"]:
            attributes = primitive["attributes"]
            flat = [i for (i,) in read(glb, primitive["indices"])]
            assert flat and len(flat) % 3 == 0
            yield (
                mesh["name"],
                gltf["materials"][primitive["material"]]["name"],
                read(glb, attributes["POSITION"]),
                read(glb, attributes["NORMAL"]),
                list(zip(*[iter(flat)] * 3)),
            )


def face_normal(p, q, r):
    u = [q[k] - p[k] for k in range(3)]
    v = [r[k] - p[k] for k in range(3)]
    return (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def test_geometry_is_well_formed(glb):
    gltf, blob = glb
    assert gltf["buffers"][0]["byteLength"] <= len(blob)
    for mesh in gltf["meshes"]:
        for primitive in mesh["primitives"]:
            index = primitive["attributes"]["POSITION"]
            rows, accessor = read(glb, index), gltf["accessors"][index]
            assert [min(c) for c in zip(*rows)] == pytest.approx(accessor["min"], abs=1e-6)
            assert [max(c) for c in zip(*rows)] == pytest.approx(accessor["max"], abs=1e-6)
    for name, _, positions, normals, triangles in primitives(glb):
        assert len(positions) == len(normals)
        assert all(math.hypot(*n) == pytest.approx(1, abs=1e-3) for n in normals), name
        for tri in triangles:
            assert max(tri) < len(positions)
            mean = [sum(c) for c in zip(*(normals[i] for i in tri))]
            assert dot(face_normal(*(positions[i] for i in tri)), mean) > 0, name


def test_wheel_and_eyes_pivot_at_their_centre(glb):
    """Otherwise a spinning wheel wobbles and a blink slides the eye."""
    for name, material, positions, _, _ in primitives(glb):
        if (name, material) == ("wheel", "rubber") or name in {"eye_left", "eye_right"}:
            _, ys, _ = zip(*positions)
            assert (min(ys) + max(ys)) / 2 == pytest.approx(0, abs=2e-3), name


def test_every_part_faces_outward(glb):
    """An inside-out part is culled from the front and shows its far wall instead."""
    for name, material, positions, _, triangles in primitives(glb):
        # Split into connected parts, joining vertices that share a position.
        parent = {p: p for p in positions}

        def find(p):
            while parent[p] != p:
                p = parent[p]
            return p

        for tri in triangles:
            a, b, c = (positions[i] for i in tri)
            parent[find(a)] = parent[find(b)] = find(c)
        parts = {}
        for tri in triangles:
            corners = [positions[i] for i in tri]
            parts.setdefault(find(corners[0]), []).append(corners)
        # The wheel well is the one surface seen from inside.
        sign = -1 if (name, material) == ("body", "rubber") else 1
        for faces in parts.values():
            if name in {"face", "eye_left", "eye_right", "chest_light"}:
                assert sum(face_normal(*f)[2] for f in faces) > 0, name
                continue
            points = [p for f in faces for p in f]
            centre = [(min(c) + max(c)) / 2 for c in zip(*points)]
            flux = sum(
                dot([sum(c) / 3 - m for c, m in zip(zip(*f), centre)], face_normal(*f))
                for f in faces
            )
            assert sign * flux > 0, f"{name}/{material} is inside out"


def test_committed_file_matches_generator():
    """Drift guard: the asset is exactly what the committed script builds."""
    spec = importlib.util.spec_from_file_location("make_foreman_glb", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.build() == GLB.read_bytes(), "run python scripts/make_foreman_glb.py"
