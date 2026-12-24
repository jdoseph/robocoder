"""Build web/mascot/foreman.glb, the 3D foreman mascot, from primitives.

    python scripts/make_foreman_glb.py

Standard library only and byte-for-byte reproducible (tests/test_foreman_glb.py compares).
glTF axes: +Y up, foreman faces +Z, so its left (the arm side) is +X. The ground is y = 0 and
foreman is about 1.5 units tall. Shapes are written in those world coordinates, measured from
web/mascot/pose-front.png at 500 px per unit; each node subtracts its pivot on export. The rest
pose is baked in, so every node starts with no rotation or scale.
"""

import json
import struct
from math import asin, atan2, cos, hypot, pi, radians, sin
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "web" / "mascot" / "foreman.glb"

# name: (sRGB colour, roughness, glows, double sided). Glowing materials are emissive on black, so
# their colour is the same under any lighting; recolour them through `emissive`.
MATERIALS = {
    "shell": ("#efedea", 0.55, False, False),
    "terracotta": ("#d9734a", 0.6, False, True),
    "graphite": ("#55575a", 0.5, False, False),
    "rubber": ("#38393b", 0.85, False, False),
    "screen": ("#0b0b0d", 0.18, False, False),
    "eyes": ("#ffc061", 0.5, True, False),
    "chest_light": ("#ffc061", 0.4, True, False),
}

SHOULDER = (0.41, 0.806, 0.0)
ELBOW = (0.464, 0.624, 0.0)
WRIST = (0.466, 0.368, 0.0)
HAT = (0.0, 1.02, 0.0)
AXLE = (0.0, 0.17, 0.0)
NECK_Y = 0.72

# name: (parent, pivot). Parents come before children.
NODES = {
    "foreman": (None, (0.0, 0.0, 0.0)),
    "wheel": ("foreman", AXLE),
    "body": ("foreman", AXLE),
    "chest_light": ("body", (0.0, 0.45, 0.32)),
    "head": ("body", (0.0, NECK_Y, 0.0)),
    "face": ("head", (0.0, 0.954, 0.0)),
    "eye_left": ("face", (0.11, 0.936, 0.32)),
    "eye_right": ("face", (-0.11, 0.936, 0.32)),
    "hat": ("head", HAT),
    "antenna": ("hat", (0.0, 1.37, 0.0)),
    "arm_shoulder": ("body", SHOULDER),
    "arm_elbow": ("arm_shoulder", ELBOW),
    "arm_hand": ("arm_elbow", WRIST),
    "claw_inner": ("arm_hand", (0.448, 0.363, 0.0)),
    "claw_outer": ("arm_hand", (0.484, 0.363, 0.0)),
}


# --- vectors ---------------------------------------------------------------------------------


def add(a, b, scale=1.0):
    return tuple(x + y * scale for x, y in zip(a, b))


def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def unit(a):
    length = hypot(*a)
    return tuple(x / length for x in a) if length > 1e-12 else (0.0, 0.0, 0.0)


def smoothstep(x):
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


# --- meshes: a patch is (points, normals, triangles) -------------------------------------------


def grid(rows, normals=None):
    """Skin rows of points that each go round a closed loop. Without normals, average the faces."""
    n = len(rows[0])
    points = [p for row in rows for p in row]
    triangles = []
    for i in range(len(rows) - 1):
        for j in range(n):
            a, b = i * n + j, i * n + (j + 1) % n
            for tri in ((a, b, b + n), (a, b + n, a + n)):
                p, q, r = (points[k] for k in tri)
                if hypot(*cross(add(q, p, -1), add(r, p, -1))) > 1e-9:
                    triangles.append(tri)
    if normals:
        return points, [m for row in normals for m in row], triangles
    # Weld by position, so poles share one normal.
    keys = [tuple(round(x, 6) for x in p) for p in points]
    total = {}
    for tri in triangles:
        p, q, r = (points[k] for k in tri)
        face = cross(add(q, p, -1), add(r, p, -1))
        for k in tri:
            total[keys[k]] = add(total.get(keys[k], (0.0, 0.0, 0.0)), face)
    return points, [unit(total[k]) for k in keys], triangles


def lathe(profile, origin, axis, n=16):
    """Turn (radius, height, normal radius, normal height) rows around an axis."""
    axis = unit(axis)
    u = unit(cross(axis, (0.0, 0.0, 1.0) if abs(axis[2]) < 0.9 else (1.0, 0.0, 0.0)))
    v = cross(axis, u)
    rows, normals = [], []
    for r, h, nr, nh in profile:
        ring = [add(tuple(x * cos(t) for x in u), v, sin(t)) for t in circle(n)]
        centre = add(origin, axis, h)
        rows.append([add(centre, d, r) for d in ring])
        normals.append([unit(add(tuple(x * nr for x in d), axis, nh)) for d in ring])
    return grid(rows, normals)


def circle(n):
    return [2 * pi * i / n for i in range(n)]


def smooth(line):
    """Give a (radius, height) line normals that point to its right-hand side."""
    out = []
    for i, (r, h) in enumerate(line):
        (r0, h0), (r1, h1) = line[max(i - 1, 0)], line[min(i + 1, len(line) - 1)]
        length = hypot(r1 - r0, h1 - h0)
        out.append((r, h, (h1 - h0) / length, (r0 - r1) / length))
    return out


def rod(p0, p1, r0, r1=None, bevel=0.006, n=16, sunk=False):
    """A cylinder or slight cone from p0 to p1 with soft edges; `sunk` drops a hidden p0 end."""
    r1 = r0 if r1 is None else r1
    length = hypot(*add(p1, p0, -1))
    profile = [
        (0, 0, 0, -1),
        (r0 - bevel, 0, 0, -1),
        (r0, bevel, 1, 0),
        (r1, length - bevel, 1, 0),
        (r1 - bevel, length, 0, 1),
        (0, length, 0, 1),
    ]
    return lathe(profile[2 * sunk :], p0, add(p1, p0, -1), n)


def ball(centre, r, n=14, rows=7):
    angles = [pi * (i / (rows - 1) - 0.5) for i in range(rows)]
    profile = [(r * cos(a), r * sin(a), cos(a), sin(a)) for a in angles]
    return lathe(profile, centre, (0.0, 1.0, 0.0), n)


def tube(path, radii, side, n=8, closed=False, depth=1.0):
    """Sweep an ellipse along a path; `side` gives the depth direction at each point."""
    rows, count = [], len(path)
    for i, (p, r) in enumerate(zip(path, radii)):
        before = path[(i - 1) % count] if closed else path[max(i - 1, 0)]
        after = path[(i + 1) % count] if closed else path[min(i + 1, count - 1)]
        d = unit(side[i])
        w = unit(cross(d, add(after, before, -1)))
        rows.append([add(add(p, w, r * cos(t)), d, r * depth * sin(t)) for t in circle(n)])
    return grid(rows + rows[:1] if closed else rows)


# --- the capsule shell -------------------------------------------------------------------------


def spline(knots, steps):
    out = []
    for i in range(len(knots) - 1):
        p0, p1, p2, p3 = (knots[min(max(k, 0), len(knots) - 1)] for k in range(i - 1, i + 3))
        for s in range(steps):
            t = s / steps
            out.append(
                tuple(
                    0.5
                    * (
                        2 * b
                        + (c - a) * t
                        + (2 * a - 5 * b + 4 * c - d) * t * t
                        + (3 * b - a - 3 * c + d) * t**3
                    )
                    for a, b, c, d in zip(p0, p1, p2, p3)
                )
            )
    return out + [knots[-1]]


# (radius, y) down the side of pose-front.png.
SIDE = spline(
    [
        (0.100, 0.08), (0.148, 0.12), (0.184, 0.16), (0.229, 0.22), (0.282, 0.32), (0.315, 0.42),
        (0.334, 0.52), (0.3455, 0.64), (0.349, 0.76), (0.345, 0.88), (0.334, 1.00), (0.310, 1.12),
        (0.262, 1.22), (0.180, 1.30), (0.090, 1.34), (0.0, 1.353),
    ],
    12,
)  # fmt: skip


def shell(theta, y, out=0.0):
    """Point and normal on the shell; theta 0 is the front, +90 degrees the arm side."""
    i = 0
    while i < len(SIDE) - 2 and SIDE[i + 1][1] < y:
        i += 1
    (r0, y0), (r1, y1) = SIDE[i], SIDE[i + 1]
    r = r0 + (r1 - r0) * (y - y0) / (y1 - y0)
    # Slope over a wider window than one segment, so shading stays smooth.
    (ra, ya), (rb, yb) = SIDE[max(i - 2, 0)], SIDE[min(i + 3, len(SIDE) - 1)]
    normal = unit(((yb - ya) * sin(theta), ra - rb, (yb - ya) * cos(theta)))
    return add((r * sin(theta), y, r * cos(theta)), normal, out), normal


def on_shell(x, y, out=0.0):
    """Project a front-view (x, y) onto the shell."""
    r = hypot(shell(0.0, y)[0][2])
    return shell(asin(x / r), y, out)


def outline(cx, cy, a, b, power, n):
    """A superellipse: power 2 is an ellipse, higher is closer to a rounded rectangle."""
    points = []
    for t in circle(n):
        c, s = cos(t), sin(t)
        # This spacing puts most points in the corners, where the curve is.
        x = a * abs(c) ** (2 / power) * (1 if c > 0 else -1)
        y = b * abs(s) ** (2 / power) * (1 if s > 0 else -1)
        points.append((cx + x, cy + y))
    return points


def decal(cx, cy, a, b, power, n, rings, out, dome=0.0):
    """A patch that follows the shell, raised by `out` and bulging by `dome` in the middle."""
    edge = outline(cx, cy, a, b, power, n)
    rows = []
    for i in range(rings + 1):
        k = 1 - i / rings
        lift = out + dome * (1 - k * k) ** 0.5
        rows.append([on_shell(cx + (x - cx) * k, cy + (y - cy) * k, lift)[0] for x, y in edge])
    return grid(rows)


# --- parts -------------------------------------------------------------------------------------


def arch(theta):
    """Lower edge of the body: raised at the front and back so the wheel shows."""
    from_axis = atan2(abs(sin(theta)), abs(cos(theta)))
    return 0.118 + 0.068 * smoothstep((radians(58) - from_axis) / radians(28))


def shell_patch(rows_of_y, n=48, out=0.0, inside=False):
    thetas = circle(n)
    if inside:
        thetas = thetas[::-1]
    pairs = [[shell(t, y(t), out) for t in thetas] for y in rows_of_y]
    sign = -1 if inside else 1
    return grid(
        [[p for p, _ in row] for row in pairs],
        [[tuple(sign * x for x in m) for _, m in row] for row in pairs],
    )


def between(k, top):
    return lambda t: arch(t) + (top - arch(t)) * k


def build_body():
    wall = -0.014
    n = 48
    rim = [[shell(t, arch(t), d)[0] for t in circle(n)] for d in (wall, 0.0)]

    def seam_y(t):
        return 0.335 + 0.085 * smoothstep((abs(atan2(sin(t), cos(t))) - radians(55)) / radians(35))

    seam = [
        [shell(t, seam_y(t) + dy, 0.0012)[0] for t in circle(48)] for dy in (-0.0022, 0.0022)
    ]
    chest, out = shell(0.0, 0.45)
    plate_y = SHOULDER[1] - 0.012
    return {
        "shell": [
            shell_patch([between(k / 7, NECK_Y) for k in range(8)], n),
            grid(rim),
            # Closes the neck, so a tilted head shows no hole and the seam no dark line.
            lathe(smooth([(0.346, 0), (0.25, 0.05), (0, 0.07)]), (0, 0.71, 0), (0, 1, 0), 20),
        ],
        "rubber": [
            shell_patch([between(k / 2, 0.4) for k in range(3)], n, wall, inside=True),
            lathe([(0.3, 0, 0, 1), (0, -0.03, 0, 1)], (0.0, 0.4, 0.0), (0.0, -1.0, 0.0), 24),
        ],
        "graphite": [
            grid(seam),
        ],
        "terracotta": [
            rod(add(chest, out, -0.01), add(chest, out, 0.006), 0.031, bevel=0.004, sunk=True),
            rod((0.32, plate_y, 0.0), (0.374, plate_y, 0.0), 0.09, bevel=0.012, n=22, sunk=True),
        ],
    }


def build_head():
    top = [p[1] for p in SIDE if p[1] > NECK_Y]
    ys = [NECK_Y] + top[13::14] + [SIDE[-1][1]]
    edge = outline(0.0, 0.954, 0.262, 0.202, 4.2, 40)
    lip = [on_shell(x, y, 0.003) for x, y in edge]
    skin = shell_patch([lambda t, y=y: y for y in dict.fromkeys(ys)])
    bezel = tube([p for p, _ in lip], [0.0095] * 40, [m for _, m in lip], 5, closed=True)
    return {"shell": [skin, bezel]}


def tilted(p):
    """Tip a point back about the hat centre, so the front brim clears the face."""
    a = radians(-22)
    y, z = p[1] - HAT[1], p[2] - HAT[2]
    return (p[0], HAT[1] + y * cos(a) - z * sin(a), HAT[2] + y * sin(a) + z * cos(a))


def build_hat():
    brim = smooth(
        [
            (0.350, -0.006), (0.372, -0.013), (0.385, -0.002), (0.382, 0.02),
            (0.371, 0.046), (0.350, 0.056),
        ]
    )  # fmt: skip
    start = asin(0.05 / 0.358)
    dome = []
    for i in range(8):
        a = start + (pi / 2 - start) * i / 7
        dome.append((0.358 * cos(a), 0.358 * sin(a), cos(a), sin(a)))
    patches = []
    for profile in (brim, dome):
        points, _, triangles = lathe(profile, HAT, (0.0, 1.0, 0.0), 48)
        n = 48
        rows = [[tilted(p) for p in points[i : i + n]] for i in range(0, len(points), n)]
        patches.append(grid(rows))
    return {"terracotta": patches}


def build_antenna():
    return {
        "graphite": [
            rod((0.0, 1.36, 0.0), (0.0, 1.388, 0.0), 0.021, n=12, sunk=True),
            rod((0.0, 1.38, 0.0), (0.012, 1.44, 0.0), 0.011, bevel=0.002, n=8, sunk=True),
        ],
        "terracotta": [rod((-0.014, 1.446, 0.0), (0.09, 1.446, 0.0), 0.031, bevel=0.01)],
    }


def build_wheel():
    side = [
        (0.120, -0.074), (0.146, -0.074), (0.160, -0.062), (0.169, -0.028),
        (0.169, 0.028), (0.160, 0.062), (0.146, 0.074), (0.120, 0.074),
    ]  # fmt: skip
    # Twelve tread blocks with a V groove between them.
    turns = [(k + f, f == 0) for k in range(12) for f in (0, 0.08, 0.5, 0.92)]
    rows = []
    for r, x in side:
        row = []
        for turn, groove in turns:
            d = r - (0.007 if groove and r > 0.15 else 0)
            t = 2 * pi * turn / 12
            row.append((x, AXLE[1] + d * cos(t), d * sin(t)))
        rows.append(row)
    parts = {"rubber": [grid(rows)], "shell": [], "terracotta": []}
    for s in (1.0, -1.0):

        def at(x, y=0.0, z=0.0, s=s):
            return (s * x, AXLE[1] + y, z)

        parts["shell"].append(rod(at(0.05), at(0.08), 0.124, bevel=0.01, n=24, sunk=True))
        # Off-centre bolts, so a turning wheel reads as turning.
        for t in circle(3):
            y, z = 0.075 * cos(t), 0.075 * sin(t)
            parts["terracotta"].append(
                rod(at(0.07, y, z), at(0.084, y, z), 0.013, bevel=0.003, n=6, sunk=True)
            )
    return parts


def build_shoulder():
    d = unit(add(ELBOW, SHOULDER, -1))
    return {
        "graphite": [
            ball(SHOULDER, 0.046),
            rod(add(SHOULDER, d, 0.04), add(SHOULDER, d, 0.155), 0.037, bevel=0.008, sunk=True),
        ],
        "terracotta": [rod(add(SHOULDER, d, 0.03), add(SHOULDER, d, 0.054), 0.04, n=14)],
    }


def build_elbow():
    def across(x0, x1, r):
        return rod(add(ELBOW, (x0, 0, 0)), add(ELBOW, (x1, 0, 0)), r, bevel=0.004, n=14)

    x, _, z = ELBOW
    return {
        "graphite": [
            across(-0.05, 0.058, 0.035),
            rod((x, 0.61, z), (x, 0.57, z), 0.032, bevel=0.002, n=12, sunk=True),
            rod((x, 0.582, z), (WRIST[0], 0.405, z), 0.057, 0.063, bevel=0.012, n=16),
        ],
        "terracotta": [
            across(-0.044, -0.030, 0.04),
            across(0.024, 0.040, 0.04),
            rod((WRIST[0], 0.415, z), (WRIST[0], 0.386, z), 0.052, bevel=0.007, n=14, sunk=True),
        ],
    }


def build_claw(side):
    knots = [
        (0.010, 0.0, 0.0), (0.030, -0.006, 0.021), (0.058, -0.035, 0.024), (0.071, -0.080, 0.024),
        (0.064, -0.130, 0.021), (0.045, -0.172, 0.015), (0.034, -0.190, 0.0),
    ]  # fmt: skip
    line = spline(knots, 2)
    path = [add(WRIST, (side * x, y, 0.0)) for x, y, _ in line]
    # Mirroring the depth direction too keeps the faces pointing outward.
    return {"graphite": [tube(path, [r for *_, r in line], [(0, 0, 1)] * len(line), 8, depth=1.15)]}


PARTS = {
    "wheel": build_wheel,
    "body": build_body,
    "chest_light": lambda: {"chest_light": [decal(0, 0.45, 0.024, 0.024, 2, 20, 3, 0.004, 0.009)]},
    "head": build_head,
    "face": lambda: {"screen": [decal(0, 0.954, 0.256, 0.196, 4.2, 40, 5, 0.006, 0.003)]},
    "eye_left": lambda: {"eyes": [decal(0.11, 0.936, 0.051, 0.026, 5, 24, 1, 0.0115)]},
    "eye_right": lambda: {"eyes": [decal(-0.11, 0.936, 0.051, 0.026, 5, 24, 1, 0.0115)]},
    "hat": build_hat,
    "antenna": build_antenna,
    "arm_shoulder": build_shoulder,
    "arm_elbow": build_elbow,
    "arm_hand": lambda: {"graphite": [ball(WRIST, 0.036)]},
    "claw_inner": lambda: build_claw(-1),
    "claw_outer": lambda: build_claw(1),
}


# --- glTF --------------------------------------------------------------------------------------


def tidy(values, digits=5):
    """Round, so the last bits of libm never reach the file; + 0.0 turns -0.0 into 0.0."""
    return [round(v, digits) + 0.0 for v in values]


def linear(colour):
    channels = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    return [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]


def material(name):
    colour, roughness, glows, double_sided = MATERIALS[name]
    rgb = linear(colour)
    out = {
        "name": name,
        "pbrMetallicRoughness": {
            "baseColorFactor": tidy(([0.0] * 3 if glows else rgb) + [1.0], 4),
            "metallicFactor": 0,
            "roughnessFactor": roughness,
        },
    }
    if glows:
        out["emissiveFactor"] = tidy(rgb, 4)
    if double_sided:
        out["doubleSided"] = True
    return out


def build():
    blob = bytearray()
    views, accessors, meshes = [], [], []

    def accessor(values, code, component, kind, width, target, bounds=False):
        views.append({"buffer": 0, "byteOffset": len(blob), "target": target})
        data = struct.pack(f"<{len(values)}{code}", *values)
        views[-1]["byteLength"] = len(data)
        blob.extend(data + b"\0" * (-len(data) % 4))
        entry = {
            "bufferView": len(views) - 1,
            "componentType": component,
            "count": len(values) // width,
            "type": kind,
        }
        if bounds:
            entry["min"] = [min(values[i::3]) for i in range(3)]
            entry["max"] = [max(values[i::3]) for i in range(3)]
        accessors.append(entry)
        return len(accessors) - 1

    def primitive(name, patches, pivot):
        positions, normals, indices, slots = [], [], [], {}
        for points, ns, triangles in patches:
            for k in (k for tri in triangles for k in tri):
                vertex = (*tidy(add(points[k], pivot, -1)), *tidy(ns[k]))
                if vertex not in slots:
                    slots[vertex] = len(slots)
                    positions += vertex[:3]
                    normals += vertex[3:]
                indices.append(slots[vertex])
        return {
            "attributes": {
                "POSITION": accessor(positions, "f", 5126, "VEC3", 3, 34962, bounds=True),
                "NORMAL": accessor(normals, "f", 5126, "VEC3", 3, 34962),
            },
            "indices": accessor(indices, "H", 5123, "SCALAR", 1, 34963),
            "material": list(MATERIALS).index(name),
        }

    names = list(NODES)
    nodes = []
    for name, (parent, pivot) in NODES.items():
        node = {"name": name}
        if parent:
            offset = tidy(add(pivot, NODES[parent][1], -1))
            if any(offset):
                node["translation"] = offset
        if name in PARTS:
            parts = PARTS[name]()
            node["mesh"] = len(meshes)
            meshes.append(
                {"name": name, "primitives": [primitive(m, p, pivot) for m, p in parts.items()]}
            )
        children = [i for i, n in enumerate(names) if NODES[n][0] == name]
        if children:
            node["children"] = children
        nodes.append(node)

    gltf = {
        "asset": {"version": "2.0", "generator": "robocoder scripts/make_foreman_glb.py"},
        "scene": 0,
        "scenes": [{"name": "foreman", "nodes": [0]}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": [material(name) for name in MATERIALS],
        "accessors": accessors,
        "bufferViews": views,
        "buffers": [{"byteLength": len(blob)}],
    }
    text = json.dumps(gltf, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    header = struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(text) + 8 + len(blob))
    return b"".join(
        [
            header,
            struct.pack("<I4s", len(text), b"JSON"), text,
            struct.pack("<I4s", len(blob), b"BIN\0"), bytes(blob),
        ]
    )  # fmt: skip


if __name__ == "__main__":
    OUT.write_bytes(build())
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")
