"""Build web/mascot/foreman.glb, the rigged and animated 3D foreman mascot, with Blender 4.5 LTS.

    blender -b --factory-startup --python-exit-code 1 --python scripts/foreman_blender.py

Blender is needed only to rebuild the file; the site, the tests and CI use the committed .glb.
Everything here is written in glTF axes: +Y up, foreman faces +Z, so its left (the arm side) is +X.
The ground is y = 0 and one unit is 500 px of web/mascot/pose-front.png. Every bone's rest axes are
those world axes, so a turn about x is the same turn on every bone.
"""

from math import asin, atan2, cos, hypot, pi, radians, sin
from pathlib import Path

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector

OUT = Path(__file__).resolve().parents[1] / "web" / "mascot" / "foreman.glb"
FPS = 60

# name: (sRGB colour, roughness). Glowing materials are emissive on black, so they look the same in any light.
MATERIALS = {
    "shell": ("#f1efec", 0.42),
    "terracotta": ("#cd5c36", 0.55),
    "antenna_tip": ("#cd5c36", 0.55),
    "graphite": ("#4c4e52", 0.38),
    "rubber": ("#2b2c2e", 0.8),
    "screen": ("#08080a", 0.2),
    "eyes": ("#ffc061", 0.5),
    "chest_light": ("#ffc061", 0.4),
}
GLOWS = {"eyes", "chest_light"}

SHOULDER = (0.41, 0.806, 0.0)
ELBOW = (0.464, 0.624, 0.0)
WRIST = (0.466, 0.368, 0.0)
AXLE = (0.0, 0.17, 0.0)
HAT = (0.0, 1.02, 0.0)
CHEST_Y = 0.45
EYE_X, EYE_Y = 0.11, 0.936

# bone: (parent, pivot); parents come first
BONES = {
    "root": (None, (0.0, 0.0, 0.0)),
    "wheel": ("root", AXLE),
    "body": ("root", AXLE),
    "head": ("body", (0.0, 0.62, 0.0)),
    "eyes": ("head", (0.0, EYE_Y, 0.0)),  # on the head's own axis: a turn slides both eyes round the screen
    "hat": ("head", HAT),
    "antenna": ("hat", (0.0, 1.37, 0.0)),
    "arm_shoulder": ("body", SHOULDER),
    "arm_elbow": ("arm_shoulder", ELBOW),
    "arm_hand": ("arm_elbow", WRIST),
    "claw_inner": ("arm_hand", (WRIST[0] - 0.018, WRIST[1] - 0.005, 0.0)),
    "claw_outer": ("arm_hand", (WRIST[0] + 0.018, WRIST[1] - 0.005, 0.0)),
}


def blender(p):
    """glTF axes to Blender's (+Z up, front is -Y)."""
    return Vector((p[0], -p[2], p[1]))


def add(a, b, scale=1.0):
    return tuple(x + y * scale for x, y in zip(a, b))


def unit(a):
    return tuple(x / hypot(*a) for x in a)


def smoothstep(x):
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


def turns(n):
    return [2 * pi * i / n for i in range(n)]


# --- the capsule shell ---------------------------------------------------------------------------

# (radius, y) up the side of pose-front.png; above the brim the crown is flatter, so a sinking hat does not show it
KNOTS = np.array([
    (0.100, 0.08), (0.148, 0.12), (0.184, 0.16), (0.229, 0.22), (0.282, 0.32), (0.315, 0.42),
    (0.334, 0.52), (0.3455, 0.64), (0.349, 0.76), (0.345, 0.88), (0.334, 1.00), (0.308, 1.11),
    (0.262, 1.185), (0.180, 1.237), (0.090, 1.262), (0.0, 1.27),
])  # fmt: skip


def spline(knots, steps):
    """Catmull-Rom through the knots."""
    p = np.vstack([knots[:1], knots, knots[-1:]])
    out = []
    for a, b, c, d in zip(p, p[1:], p[2:], p[3:]):
        for t in np.arange(steps) / steps:
            out.append(0.5 * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t**2 + (3 * b - a - 3 * c + d) * t**3))
    return np.array([*out, knots[-1]])


SIDE = spline(KNOTS, 12)


def on_side(theta, y, out=0.0):
    """Point on the shell, raised by `out`; theta 0 is the front, +90 degrees the arm side."""
    i = int(np.clip(np.searchsorted(SIDE[:, 1], y), 1, len(SIDE) - 1))
    (r0, y0), (r1, y1) = SIDE[i - 1], SIDE[i]
    r = r0 + (r1 - r0) * (y - y0) / (y1 - y0)
    ra, ya = SIDE[max(i - 3, 0)]
    rb, yb = SIDE[min(i + 2, len(SIDE) - 1)]
    slope = hypot(yb - ya, ra - rb)
    r, y = r + out * (yb - ya) / slope, y + out * (ra - rb) / slope
    return (r * sin(theta), y, r * cos(theta))


def on_front(x, y, out=0.0):
    """Project a front-view (x, y) onto the shell."""
    return on_side(asin(x / on_side(0.0, y)[2]), y, out)


# --- meshes: every part is (mesh data with its modifiers applied) ----------------------------------


def part(points, faces, material, bevel=0.0):
    """A piece in one material: merge doubles, face outward, round the edges."""
    bm = bmesh.new()
    vertices = [bm.verts.new(blender(p)) for p in points]
    for face in faces:
        bm.faces.new([vertices[i] for i in face])
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new("part")
    bm.to_mesh(mesh)
    bm.free()
    if not bevel:
        return mesh, material
    thing = bpy.data.objects.new("part", mesh)
    bpy.context.collection.objects.link(thing)
    modifier = thing.modifiers.new("bevel", "BEVEL")
    modifier.width, modifier.segments, modifier.limit_method, modifier.angle_limit = bevel, 1, "ANGLE", radians(40)
    done = bpy.data.meshes.new_from_object(thing.evaluated_get(bpy.context.evaluated_depsgraph_get()))
    bpy.data.objects.remove(thing)
    return done, material


def skin(rows, caps=None):
    """Points and quads over rows of points that each go round a closed loop."""
    n = len(rows[0])
    faces = [
        (i * n + j, i * n + (j + 1) % n, (i + 1) * n + (j + 1) % n, (i + 1) * n + j)
        for i in range(len(rows) - 1) for j in range(n)
    ]  # fmt: skip
    if caps:
        faces.append(tuple(range((len(rows) - 1) * n, len(rows) * n)))
    if caps == "both":
        faces.append(tuple(range(n)))
    return [p for row in rows for p in row], faces


def lathe(profile, origin, axis, n, material, caps=None, **round_edges):
    """Turn (radius, height) rows around an axis."""
    axis = Vector(axis).normalized()
    u = axis.orthogonal().normalized()
    v = axis.cross(u)
    rows = [[tuple(Vector(origin) + axis * h + (u * cos(t) + v * sin(t)) * r) for t in turns(n)] for r, h in profile]
    return part(*skin(rows, caps), material, **round_edges)


def rod(p0, p1, r0, material, r1=None, n=20, bevel=0.006, sunk=False):
    """A cylinder or slight cone with bevelled ends; `sunk` leaves out a p0 end that sits inside another part."""
    length = hypot(*add(p1, p0, -1))
    return lathe([(r0, 0), (r1 or r0, length)], p0, add(p1, p0, -1), n, material, caps="end" if sunk else "both", bevel=bevel)


def ball(centre, r, material, n=14, rows=7):
    angles = [pi * (i / (rows - 1) - 0.5) for i in range(rows)]
    return lathe([(r * cos(a), r * sin(a)) for a in angles], centre, (0, 1, 0), n, material)


def assemble(name, parts, armature, bone=None):
    """One smooth-shaded object from parts, hung from a bone."""
    bm = bmesh.new()
    used = list(dict.fromkeys(material for _, material in parts))
    for mesh, material in parts:
        start = len(bm.faces)
        bm.from_mesh(mesh)
        bm.faces.ensure_lookup_table()
        for face in bm.faces[start:]:
            face.material_index = used.index(material)
            face.smooth = True
        bpy.data.meshes.remove(mesh)
    whole = bpy.data.meshes.new(name)
    bm.to_mesh(whole)
    bm.free()
    for material in used:
        whole.materials.append(bpy.data.materials[material])
    thing = bpy.data.objects.new(name, whole)
    bpy.context.collection.objects.link(thing)
    thing.parent = armature
    if bone:
        thing.parent_type, thing.parent_bone = "BONE", bone
        bpy.context.view_layer.update()
        thing.matrix_world = Matrix()
    # Big faces win the shared normals: flats stay flat and only the bevels turn.
    thing.modifiers.new("normals", "WEIGHTED_NORMAL").weight = 80
    return thing


# --- foreman's parts -----------------------------------------------------------------------------


def arch(theta):
    """Lower edge of the body: raised at the front and back so the wheel shows."""
    from_axis = atan2(abs(sin(theta)), abs(cos(theta)))
    return 0.104 + 0.082 * smoothstep((radians(68) - from_axis) / radians(44))


def head_weight(y):
    """The shell bends between hips and face instead of splitting at a neck."""
    return smoothstep((y - 0.47) / 0.28)


def build_shell(armature):
    quarter = [0, 10, 20, 29, 36, 42, 48, 55, 64, 77]  # closest together where the wheel arch curves
    around = [radians(a) for a in [*quarter, *(180 - a for a in [90, *quarter[:0:-1]])]]
    around += [a + pi for a in around]
    tops = [0.30, 0.40, 0.48, 0.54, 0.60, 0.66, 0.72, 0.80, 0.92, 1.03, 1.10, 1.16, 1.205, 1.24, 1.262]
    rows = [[on_side(t, 0.36, -0.016) for t in around]]  # inside wall, then round the rim, then up the outside
    rows += [[on_side(t, arch(t) + up, out) for t in around] for up, out in ((0.0, -0.014), (0.0, -0.004), (0.005, 0.0))]
    rows += [[on_side(t, arch(t) + (tops[0] - arch(t)) * k, 0) for t in around] for k in (0.45,)]
    rows += [[on_side(t, y) for t in around] for y in tops] + [[(0.0, SIDE[-1][1], 0.0)] * len(around)]
    shell = assemble("shell", [part(*skin(rows), "shell")], armature)
    body, head = shell.vertex_groups.new(name="body"), shell.vertex_groups.new(name="head")
    for v in shell.data.vertices:
        w = head_weight(v.co.z)
        if w < 1:
            body.add([v.index], 1 - w, "REPLACE")
        if w > 0:
            head.add([v.index], w, "REPLACE")
    shell.modifiers.new("rig", "ARMATURE").object = armature


def patch(cx, cy, a, b, power, n, rings, out, dome):
    """A superellipse that follows the shell, raised by `out` and bulging by `dome` in the middle."""
    def edge(t, k):
        c, s = cos(t), sin(t)
        x = cx + k * a * abs(c) ** (2 / power) * (1 if c > 0 else -1)
        y = cy + k * b * abs(s) ** (2 / power) * (1 if s > 0 else -1)
        return on_front(x, y, out + dome * (1 - k * k) ** 0.5)
    return skin([[edge(t, 1 - i / rings) for t in turns(n)] for i in range(rings + 1)])


def tube(path, r, material, n=6):
    """A round bead along a closed path on the shell."""
    rows = []
    for i, p in enumerate(path):
        along = (Vector(path[(i + 1) % len(path)]) - Vector(path[i - 1])).normalized()
        up = Vector((p[0], 0, p[2])).normalized()
        side = along.cross(up).normalized()
        rows.append([tuple(Vector(p) + (up * sin(t) + side * cos(t)) * r) for t in turns(n)])
    return part(*skin([*rows, rows[0]]), material)


def body_parts():
    def seam_y(t):
        return 0.335 + 0.085 * smoothstep((abs(atan2(sin(t), cos(t))) - radians(55)) / radians(35))

    chest = on_front(0.0, CHEST_Y)
    out = unit(add(on_front(0.0, CHEST_Y, 0.01), chest, -1))
    y = SHOULDER[1] - 0.012
    return [
        lathe([(0.27, 0.36), (0.2, 0.37), (0, 0.375)], (0, 0, 0), (0, 1, 0), 20, "rubber"),  # roof of the wheel well
        tube([on_side(t, seam_y(t), -0.0005) for t in turns(44)], 0.0036, "graphite", 3),
        lathe([(0.0365, -0.012), (0.0365, 0.002), (0.034, 0.006), (0.0285, 0.006), (0.027, 0.002)], chest, out, 24, "terracotta"),
        rod((0.30, y, 0), (0.376, y, 0), 0.09, "terracotta", n=28, bevel=0.013, sunk=True),
    ]


def head_parts():
    lip = [on_front(*p, 0.002) for p in outline(0.0, 0.954, 0.262, 0.202, 4.2, 48)]
    return [
        part(*patch(0, 0.954, 0.258, 0.198, 4.2, 48, 3, 0.004, 0.006), "screen"),
        tube(lip, 0.0095, "shell", 5),
    ]


def outline(cx, cy, a, b, power, n):
    """A superellipse walked at even steps, so the bead on it has no bunched-up rings."""
    fine = turns(720)
    dense = np.array([(a * abs(cos(t)) ** (2 / power) * np.sign(cos(t)), b * abs(sin(t)) ** (2 / power) * np.sign(sin(t))) for t in [*fine, 0.0]])
    walked = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(dense, axis=0).T))])
    at = np.linspace(0, walked[-1], n, endpoint=False)
    return list(zip(cx + np.interp(at, walked, dense[:, 0]), cy + np.interp(at, walked, dense[:, 1])))


def hat_parts():
    # Outer dome, a shallow step, the rolled brim, then the inside: one closed skin, so a flying hat shows no hole.
    dome = [(0.359 * cos(a), 0.352 * sin(a)) for a in np.linspace(pi / 2, 0.17, 9)]
    brim = [(0.3595, 0.052), (0.372, 0.044), (0.385, 0.024), (0.387, 0.002), (0.376, -0.013), (0.358, -0.008)]
    inside = [(0.350 * cos(a), 0.343 * sin(a)) for a in np.linspace(0.05, pi / 2, 4)]
    back = radians(-22)  # worn tipped back, so the front brim clears the face
    axis = (0.0, cos(back), sin(back))
    return [lathe(dome + brim + inside, HAT, axis, 40, "terracotta")]


def antenna_parts():
    return [
        rod((0, 1.355, 0), (0, 1.389, 0), 0.022, "graphite", n=14, sunk=True),
        rod((0, 1.38, 0), (0.012, 1.445, 0), 0.011, "graphite", n=8, bevel=0.002, sunk=True),
        rod((-0.018, 1.446, 0), (0.09, 1.446, 0), 0.032, "antenna_tip", n=18, bevel=0.013),
    ]


def wheel_parts():
    side = [(0.115, -0.072), (0.156, -0.068), (0.170, -0.028)]
    side += [(r, -x) for r, x in side[::-1]]
    rows = []
    for k in range(12):  # tread blocks with a shallow groove between them
        for f, cut in ((0.0, 0.005), (0.08, 0.0), (0.5, 0.0), (0.92, 0.0)):
            t = 2 * pi * (k + f) / 12
            rows.append([(x, AXLE[1] + (r - cut * (r > 0.15)) * cos(t), (r - cut * (r > 0.15)) * sin(t)) for r, x in side])
    points, faces = [p for row in rows for p in row], []
    n, m = len(side), len(rows)
    for i in range(m):
        faces += [(i * n + j, i * n + j + 1, (i + 1) % m * n + j + 1, (i + 1) % m * n + j) for j in range(n - 1)]
    parts = [part(points, faces, "rubber")]
    for s in (1, -1):
        parts.append(rod((s * 0.04, AXLE[1], 0), (s * 0.08, AXLE[1], 0), 0.122, "shell", n=24, bevel=0.012, sunk=True))
        parts.append(rod((s * 0.07, AXLE[1], 0), (s * 0.088, AXLE[1], 0), 0.034, "graphite", n=12, bevel=0.005, sunk=True))
        for t in turns(3):  # off-centre bolts, so a turning wheel reads as turning
            y, z = AXLE[1] + 0.078 * cos(t), 0.078 * sin(t)
            parts.append(rod((s * 0.07, y, z), (s * 0.085, y, z), 0.013, "terracotta", n=6, bevel=0.003, sunk=True))
    return parts


def shoulder_parts():
    d = unit(add(ELBOW, SHOULDER, -1))
    return [
        ball(SHOULDER, 0.048, "graphite", 18, 8),
        rod(add(SHOULDER, d, 0.03), add(SHOULDER, d, 0.155), 0.038, "graphite", n=18, bevel=0.007, sunk=True),
        rod(add(SHOULDER, d, 0.032), add(SHOULDER, d, 0.052), 0.043, "terracotta", n=18, bevel=0.006),
    ]


def elbow_parts():
    def across(x0, x1, r, material):
        return rod(add(ELBOW, (x0, 0, 0)), add(ELBOW, (x1, 0, 0)), r, material, n=16, bevel=0.005)

    x, z = ELBOW[0], 0.0
    return [
        across(-0.052, 0.052, 0.035, "graphite"),
        across(-0.044, -0.028, 0.041, "terracotta"),
        across(0.028, 0.044, 0.041, "terracotta"),
        rod((x, 0.61, z), (x, 0.56, z), 0.032, "graphite", sunk=True),
        rod((x, 0.582, z), (WRIST[0], 0.405, z), 0.055, "graphite", r1=0.062, n=20, bevel=0.013, sunk=True),
        rod((WRIST[0], 0.412, z), (WRIST[0], 0.384, z), 0.053, "terracotta", n=20, bevel=0.008, sunk=True),
    ]


def claw_parts(side):
    """Two chamfered finger segments and the knuckle pin between them."""
    line = spline(np.array([(0.004, 0.004), (0.034, -0.010), (0.060, -0.042), (0.069, -0.085), (0.060, -0.135), (0.040, -0.185)]), 3)
    wide = np.interp(np.linspace(0, 1, len(line)), [0, 0.3, 0.6, 1], [0.017, 0.021, 0.021, 0.010])
    parts = []
    for a, b in ((0, 9), (8, len(line))):
        rows = []
        for i in range(a, b):
            d = Vector(line[min(i + 1, len(line) - 1)] - line[max(i - 1, 0)]).normalized()
            across = Vector((-d.y, d.x))
            w, h = wide[i], 0.024 + 0.4 * (wide[i] - 0.017)
            corners = [(w, h), (-w, h), (-w, -h), (w, -h)]
            rows.append([(WRIST[0] + side * (line[i][0] + across.x * u), WRIST[1] + line[i][1] + across.y * u, v) for u, v in corners])
        parts.append(part(*skin(rows, caps="both"), "graphite", bevel=0.007))
    x, y = line[8]
    x, y = WRIST[0] + side * x, WRIST[1] + y
    return [*parts, rod((x, y, -0.029), (x, y, 0.029), 0.019, "graphite", n=10, bevel=0.003)]


def eye(centre_x):
    """The pill and its expression shapes, as rows of front-view points: {shape: points}."""
    side = 1 if centre_x > 0 else -1

    def bar(a, b, power, turn=0.0):
        def at(u, v):
            x, y = a * u, b * v * (1 - abs(u) ** power) ** (1 / power)
            return x * cos(turn) - y * sin(turn), x * sin(turn) + y * cos(turn)
        return at

    def smile(u, v):
        end = 0.0125 * (1 - abs(u) ** 6) ** (1 / 6)
        t = u * radians(78)
        return (0.046 + v * end) * sin(t), (0.046 + v * end) * cos(t) - 0.03

    shapes = {
        "pill": bar(0.051, 0.026, 5),
        "happy": smile,
        "dot": bar(0.029, 0.029, 2),
        "narrow": bar(0.054, 0.013, 5),
        "tilt": bar(0.050, 0.018, 5, side * radians(-20)),
    }
    us = [0.985 * sin(a) for a in np.linspace(-pi / 2, pi / 2, 13)]
    grid = [(u, v) for v in (-1, 0, 1) for u in us]
    faces = [(r * 13 + i, r * 13 + i + 1, (r + 1) * 13 + i + 1, (r + 1) * 13 + i) for r in range(2) for i in range(12)]
    return {k: [on_front(centre_x + x, EYE_Y + y, 0.0125) for x, y in (f(*uv) for uv in grid)] for k, f in shapes.items()}, faces


def build_eye(name, centre_x, armature):
    shapes, faces = eye(centre_x)
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([blender(p) for p in shapes["pill"]], [], faces)
    mesh.materials.append(bpy.data.materials["eyes"])
    mesh.shade_smooth()
    thing = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(thing)
    thing.parent, thing.parent_type, thing.parent_bone = armature, "BONE", "eyes"
    bpy.context.view_layer.update()
    thing.matrix_world = Matrix()
    for shape, points in shapes.items():
        block = thing.shape_key_add(name=shape, from_mix=False)
        for point, p in zip(block.data, points):
            point.co = blender(p)


def linear(colour):
    channels = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    return [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels] + [1.0]


def build_materials():
    for name, (colour, roughness) in MATERIALS.items():
        material = bpy.data.materials.new(name)
        material.use_nodes = True
        material.use_backface_culling = True
        shader = material.node_tree.nodes["Principled BSDF"].inputs
        shader["Roughness"].default_value = roughness
        shader["Base Color"].default_value = (0, 0, 0, 1) if name in GLOWS else linear(colour)
        if name in GLOWS:
            shader["Emission Color"].default_value = linear(colour)
            shader["Emission Strength"].default_value = 1


def build_rig(rig="foreman", bones=BONES):
    armature = bpy.data.objects.new(rig, bpy.data.armatures.new(rig))
    bpy.context.collection.objects.link(armature)
    bpy.context.view_layer.objects.active = armature
    bpy.ops.object.mode_set(mode="EDIT")
    for name, (parent, pivot) in bones.items():
        bone = armature.data.edit_bones.new(name)
        bone.head = blender(pivot)
        bone.tail = bone.head + Vector((0, 0, 0.1))  # straight up: glTF rest rotation is identity
        bone.roll = 0
        bone.parent = armature.data.edit_bones[parent] if parent else None
    bpy.ops.object.mode_set(mode="OBJECT")
    return armature


def build_model():
    build_materials()
    armature = build_rig()
    build_shell(armature)
    chest = on_front(0.0, CHEST_Y)
    out = unit(add(on_front(0.0, CHEST_Y, 0.01), chest, -1))
    bulb = [(0.029 * cos(a), 0.001 + 0.009 * sin(a)) for a in np.linspace(0, pi / 2, 4)]
    for name, bone, parts in (
        ("body_mesh", "body", body_parts()),
        ("chest_light", "body", [lathe(bulb, chest, out, 20, "chest_light")]),
        ("head_mesh", "head", head_parts()),
        ("hat_mesh", "hat", hat_parts()),
        ("antenna_mesh", "antenna", antenna_parts()),
        ("wheel_mesh", "wheel", wheel_parts()),
        ("arm_shoulder_mesh", "arm_shoulder", shoulder_parts()),
        ("arm_elbow_mesh", "arm_elbow", elbow_parts()),
        ("arm_hand_mesh", "arm_hand", [ball(WRIST, 0.036, "graphite")]),
        ("claw_inner_mesh", "claw_inner", claw_parts(-1)),
        ("claw_outer_mesh", "claw_outer", claw_parts(1)),
    ):
        assemble(name, parts, armature, bone)
    build_eye("eye_left", EYE_X, armature)
    build_eye("eye_right", -EYE_X, armature)
    return armature


# --- motion: a clip is a set of tracks, one value per frame ----------------------------------------


class Clip:
    """Tracks for one clip. Angles in degrees; the follow-through is simulated, not keyed."""

    def __init__(self, seconds, loop):
        self.seconds, self.loop = seconds, loop
        self.t = np.arange(round(seconds * FPS) + 1) / FPS
        self.tracks = {}

    def __getitem__(self, name):
        return self.tracks.get(name, np.zeros_like(self.t))

    def __setitem__(self, name, values):
        self.tracks[name] = np.broadcast_to(np.asarray(values, float), self.t.shape).copy()

    def keys(self, *stops, soft=0.035):
        """Ease through (seconds, value) stops: flat at every peak and hold, no overshoot, then rounded off."""
        x, y = np.array(stops, float).T
        if self.loop:  # the last stop is the first one, a period later
            assert x[0] == 0 and x[-1] == self.seconds and y[0] == y[-1]
        h, slope = np.diff(x), np.diff(y) / np.diff(x)
        m = np.zeros_like(y)
        for i in range(1, len(y) - 1):
            if slope[i - 1] * slope[i] > 0:
                a, b = 2 * h[i] + h[i - 1], h[i] + 2 * h[i - 1]
                m[i] = (a + b) / (a / slope[i - 1] + b / slope[i])
        i = np.clip(np.searchsorted(x, self.t, side="right") - 1, 0, len(h) - 1)
        s = np.clip((self.t - x[i]) / h[i], 0, 1)
        dense = (
            (2 * s**3 - 3 * s**2 + 1) * y[i] + h[i] * (s**3 - 2 * s**2 + s) * m[i]
            + (3 * s**2 - 2 * s**3) * y[i + 1] + h[i] * (s**3 - s**2) * m[i + 1]
        )  # fmt: skip
        return self.soften(dense, soft)

    def soften(self, x, seconds):
        reach = max(1, round(3 * seconds * FPS))
        kernel = np.exp(-0.5 * (np.arange(-reach, reach + 1) / (seconds * FPS)) ** 2)
        return np.convolve(self.pad(x, reach), kernel / kernel.sum(), "valid")

    def pad(self, x, n):
        if self.loop:
            return np.concatenate([x[-n - 1 : -1], x, x[1 : n + 1]])
        return np.pad(x, n, "edge")

    def wave(self, cycles, phase=0.0):
        """A sine that fits the loop."""
        return np.sin(2 * pi * (cycles * self.t / self.seconds + phase))

    def lag(self, x, hertz, damping):
        """How far a sprung part trails its support: negative right after the support moves up."""
        x = np.asarray(x, float)
        drive = np.concatenate([np.tile(x[:-1], 5), x]) if self.loop else x
        w, steps = 2 * pi * hertz, 8
        dt = 1 / FPS / steps
        position, speed, out = drive[0], 0.0, []
        for before, now in zip(np.concatenate([drive[:1], drive]), drive):
            for k in range(steps):
                target = before + (now - before) * (k + 1) / steps
                speed += dt * (w * w * (target - position) - 2 * damping * w * speed)
                position += dt * speed
            out.append(position)
        trail = np.array(out[-len(x) :]) - x
        # A one-shot comes to a full stop: whatever still swings fades over the last half second.
        return trail if self.loop else trail * np.array([smoothstep(2 * (self.seconds - t)) for t in self.t])

    def blink(self, *times):
        """Eye height factor: down in 80 ms, open again in 160 ms."""
        out = np.ones_like(self.t)
        for start in times:
            down = np.array([smoothstep((t - start) / 0.08) - smoothstep((t - start - 0.1) / 0.16) for t in self.t])
            out -= 0.94 * down
        return out

    def follow_through(self):
        """Overlap: the hat trails the head, the antenna the hat, the forearm and claws the shoulder."""
        c = self
        if not c.loop:  # leave the rest pose from a standstill
            start = np.array([smoothstep(t / 0.12) for t in c.t])
            for name, x in c.tracks.items():
                rest = 1 if name == "lids" else 0
                c[name] = rest + (x - rest) * start
        c["wheel.pitch"] = c["wheel.pitch"] + np.degrees(c["root.z"] / AXLE[1])  # rolls without slipping
        nod, tilt = c["body.pitch"] + c["head.pitch"], c["body.roll"] + c["head.roll"]
        height = c["root.y"] + 0.9 * c["body.stretch"]
        c["hat.pitch"] = c["hat.pitch"] + 0.55 * c.lag(nod, 2.2, 0.35)
        c["hat.roll"] = c["hat.roll"] + 0.55 * c.lag(tilt, 2.2, 0.35)
        lift = 1.4 * c.lag(height, 3.0, 0.4)
        c["hat.y"] = c["hat.y"] + 0.01 * (np.logaddexp(0, lift / 0.01 - 2) - np.logaddexp(0, -2))  # it floats up but never sinks into the head
        swing = nod + c["hat.pitch"]
        c["antenna.pitch"] = c["antenna.pitch"] + 1.1 * c.lag(swing, 3.2, 0.16) + 60 * c.lag(height + c["hat.y"], 3.2, 0.16)
        c["antenna.roll"] = c["antenna.roll"] + 1.1 * c.lag(tilt + c["hat.roll"], 3.2, 0.16) - 1.0 * c.lag(c["head.yaw"] + c["root.yaw"], 3.2, 0.16)
        c["arm_shoulder.pitch"] = c["arm_shoulder.pitch"] + 0.7 * c.lag(c["body.pitch"], 1.6, 0.4) + 40 * c.lag(height, 2.0, 0.4)
        c["arm_elbow.pitch"] = c["arm_elbow.pitch"] + 0.16 * c.lag(c["arm_shoulder.pitch"], 2.6, 0.4)
        c["arm_hand.pitch"] = c["arm_hand.pitch"] + 0.12 * c.lag(c["arm_shoulder.pitch"] + c["arm_elbow.pitch"], 3.0, 0.35)
        return c


def idle():
    c = Clip(12.8, True)
    breath = c.wave(3)
    c["body.stretch"] = 0.007 * breath
    c["body.pitch"] = 0.9 * c.wave(3, -0.16)
    c["root.z"] = 0.012 * c.wave(3, 0.09)
    c["head.pitch"] = 0.8 * c.wave(3, -0.3)
    c["hat.roll"] = -3 * np.cos(2 * pi * c.t / 6.4)
    # He looks round the workshop: eyes lead, head follows, body last.
    look = [(0, 0), (2.6, 0), (3.5, 1), (5.4, 1), (6.4, 0), (8.2, 0), (9.1, -1), (10.9, -1), (11.9, 0), (12.8, 0)]
    c["head.yaw"] = 9 * c.keys(*look, soft=0.1)
    c["eyes.yaw"] = 2.5 * np.roll(c.keys(*look)[:-1], -9)[np.arange(len(c.t)) % (len(c.t) - 1)]
    c["root.yaw"] = 5 * np.roll(c.keys(*look, soft=0.25)[:-1], 14)[np.arange(len(c.t)) % (len(c.t) - 1)]
    c["body.roll"] = -0.8 * c.keys(*look, soft=0.2)
    c["head.roll"] = -1.5 * c.keys(*look, soft=0.15)
    c["arm_shoulder.pitch"] = -3 + 2.5 * c.wave(3, -0.22)
    c["arm_elbow.pitch"] = -8 + 3 * c.wave(3, -0.3)
    c["antenna.roll"] = 1.6 * c.wave(4)
    c["claw"] = 2 + 3 * c.wave(3, -0.38) + 9 * c.keys((0, 0), (6.6, 0), (6.8, -1), (7.0, 0.6), (7.2, -1), (7.5, 0), (12.8, 0))
    c["lids"] = c.blink(1.5, 2.75, 5.9, 8.35, 8.65, 11.4)
    return c


def thinking():
    c = Clip(4.8, True)
    scan = [(0, 1), (0.43, 1), (1.08, -1), (1.49, -1), (2.11, 1), (2.4, 1)]  # the 2.4 s scan of the 2D face, twice
    scan += [(t + 2.4, v) for t, v in scan[1:]]
    side = c.keys(*scan)
    c["eyes.yaw"] = 4 * side
    c["head.yaw"] = 9 * c.keys(*scan, soft=0.09)
    c["head.roll"] = -3 * c.keys(*scan, soft=0.12)
    c["body.roll"] = -1.2 * c.keys(*scan, soft=0.2)
    c["hat.roll"] = -7.5 * c.keys(*scan, soft=0.08)
    c["head.pitch"] = 3 + 1.2 * c.wave(2, 0.1)
    c["body.pitch"] = 2 + 0.8 * c.wave(1)
    c["body.stretch"] = 0.006 * c.wave(2)
    c["root.z"] = 0.009 * c.wave(1, 0.1)
    # Claw up under the chin, tapping while he thinks.
    c["arm_shoulder.twist"] = -42
    c["arm_shoulder.pitch"] = -10 + 2 * c.wave(2, 0.1)
    c["arm_shoulder.roll"] = 4
    c["arm_elbow.pitch"] = -98 + 3 * c.wave(2)
    taps = [(0, 0), (0.5, 0), (0.64, 1), (0.8, 0), (0.94, 1), (1.12, 0), (2.9, 0), (3.04, 1), (3.2, 0), (3.34, 1), (3.52, 0), (4.8, 0)]
    c["arm_hand.pitch"] = -8 + 9 * c.keys(*taps, soft=0.03)
    c["arm_hand.twist"] = 80
    c["claw"] = 8 - 14 * c.keys(*taps, soft=0.03)
    c["lids"] = c.blink(1.7, 4.3)
    return c


def sleepy():
    c = Clip(8.0, True)
    # The hat slides over his eyes as he nods off, holds, and is shaken back.
    doze = c.keys((0, 0), (0.8, 0), (4.8, 1), (6.8, 1), (7.35, -0.12), (7.7, 0), (8, 0), soft=0.07)
    c["hat.y"] = -0.02 * np.maximum(doze, 0)
    c["hat.pitch"] = 36 * doze  # about the middle of the dome, so the head stays inside it
    c["hat.roll"] = 4 * doze
    c["head.pitch"] = 11 * doze + 2 * c.wave(2, -0.1)
    c["head.roll"] = 4 * doze
    c["body.pitch"] = 4 * doze + 0.9 * c.wave(2)
    c["body.stretch"] = 0.011 * c.wave(2, 0.1) - 0.03 * doze
    c["root.z"] = 0.010 * c.wave(1)
    c["head.yaw"] = 5 * c.keys((0, 0), (6.8, 0), (6.98, 1), (7.16, -1), (7.34, 0.5), (7.6, 0), (8, 0))
    c["arm_shoulder.pitch"] = -5 * doze + 2 * c.wave(2, -0.2)
    c["arm_elbow.pitch"] = -5 - 6 * doze
    c["claw"] = 5 + 3 * c.wave(2, -0.2)
    lids = c.keys((0, 1), (0.6, 0.9), (2.6, 0.45), (3.0, 0.7), (4.6, 0.12), (6.8, 0.12), (7.0, 1), (8, 1))
    c["lids"] = lids * c.blink(1.3, 7.5)
    return c


def passed():
    c = Clip(3.6, False)
    # A happy hop with the arm thrown up, then he winds up again and the hat pops with a quarter spin and lands.
    c["root.y"] = c.keys((0, 0), (0.16, 0), (0.38, 0.105), (0.60, 0), (3.6, 0), soft=0.022)
    crouch = [(0, 0), (0.14, -1), (0.30, 0.75), (0.42, 0.2), (0.64, -1.05), (0.84, 0.3), (1.05, 0), (1.72, 0), (2.06, -0.95)]
    c["body.stretch"] = 0.062 * c.keys(*crouch, (2.26, 0.75), (2.55, 0.1), (3.12, 0), (3.22, -0.75), (3.40, 0.2), (3.6, 0), soft=0.03)
    c["root.z"] = c.keys((0, 0), (0.5, 0), (0.9, 0.02), (1.4, -0.012), (2.0, 0.006), (3.3, 0), (3.6, 0), soft=0.08)
    c["body.pitch"] = c.keys((0, 0), (0.14, 4), (0.38, -6), (0.66, 3), (1.0, -2), (1.7, -1.5), (2.06, 4), (2.32, -5), (3.0, -3.5), (3.22, 1.5), (3.5, 0), (3.6, 0))
    c["head.pitch"] = c.keys((0, 0), (0.14, 3), (0.4, -6), (0.7, 1), (1.7, -1), (2.06, 5), (2.4, -9), (2.9, -9), (3.2, 3), (3.5, 0), (3.6, 0))
    c["body.roll"] = c.keys((0, 0), (0.4, 3), (0.9, 4), (1.25, 1), (1.6, 4), (2.6, 2), (3.4, 0), (3.6, 0), soft=0.07)
    c["head.roll"] = c.keys((0, 0), (0.5, -2), (1.0, -4), (1.35, 3), (1.75, -3), (2.2, 0), (3.6, 0), soft=0.07)
    c["root.yaw"] = c.keys((0, 0), (0.7, -8), (1.8, -8), (2.6, -4), (3.4, 0), (3.6, 0), soft=0.1)
    c["hat.y"] = c.keys((0, 0), (1.8, 0), (2.09, -0.012), (2.42, 0.235), (2.62, 0.25), (2.82, 0.225), (3.17, 0), (3.34, 0.03), (3.5, 0), (3.6, 0), soft=0.02)
    c["hat.yaw"] = c.keys((0, 0), (1.8, 0), (2.09, -8), (2.74, 90), (3.14, 0), (3.6, 0), soft=0.03)
    c["hat.stretch"] = c.keys((0, 0), (1.8, 0), (2.09, -0.09), (2.3, 0.06), (2.62, 0), (3.08, 0.04), (3.19, -0.16), (3.34, 0.05), (3.5, 0), (3.6, 0), soft=0.02)
    # Arm: anticipation down, thrown up, two pumps, held while the hat flies, back down.
    c["arm_shoulder.pitch"] = c.keys((0, 0), (0.18, 16), (0.78, -138), (1.08, -118), (1.34, -136), (1.60, -118), (1.86, -134), (2.5, -130), (3.35, 4), (3.6, 0), soft=0.05)
    c["arm_shoulder.roll"] = c.keys((0, 0), (0.2, 3), (0.75, 22), (2.5, 20), (3.2, 5), (3.6, 0), soft=0.06)
    c["arm_elbow.pitch"] = c.keys((0, 0), (0.45, -58), (0.82, -16), (1.08, -56), (1.34, -18), (1.60, -54), (1.86, -20), (2.5, -24), (3.0, -42), (3.5, 0), (3.6, 0), soft=0.05)
    c["claw"] = c.keys((0, 0), (0.3, 4), (0.5, -13), (2.0, -13), (2.4, 20), (3.0, 12), (3.6, 0))
    c["lids"] = c.blink(3.12) * c.keys((0, 1), (0.14, 0.7), (0.4, 1.12), (0.7, 1), (2.06, 0.75), (2.4, 1.12), (3.1, 1), (3.6, 1))
    return c


def failed():
    c = Clip(4.8, False)
    # He sags in 0.45 s, the hat drops over his eyes, he holds, shoves it back up and straightens.
    sag = c.keys((0, 0), (0.12, -0.18), (0.5, 1.08), (0.8, 1), (2.5, 1), (3.25, -0.12), (3.8, 0), (4.8, 0), soft=0.05)
    c["body.pitch"] = 6.5 * sag
    c["body.roll"] = -2 * sag
    c["body.stretch"] = -0.045 * sag
    c["head.pitch"] = 10 * c.keys((0, 0), (0.2, -0.2), (0.7, 1.08), (1.0, 1), (2.5, 1), (2.9, 0.5), (3.3, -0.35), (3.8, 0), (4.8, 0), soft=0.06)
    c["head.yaw"] = c.keys((0, 0), (0.9, 0), (1.25, 6), (1.7, -6), (2.1, 3), (2.5, 0), (4.8, 0), soft=0.08)
    c["root.z"] = c.keys((0, 0), (0.5, 0.02), (1.1, 0.014), (2.6, 0.014), (3.2, -0.012), (3.8, 0), (4.8, 0), soft=0.08)
    slump = c.keys((0, 0), (0.38, 0), (1.05, 1.05), (1.35, 1), (2.5, 1), (2.88, 0.7), (3.26, -0.1), (3.5, 0), (4.8, 0), soft=0.03)
    c["hat.y"] = -0.02 * np.maximum(slump, 0)
    c["hat.pitch"] = 36 * slump
    c["hat.roll"] = 5 * slump
    c["arm_shoulder.pitch"] = c.keys((0, 0), (0.6, -10), (2.05, -9), (2.62, -118), (2.88, -124), (3.24, -142), (3.5, -128), (4.1, 5), (4.45, 0), (4.8, 0), soft=0.04)
    c["arm_shoulder.twist"] = c.keys((0, 0), (2.05, 0), (2.62, -40), (3.4, -40), (4.0, 0), (4.8, 0), soft=0.05)
    c["arm_shoulder.roll"] = c.keys((0, 0), (2.05, 0), (2.62, 12), (3.4, 12), (4.0, 0), (4.8, 0), soft=0.05)
    c["arm_elbow.pitch"] = c.keys((0, 0), (0.7, -8), (2.05, -10), (2.5, -92), (2.88, -72), (3.24, -56), (3.5, -62), (4.1, -4), (4.8, 0), soft=0.04)
    c["claw"] = c.keys((0, 0), (0.6, 9), (2.3, 9), (2.6, 18), (2.88, -4), (3.3, -4), (3.55, 14), (4.2, 0), (4.8, 0))
    c["lids"] = c.keys((0, 1), (0.5, 0.75), (2.5, 0.7), (3.3, 1.1), (3.7, 1), (4.8, 1)) * c.blink(3.55, 3.85)
    return c


def retry():
    c = Clip(3.0, False)
    # A short determined nod up out of the droop, then a firm tug on the brim.
    c["body.pitch"] = c.keys((0, 0), (0.18, 5), (0.5, -2.5), (0.85, 0.5), (1.7, 0), (2.1, 5), (2.32, -1.5), (2.7, 0), (3.0, 0))
    c["head.pitch"] = c.keys((0, 0), (0.2, 6), (0.48, -3), (0.74, 5), (1.0, 0), (1.8, -1), (2.1, 8), (2.32, -2), (2.7, 0), (3.0, 0))
    c["body.stretch"] = 0.04 * c.keys((0, 0), (0.18, -1), (0.45, 0.7), (0.8, 0), (1.85, 0.2), (2.1, -0.8), (2.32, 0.5), (2.7, 0), (3.0, 0))
    c["root.z"] = c.keys((0, 0), (0.3, -0.016), (0.8, 0.01), (1.5, 0), (2.1, 0.016), (2.7, 0), (3.0, 0), soft=0.07)
    c["hat.y"] = c.keys((0, 0), (1.86, 0), (2.1, -0.058), (2.28, 0.012), (2.46, 0), (3.0, 0), soft=0.02)
    c["hat.pitch"] = c.keys((0, 0), (1.86, -2), (2.1, 9), (2.28, -2), (2.5, 0), (3.0, 0), soft=0.025)
    c["hat.roll"] = c.keys((0, 0), (1.5, 0), (2.1, -3), (2.5, 0), (3.0, 0))
    c["arm_shoulder.pitch"] = c.keys((0, 0), (0.75, 8), (1.45, -128), (1.86, -132), (2.1, -116), (2.22, -120), (2.86, 2), (3.0, 0), soft=0.05)
    c["arm_shoulder.twist"] = c.keys((0, 0), (0.75, 0), (1.45, -40), (2.22, -40), (2.8, 0), (3.0, 0), soft=0.04)
    c["arm_shoulder.roll"] = c.keys((0, 0), (0.75, 0), (1.45, 12), (2.22, 12), (2.8, 0), (3.0, 0), soft=0.04)
    c["arm_elbow.pitch"] = c.keys((0, 0), (0.8, -14), (1.4, -86), (1.86, -66), (2.1, -76), (2.35, -72), (2.88, -2), (3.0, 0), soft=0.035)
    c["claw"] = c.keys((0, 0), (1.2, 16), (1.6, 14), (1.8, -10), (2.2, -10), (2.4, 12), (2.8, 0), (3.0, 0))
    c["lids"] = c.blink(0.35, 2.5)
    return c


def wave():
    c = Clip(3.0, False)
    beats = [(0, 0), (0.66, 0), (0.90, 1), (1.12, -1), (1.38, 1), (1.64, -1), (1.90, 0.7), (2.15, 0), (3.0, 0)]
    c["arm_shoulder.twist"] = c.keys((0, 0), (0.1, 0), (0.7, 88), (2.2, 88), (2.8, 0), (3.0, 0), soft=0.05)
    c["arm_shoulder.roll"] = c.keys((0, 0), (0.14, -4), (0.72, 44), (2.15, 42), (2.75, -1), (3.0, 0), soft=0.05) + 4 * c.keys(*beats)
    c["arm_elbow.pitch"] = c.keys((0, 0), (0.14, -10), (0.76, -128), (2.1, -126), (2.75, -2), (3.0, 0), soft=0.05) + 19 * c.keys(*beats, soft=0.04)
    c["arm_hand.twist"] = c.keys((0, 0), (0.2, 0), (0.75, 90), (2.1, 90), (2.75, 0), (3.0, 0), soft=0.05)  # palm to the viewer
    c["arm_hand.pitch"] = 13 * c.lag(c.keys(*beats, soft=0.04), 2.4, 0.5)
    c["claw"] = c.keys((0, 0), (0.6, 17), (2.2, 17), (2.8, 0), (3.0, 0))
    c["body.roll"] = c.keys((0, 0), (0.16, -2), (0.66, 4.5), (2.1, 4), (2.6, -0.8), (3.0, 0), soft=0.06)
    c["head.roll"] = c.keys((0, 0), (0.7, -5), (2.1, -5), (2.7, 0), (3.0, 0), soft=0.08) + 0.8 * c.keys(*beats, soft=0.08)
    c["head.yaw"] = c.keys((0, 0), (0.6, 5), (2.1, 5), (2.7, 0), (3.0, 0), soft=0.08)
    c["body.stretch"] = 0.03 * c.keys((0, 0), (0.16, -1), (0.5, 0.8), (0.8, 0.2), (2.1, 0.2), (2.4, -0.4), (2.8, 0), (3.0, 0))
    c["root.z"] = c.keys((0, 0), (0.6, 0.014), (2.1, 0.01), (2.7, 0), (3.0, 0), soft=0.08)
    c["lids"] = c.blink(0.3, 2.3)
    return c


CLIPS = {"idle": idle, "thinking": thinking, "sleepy": sleepy, "pass": passed, "fail": failed, "retry": retry, "wave": wave}


def turn(x, y, z):
    """Quaternions (w, x, y, z) for twist about y first, then roll about z, then pitch about x; degrees in."""
    def times(a, b):
        w, i, j, k = a.T
        p, q, r, s = b.T
        return np.stack([w * p - i * q - j * r - k * s, w * q + i * p + j * s - k * r, w * r - i * s + j * p + k * q, w * s + i * r - j * q + k * p], 1)

    def about(axis, degrees):
        half = np.radians(degrees) / 2
        out = np.zeros((len(half), 4))
        out[:, 0], out[:, axis] = np.cos(half), np.sin(half)
        return out

    return times(about(1, x), times(about(3, z), about(2, y)))


def bone_curves(c):
    """{(bone, property): one row per frame}"""
    out = {}
    for bone in BONES:
        if not bone.startswith("claw"):
            out[bone, "rotation_quaternion"] = turn(c[f"{bone}.pitch"], c[f"{bone}.yaw"] + c[f"{bone}.twist"], c[f"{bone}.roll"])
    for bone in ("root", "hat"):
        out[bone, "location"] = np.stack([c[f"{bone}.x"], c[f"{bone}.y"], c[f"{bone}.z"]], 1)
    for bone in ("body", "hat"):  # keeps its volume: taller is thinner
        tall = 1 + c[f"{bone}.stretch"]
        out[bone, "scale"] = np.stack([tall**-0.5, tall, tall**-0.5], 1)
    for bone, side in (("claw_inner", -1), ("claw_outer", 1)):
        out[bone, "rotation_quaternion"] = turn(0 * c.t, 0 * c.t, side * c["claw"])
    out["eyes", "scale"] = np.stack([1 + 0 * c.t, c["lids"], 1 + 0 * c.t], 1)
    return out


REST = {"rotation_quaternion": (1, 0, 0, 0), "location": (0, 0, 0), "scale": (1, 1, 1)}
SMALL = {"antenna", "arm_hand", "claw_inner", "claw_outer"}  # too short for a small error in angle to show
TOLERANCE = {"rotation_quaternion": 0.0018, "location": 0.001, "scale": 0.01}


def fit(values, loop, tolerance):
    """Fewest keys whose cubic stays within tolerance of every frame: (frames, slopes per frame)."""
    if loop:
        ring = np.concatenate([values[-2:-1], values, values[1:2]])
        slopes = (ring[2:] - ring[:-2]) / 2
    else:
        slopes = np.gradient(values, axis=0)
        slopes[[0, -1]] = 0
    keys, todo = {0, len(values) - 1}, [(0, len(values) - 1)]
    while todo:
        a, b = todo.pop()
        if b - a < 2:
            continue
        s, d = (np.arange(a, b + 1)[:, None] - a) / (b - a), b - a
        curve = (2 * s**3 - 3 * s**2 + 1) * values[a] + d * (s**3 - 2 * s**2 + s) * slopes[a]
        curve += (3 * s**2 - 2 * s**3) * values[b] + d * (s**3 - s**2) * slopes[b]
        if np.abs(curve - values[a : b + 1]).max() > tolerance:
            off = np.abs(curve - values[a : b + 1]).max(axis=1)
            quarter = (b - a) // 4  # split at the worst frame, but never into slivers
            middle = min(max(a + int(off.argmax()), a + quarter, a + 1), b - quarter, b - 1)
            keys.add(middle)
            todo += [(a, middle), (middle, b)]
    return sorted(keys), slopes


def bake(armature, name, curves, loop):
    action = bpy.data.actions.new(name)
    action.use_fake_user = True
    armature.animation_data_create().action = action
    for (bone, prop), values in curves.items():
        if np.abs(values - REST[prop]).max() < 1.5e-3:  # too small to see
            continue
        frames, slopes = fit(values, loop, TOLERANCE[prop] * (3 if bone in SMALL else 1))
        for i in range(values.shape[1]):
            curve = action.fcurves.new(f'pose.bones["{bone}"].{prop}', index=i, action_group=bone)
            curve.keyframe_points.add(len(frames))
            for k, (point, frame) in enumerate(zip(curve.keyframe_points, frames)):
                before = (frame - frames[k - 1]) / 3 if k else 1
                after = (frames[k + 1] - frame) / 3 if k + 1 < len(frames) else 1
                value, slope = values[frame, i], slopes[frame, i]
                point.interpolation = "BEZIER"
                point.handle_left_type = point.handle_right_type = "FREE"
                point.co = frame, value
                point.handle_left = frame - before, value - slope * before
                point.handle_right = frame + after, value + slope * after
    if armature.animation_data.action_slot is None:
        armature.animation_data.action_slot = action.slots[0]


def export(armature, out):
    """Back to rest, then everything in the scene to one .glb."""
    armature.animation_data.action = None
    for bone in armature.pose.bones:
        bone.matrix_basis = Matrix()
    bpy.ops.export_scene.gltf(
        filepath=str(out),
        export_format="GLB",
        export_apply=True,
        export_texcoords=False,
        export_morph_normal=False,
        export_animation_mode="ACTIONS",
        export_force_sampling=False,
        export_draco_mesh_compression_enable=False,
    )
    print(f"wrote {out} ({out.stat().st_size} bytes)")


def main():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.scene.render.fps = FPS
    armature = build_model()
    for bone in armature.pose.bones:
        bone.rotation_mode = "QUATERNION"
    for name, make in CLIPS.items():
        clip = make()
        bake(armature, name, bone_curves(clip.follow_through()), clip.loop)
    export(armature, OUT)


if __name__ == "__main__":  # scripts/scenes_blender.py imports the tools above
    main()
