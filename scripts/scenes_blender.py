"""Build the task robots and foreman's clipboard (web/scenes/*.glb) with Blender 4.5 LTS.

    blender -b --factory-startup --python-exit-code 1 --python scripts/scenes_blender.py

Same axes, materials and curve fitting as scripts/foreman_blender.py, whose tools it uses. Blender is needed only to
rebuild the files; the site, the tests and CI use the committed .glb files. The PNG posters are pictures of the first
frame, taken from the site by scripts/scene_posters.mjs.
"""

import json
import struct
import sys
from math import cos, pi, sin
from pathlib import Path

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import foreman_blender as fb
from foreman_blender import Clip, add, assemble, ball, lathe, part, rod, turn, turns

OUT = Path(__file__).resolve().parents[1] / "web" / "scenes"


def box(centre, size, material, bevel=0.012, taper=1.0):
    """A rounded box; `taper` scales its top."""
    x, y, z = (s / 2 for s in size)
    corners = [(-x, -y, -z), (x, -y, -z), (x, -y, z), (-x, -y, z)]
    points = [add(centre, c) for c in corners] + [add(centre, (a * taper, -b, c * taper)) for a, b, c in corners]
    faces = [(0, 1, 2, 3), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    return part(points, faces, material, bevel=bevel)


def across(centre, half, r, material, n=20, bevel=0.006):
    """A pin along x."""
    return rod(add(centre, (-half, 0, 0)), add(centre, (half, 0, 0)), r, material, n=n, bevel=bevel)


def through(centre, z0, z1, r, material, n=20, bevel=0.006):
    """A pin along z."""
    return rod(add(centre, (0, 0, z0)), add(centre, (0, 0, z1)), r, material, n=n, bevel=bevel)


def spin(c, x=0.0, y=0.0, z=0.0):
    return turn(*(np.broadcast_to(np.asarray(a, float), c.t.shape) for a in (x, y, z)))


def place(c, x=0.0, y=0.0, z=0.0):
    return np.stack([np.broadcast_to(np.asarray(a, float), c.t.shape) for a in (x, y, z)], 1)


# --- cart-pole ------------------------------------------------------------------------------------

RAIL_Y, WHEEL_R = 0.40, 0.06
POLE = 0.70


def cart_bones(rail_y):
    y = rail_y + 0.02 + 2 * WHEEL_R + 0.055
    return {
        "root": (None, (0.0, 0.0, 0.0)),
        "cart": ("root", (0.0, y, 0.0)),
        "pole": ("cart", (0.0, y + 0.03, 0.135)),
        "wheel_left": ("cart", (-0.11, rail_y + 0.02 + WHEEL_R, 0.0)),
        "wheel_right": ("cart", (0.11, rail_y + 0.02 + WHEEL_R, 0.0)),
    }


CARTPOLE = cart_bones(RAIL_Y)


def cartpole_parts(rail_y=RAIL_Y, length=POLE, up=1):
    """Cart, pole and rail; `up` is -1 for a pole that hangs at rest."""
    bones = cart_bones(rail_y)
    y, hinge = bones["cart"][1][1], bones["pole"][1]
    stand = [box((0, rail_y, 0), (1.74, 0.04, 0.17), "graphite", 0.008)]
    stand += [box((s * 0.875, rail_y + 0.045, 0), (0.05, 0.13, 0.19), "terracotta", 0.012) for s in (-1, 1)]
    for s in (-1, 1):
        stand.append(box((s * 0.66, rail_y / 2, 0), (0.06, rail_y - 0.03, 0.09), "graphite", 0.01))
        stand.append(box((s * 0.66, 0.02, 0), (0.13, 0.04, 0.46), "graphite", 0.012))
    stand += [box((x, rail_y + 0.001, 0.0855), (0.008, 0.018 if x else 0.03, 0.004), "shell", 0) for x in np.arange(-6, 7) * 0.12]
    cart = [
        box((0, y, 0), (0.36, 0.13, 0.21), "shell", 0.028),
        box((0, y - 0.045, 0), (0.372, 0.03, 0.222), "graphite", 0.008),
        through(hinge, -0.035, 0.004, 0.052, "graphite", 24, 0.008),
    ]

    def along(d):
        return add(hinge, (0, up * d, 0.016))

    pole = [
        through(hinge, -0.002, 0.034, 0.042, "terracotta", 24, 0.008),
        rod(along(0.03), along(length - 0.02), 0.0185, "terracotta", n=16, bevel=0.004),
        rod(along(0.03), along(0.085), 0.026, "graphite", n=16, bevel=0.005),
        ball(along(length), 0.043, "graphite", 20, 11),
    ]
    light = add((0, y, 0), (-0.125, 0.012, 0.106))
    lamp = [lathe([(0.016, -0.004), (0.016, 0.002), (0.011, 0.007), (0, 0.009)], light, (0, 0, 1), 16, "chest_light")]
    wheels = {}
    for name in ("wheel_left", "wheel_right"):
        c = bones[name][1]
        wheels[name] = [through(c, s * 0.075 - 0.016, s * 0.075 + 0.016, WHEEL_R, "rubber", 20, 0.007) for s in (-1, 1)]
        wheels[name].append(through(c, -0.096, 0.096, 0.02, "terracotta", 6, 0.003))
        for t in turns(3):  # off-centre bolts, so a turning wheel reads as turning
            wheels[name].append(through(add(c, (0.028 * cos(t), 0.028 * sin(t), 0)), 0.085, 0.0945, 0.006, "shell", 6, 0))
    return {"root": ("stand_mesh", stand), "cart": ("cart_mesh", cart), "pole": ("pole_mesh", pole),
            "light": ("status_light", lamp), **{k: (f"{k}_mesh", v) for k, v in wheels.items()}}  # fmt: skip


def cart_path(c):
    """Where the cart is; foreman's eyes follow it in the clipboard scene, which has the same length."""
    return c.keys((0, 0), (0.2, 0), (1.95, 0.34), (4.4, -0.34), (7.0, 0.16), (9.0, 0), (9.6, 0), soft=0.13)


def balance():
    """The pole obeys gravity: for a cart that moves by x(t), the upright solution of theta'' = (g sin theta - x'') / l
    that repeats with the loop, found per frequency (small angles)."""
    c = Clip(9.6, True)
    x = cart_path(c) + 0.012 * c.wave(7) + 0.007 * c.wave(11, 0.3)  # a controller never stands quite still
    w = 2 * pi * np.fft.rfftfreq(len(x) - 1, 1 / fb.FPS)
    g, length = 9.81 * 0.24, 1.0  # weak gravity and a longer pole than the drawn one: a desk model looks better calm
    lean = np.fft.irfft(-np.fft.rfft(x[:-1]) * w**2 / (length * w**2 + g), len(x) - 1)
    lean = np.append(lean, lean[0])
    roll = -np.degrees(x / WHEEL_R)
    return c, {
        ("cart", "location"): place(c, x=x),
        ("pole", "rotation_quaternion"): spin(c, z=-np.degrees(lean)),
        ("wheel_left", "rotation_quaternion"): spin(c, z=roll),
        ("wheel_right", "rotation_quaternion"): spin(c, z=roll),
    }


# --- swing-ups: hang, swing up, balance, swing back down ----------------------------------------------
# Units here: gravity, mass and link length are 1. Without friction a swing-up played backwards obeys the same physics,
# so the way down is the way up reversed and the loop has no seam. The *_SWING numbers come from a
# search for gentle motions that reach the top.


def shoot(slope, drive, goal, length, frames):
    """The state at every frame, from hanging at rest to `goal`; `drive` holds the inputs at every half step."""
    n = 8 * frames  # Runge-Kutta steps
    h, states = length / n, [np.zeros(len(goal))]
    for i in range(0, 2 * n, 2):
        s = states[-1]
        before, middle, after = drive[:, i], drive[:, i + 1], drive[:, i + 2]
        k1 = slope(s, *before)
        k2 = slope(s + h / 2 * k1, *middle)
        k3 = slope(s + h / 2 * k2, *middle)
        k4 = slope(s + h * k3, *after)
        states.append(s + h / 6 * (k1 + 2 * k2 + 2 * k3 + k4))
    return np.array(states)[::8].T


def settle(path, speed, goal, length):
    """The motion ends within a degree of its goal; ease that rest, in place and speed, out over the last quarter."""
    off, drift = path[-1] - goal, speed[-1]
    assert abs(off) < 0.017 and abs(drift) < 0.017, "the swing-up misses the top"
    s = np.clip(np.linspace(-3, 1, len(path)), 0, 1)
    return path - off * (3 * s**2 - 2 * s**3) - drift * length / 4 * (s**3 - s**2)


def half_steps(frames):
    return np.arange(16 * frames + 1) / (16 * frames)


def there_and_back(c, up, wait):
    """`up` from `wait` seconds on, a hold, and the same backwards."""
    half = len(c.t) // 2
    start = round(wait * fb.FPS)
    first = np.concatenate([np.full(start, up[0]), up, np.full(half + 1 - start - len(up), up[-1])])
    return np.concatenate([first, first[-2::-1]])


SWING_RAIL_Y, SWING_POLE = 0.47, 0.55
CART_SWING = np.array([0.0189, 0.0745, 0.2657, -0.1908, -0.3034, 0.1884, -0.4009, 0.0103, 0.0946, -0.2226])  # its acceleration, as sines


def swingup_parts():
    """The cart-pole on a higher rail with a shorter pole, which can hang."""
    return cartpole_parts(SWING_RAIL_Y, SWING_POLE, -1)


def swingup():
    c = Clip(9.6, True)
    frames, length = round(3.9 * fb.FPS), 11.0

    def slope(s, push):
        _, v, q, w = s  # cart, its speed, pole from hanging, its speed
        return np.array([v, push, w, -sin(q) - push * cos(q)])

    waves = np.sin(np.outer(np.arange(1, len(CART_SWING) + 1), pi * half_steps(frames)))
    x, v, q, w = shoot(slope, (CART_SWING @ waves)[None], (0, 0, pi, 0), length, frames)
    x = there_and_back(c, SWING_POLE * settle(x, v, 0, length), 0.2)
    q = there_and_back(c, settle(q, w, pi, length), 0.2)
    roll = -np.degrees(x / WHEEL_R)
    return c, {
        ("cart", "location"): place(c, x=x),
        ("pole", "rotation_quaternion"): spin(c, z=np.degrees(q)),
        ("wheel_left", "rotation_quaternion"): spin(c, z=roll),
        ("wheel_right", "rotation_quaternion"): spin(c, z=roll),
    }


# --- acrobot ---------------------------------------------------------------------------------------

LINK = 0.36
PIVOT = (0.0, 0.84, 0.0)
FRAME_X, FRAME_Z, GOAL_Y = 0.46, -0.105, PIVOT[1] + 1.6 * LINK  # the task's line: 1.6 links above the pivot
ACROBOT = {
    "root": (None, (0.0, 0.0, 0.0)),
    "link1": ("root", PIVOT),
    "link2": ("link1", add(PIVOT, (0, -LINK, 0))),
}
ACROBOT_SWING = np.array([2.7399, -2.2741, 4.1184, -3.7178, 0.4492, -0.376, 0.5226, 0.0116, 0.1635, 0.0935, -0.0648, 0.0989, 0.038, 0.1108])


def acrobot_parts():
    """Two links in front of a frame that carries the pivot and the goal line. Only the elbow has a motor."""
    z = FRAME_Z
    frame = [
        box((0, PIVOT[1], z), (2 * FRAME_X, 0.055, 0.05), "graphite", 0.008),
        box((0, 0.045, z), (2 * FRAME_X, 0.04, 0.04), "graphite", 0.008),
        box((0, PIVOT[1], z + 0.008), (0.24, 0.115, 0.086), "shell", 0.022),
        through(PIVOT, z + 0.04, -0.012, 0.036, "graphite", 24, 0.005),
    ]
    for s in (-1, 1):
        frame += [
            box((s * FRAME_X, 0.02, z), (0.12, 0.04, 0.50), "graphite", 0.012),
            box((s * FRAME_X, (GOAL_Y + 0.02) / 2, z), (0.05, GOAL_Y - 0.02, 0.06), "shell", 0.012),
            box((s * FRAME_X, PIVOT[1], z), (0.07, 0.085, 0.08), "graphite", 0.012),
            box((s * FRAME_X, GOAL_Y, z), (0.07, 0.07, 0.08), "terracotta", 0.012),
        ]
    goal = [across((0, GOAL_Y, z), FRAME_X - 0.036, 0.0095, "eyes", 12, 0)]
    elbow = ACROBOT["link2"][1]
    upper = [
        through(PIVOT, -0.014, 0.026, 0.045, "graphite", 24, 0.008),
        through(PIVOT, 0.02, 0.031, 0.024, "terracotta", 20, 0.004),
        box(add(PIVOT, (0, -LINK / 2, 0.006)), (0.05, LINK - 0.09, 0.034), "shell", 0.012),
        through(elbow, -0.034, 0.04, 0.05, "graphite", 28, 0.008),
        through(elbow, -0.042, -0.03, 0.036, "terracotta", 24, 0.004),
    ]

    def along(d):
        return add(elbow, (0, -d, 0.085))

    lower = [
        through(elbow, 0.044, 0.108, 0.040, "terracotta", 24, 0.008),
        rod(along(0.03), along(LINK - 0.02), 0.0175, "terracotta", n=16, bevel=0.004),
        rod(along(0.03), along(0.08), 0.0245, "graphite", n=16, bevel=0.005),
        ball(along(LINK), 0.034, "graphite", 20, 11),
    ]
    lamp = [lathe([(0.013, -0.004), (0.013, 0.002), (0.009, 0.006), (0, 0.008)], (-0.085, PIVOT[1] + 0.02, z + 0.051), (0, 0, 1), 16, "chest_light")]
    return {"root": ("frame_mesh", frame), "root:goal": ("goal_mesh", goal), "link1": ("link1_mesh", upper), "link2": ("link2_mesh", lower), "light": ("status_light", lamp)}


def acrobot():
    """The elbow follows its path; the shoulder has no motor, so its path follows from the task's equations of motion."""
    c = Clip(12.0, True)
    frames, length = round(5.2 * fb.FPS), 15.0
    inertia = 1 / 12  # uniform rods

    def slope(s, q2, w2, a2):
        q1, w1 = s
        bend = sin(q2) / 2
        pull = (0.25 + cos(q2) / 2 + inertia) * a2 - bend * w2 * (w2 + 2 * w1) + 1.5 * sin(q1) + 0.5 * sin(q1 + q2)
        return np.array([w1, -pull / (1.5 + cos(q2) + 2 * inertia)])

    # The elbow's path is a sum of sin(k pi u) sin(pi u)^2, which starts and ends at rest; with its two time derivatives.
    u = half_steps(frames)
    k, r = np.arange(1, len(ACROBOT_SWING) + 1)[:, None] * pi / length, pi / length
    a, da, dda = np.sin(k * length * u), k * np.cos(k * length * u), -k * k * np.sin(k * length * u)
    b, db, ddb = np.sin(pi * u) ** 2, r * np.sin(2 * pi * u), 2 * r * r * np.cos(2 * pi * u)
    elbow = np.array([ACROBOT_SWING @ x for x in (a * b, da * b + a * db, dda * b + 2 * da * db + a * ddb)])
    q1, w1 = shoot(slope, elbow, (pi, 0), length, frames)
    return c, {
        ("link1", "rotation_quaternion"): spin(c, z=np.degrees(there_and_back(c, settle(q1, w1, pi, length), 0))),
        ("link2", "rotation_quaternion"): spin(c, z=np.degrees(there_and_back(c, elbow[0, ::16], 0))),
    }


# --- desk arm: the joints of the SO-101 --------------------------------------------------------------

SHOULDER, UPPER, FORE, TOOL = (0.0, 0.34, 0.0), 0.50, 0.46, 0.33
ELBOW = add(SHOULDER, (0, UPPER, 0))
WRIST = add(ELBOW, (0, 0, FORE))
TIP = add(WRIST, (0, -TOOL, 0))
CUBE = 0.11
ARM = {
    "root": (None, (0.0, 0.0, 0.0)),
    "shoulder_pan": ("root", (0.0, 0.14, 0.0)),
    "shoulder_lift": ("shoulder_pan", SHOULDER),
    "elbow_flex": ("shoulder_lift", ELBOW),
    "wrist_flex": ("elbow_flex", WRIST),
    "wrist_roll": ("wrist_flex", add(WRIST, (0, -0.09, 0))),
    "gripper": ("wrist_roll", add(WRIST, (0.04, -0.17, 0))),
    "cube": ("root", (0.0, CUBE / 2, 0.0)),
    "target": ("root", (0.0, 0.0, 0.0)),
}


def servo(c, material="graphite"):
    """A bus servo on its joint: dark case, orange horns."""
    return [
        box(c, (0.13, 0.10, 0.12), material, 0.012),
        across(c, 0.082, 0.038, "terracotta", 20, 0.006),
        across(c, 0.088, 0.012, "graphite", 6, 0.002),
    ]


def arm_parts():
    base = [
        box((0, 0.02, -0.02), (0.40, 0.04, 0.42), "graphite", 0.014),
        lathe([(0.15, 0.03), (0.15, 0.07), (0.125, 0.125), (0.115, 0.135), (0, 0.135)], (0, 0, 0), (0, 1, 0), 32, "shell", bevel=0.008),
        lathe([(0.121, 0.13), (0.121, 0.143), (0, 0.143)], (0, 0, 0), (0, 1, 0), 32, "terracotta", bevel=0.004),
    ]
    base += [rod((x, 0.03, z), (x, 0.05, z), 0.016, "terracotta", n=6, bevel=0.003) for x in (-0.165, 0.165) for z in (-0.19, 0.15)]
    pan = [
        rod((0, 0.14, 0), (0, 0.185, 0), 0.105, "graphite", n=28, bevel=0.01),
        *(box((s * 0.088, 0.262, 0), (0.026, 0.20, 0.13), "shell", 0.012, 0.8) for s in (-1, 1)),
        box((0, 0.20, 0), (0.19, 0.04, 0.15), "shell", 0.012),
    ]
    up = add(SHOULDER, (0, UPPER / 2, 0))
    upper = [
        *servo(SHOULDER),
        box(add(up, (0, 0.0, 0)), (0.092, UPPER - 0.13, 0.088), "shell", 0.02, 0.86),
        box(add(up, (0, -0.02, 0.046)), (0.045, 0.20, 0.012), "graphite", 0.004),
        *(box(add(ELBOW, (s * 0.088, -0.045, 0)), (0.022, 0.17, 0.09), "shell", 0.01) for s in (-1, 1)),
        box(add(ELBOW, (0, -0.105, 0)), (0.19, 0.04, 0.09), "shell", 0.012),
    ]
    mid = add(ELBOW, (0, 0, FORE / 2))
    fore = [
        *servo(ELBOW),
        box(mid, (0.084, 0.078, FORE - 0.12), "shell", 0.019),
        box(add(mid, (0, 0.04, 0.0)), (0.042, 0.012, 0.19), "graphite", 0.004),
        *(box(add(WRIST, (s * 0.078, 0, -0.04)), (0.02, 0.08, 0.14), "shell", 0.009) for s in (-1, 1)),
        box(add(WRIST, (0, 0, -0.095)), (0.17, 0.08, 0.034), "shell", 0.011),
    ]
    wrist = [
        box(WRIST, (0.112, 0.09, 0.10), "graphite", 0.012),
        across(WRIST, 0.098, 0.032, "terracotta", 20, 0.006),
        rod(add(WRIST, (0, -0.03, 0)), add(WRIST, (0, -0.088, 0)), 0.045, "graphite", n=20, bevel=0.007),
        rod(add(WRIST, (0, -0.074, 0)), add(WRIST, (0, -0.09, 0)), 0.052, "terracotta", n=24, bevel=0.005),
    ]

    def jaw(side):
        """A finger with its flat inner face at x = side * CUBE / 2."""
        inner = CUBE / 2 + 0.001
        rows = []
        for y, wide, deep in ((-0.165, 0.030, 0.036), (-0.24, 0.036, 0.040), (-0.30, 0.026, 0.034), (-TOOL, 0.013, 0.026)):
            rows.append([add(WRIST, (side * u, y, v)) for u, v in ((inner, deep), (inner + wide, deep), (inner + wide, -deep), (inner, -deep))])
        pad = box(add(WRIST, (side * (inner + 0.002), -0.29, 0)), (0.008, 0.066, 0.05), "rubber", 0.002)
        return [part(*fb.skin(rows, caps="both"), "graphite", bevel=0.007), pad]

    palm = [
        box(add(WRIST, (0, -0.128, 0)), (0.17, 0.066, 0.10), "shell", 0.016),
        *jaw(-1),
        box(add(WRIST, (-0.066, -0.162, 0)), (0.05, 0.05, 0.075), "graphite", 0.009),
        through(add(WRIST, (0.04, -0.158, 0)), -0.056, 0.056, 0.030, "terracotta", 20, 0.005),
    ]
    moving = [*jaw(1), box(add(WRIST, (0.062, -0.166, 0)), (0.06, 0.042, 0.066), "graphite", 0.009)]
    cube = [box((0, CUBE / 2, 0), (CUBE,) * 3, "terracotta", 0.011)]
    lamp = [lathe([(0.013, -0.004), (0.013, 0.002), (0.009, 0.006), (0, 0.008)], (0, 0.055, 0.148), (0, 0.25, 1), 16, "chest_light")]
    return {
        "root": ("base_mesh", base), "shoulder_pan": ("shoulder_pan_mesh", pan), "shoulder_lift": ("shoulder_lift_mesh", upper),
        "elbow_flex": ("elbow_flex_mesh", fore), "wrist_flex": ("wrist_flex_mesh", wrist), "wrist_roll": ("wrist_roll_mesh", palm),
        "gripper": ("gripper_mesh", moving), "cube": ("cube_mesh", cube), "target": ("target_mesh", [ball((0, 0, 0), 0.042, "eyes", 24, 13)]),
        "light": ("status_light", lamp),
    }  # fmt: skip


def joints(c, pan, r, y, tilt):
    """Joint turns that put the tip at distance r and height y, in the direction pan. tilt 0 points the tool straight
    down, 90 straight ahead. Degrees in and out."""
    g = np.radians(np.broadcast_to(np.asarray(tilt, float), c.t.shape))
    out, up = r - TOOL * np.sin(g), y + TOOL * np.cos(g) - SHOULDER[1]
    d = np.hypot(out, up)
    assert d.max() < UPPER + FORE - 0.005, "out of reach"
    lift = np.arctan2(out, up) - np.arccos((UPPER**2 + d**2 - FORE**2) / (2 * UPPER * d))
    dip = np.arctan2(UPPER * np.cos(lift) - up, out - UPPER * np.sin(lift))  # forearm below the horizon
    return {
        ("shoulder_pan", "rotation_quaternion"): spin(c, y=pan),
        ("shoulder_lift", "rotation_quaternion"): spin(c, x=np.degrees(lift)),
        ("elbow_flex", "rotation_quaternion"): spin(c, x=np.degrees(dip - lift)),
        ("wrist_flex", "rotation_quaternion"): spin(c, x=np.degrees(-g - dip)),
    }


def pick_place():
    """Takes the cube from one side to the other and back, so the loop needs no reset."""
    c = Clip(9.6, True)
    side, half = 48, 4.8
    grasp, hover = 0.028, 0.30

    def twice(stops, sign=1):
        return [*stops[:-1], *((t + half, sign * v) for t, v in stops)]

    pan = c.keys(*twice([(0, -side), (1.55, -side), (1.7, -side - 1.5), (3.0, side), (half, side)], -1), soft=0.06)
    y = c.keys(*twice([(0, hover), (0.15, hover + 0.012), (0.95, grasp), (1.3, grasp), (1.95, hover + 0.05), (2.5, hover + 0.03), (3.45, grasp), (3.8, grasp), (4.55, hover), (half, hover)]), soft=0.035)
    r = c.keys(*twice([(0, 0.60), (1.4, 0.60), (2.3, 0.52), (3.1, 0.60), (half, 0.60)]), soft=0.06)
    wide = c.keys(*twice([(0, 24), (0.9, 24), (1.18, 0), (3.52, 0), (3.78, 24), (half, 24)]), soft=0.02)
    held = [(1.24, 3.46), (half + 1.24, half + 3.46)]  # from closed jaws to a cube on the table
    yaw, high, far = np.full_like(c.t, -side), np.zeros_like(c.t), np.full_like(c.t, 0.60)
    for a, b in held:
        now, after = (c.t >= a) & (c.t <= b), c.t > b
        yaw[now], high[now], far[now] = pan[now], y[now] - grasp, r[now]
        yaw[after] = side if b < half else -side
    yaw = np.where(high < 1e-3, np.round(yaw / side) * side, yaw)
    p = np.radians(yaw)
    return c, {
        **joints(c, pan, r, y, 0),
        ("gripper", "rotation_quaternion"): spin(c, z=wide),
        ("cube", "location"): place(c, far * np.sin(p), np.maximum(high, 0), far * np.cos(p)),
        ("cube", "rotation_quaternion"): spin(c, y=yaw),
        ("target", "scale"): place(c, 1e-3, 1e-3, 1e-3),
    }


def late(c, x, seconds):
    """The same looping track, started `seconds` later."""
    turned = np.roll(x[:-1], round(seconds * fb.FPS))
    return np.append(turned, turned[0])


def reach():
    """The target jumps, the arm springs after it, settles and holds."""
    c = Clip(9.6, True)
    goals = [(-38, 0.70, 0.62), (22, 0.80, 0.42), (46, 0.62, 0.86), (-8, 0.74, 0.24)]  # pan, distance, height
    beat = c.seconds / len(goals)

    def path(i):
        stops = [(0, goals[0][i])]
        for k in range(len(goals)):
            stops += [((k + 1) * beat - 0.8, goals[k][i]), ((k + 1) * beat, goals[(k + 1) % len(goals)][i])]
        # The arm needs the first second of a beat to settle, so the hops run 0.25 s into the next beat.
        return late(c, c.keys(*stops, soft=0.05), 0.25)

    pan, r, y = (path(i) for i in range(3))
    p = np.radians(pan)

    def chase(x):
        return x + c.lag(x, 0.95, 0.78)

    hand = late(c, c.keys(*((k * beat + t, v) for k in range(4) for t, v in ((0, 14), (0.5, 20), (1.2, 4), (1.75, 4))), (9.6, 14), soft=0.06), 0.25)
    near = 0.052  # the tip stops at the target's skin
    a = np.radians(55)
    return c, {
        **joints(c, chase(pan), chase(r) - near * sin(a), chase(y) + near * cos(a), 55),
        ("gripper", "rotation_quaternion"): spin(c, z=hand),
        ("target", "location"): place(c, r * np.sin(p), y, r * np.cos(p)),
        ("cube", "scale"): place(c, 1e-3, 1e-3, 1e-3),
    }


# --- peg in socket: props and a clip for the bones of arm.glb -----------------------------------------------

PEG_Y, SOCKET_Y, SOCKET_W, HOLE = 2.5 * CUBE, CUBE, 1.9 * CUBE, 1.1 * CUBE  # the task's sizes, for a peg as wide as the cube
PEG_PAN, SOCKET_PAN, SOCKET_YAW, FAR_OUT = -44, 40, 14, 0.60
INSERT = {
    **{k: v for k, v in ARM.items() if k not in ("cube", "target")},
    "peg": ("root", (0.0, PEG_Y / 2, 0.0)),
    "socket": ("root", (FAR_OUT * sin(np.radians(SOCKET_PAN)), 0.0, FAR_OUT * cos(np.radians(SOCKET_PAN)))),
}


def insert_parts():
    at = INSERT["socket"][1]

    def ring(outer, inner, y0, y1, material, bevel):
        rows = [[add(at, (sx * w / 2, y, sz * w / 2)) for sx, sz in ((-1, -1), (1, -1), (1, 1), (-1, 1))] for w, y in ((outer, y0), (outer, y1), (inner, y1), (inner, y0))]
        return part(*fb.skin([*rows, rows[0]]), material, bevel=bevel)

    socket = [
        ring(SOCKET_W, HOLE, 0, SOCKET_Y - 0.012, "graphite", 0.006),
        ring(SOCKET_W + 0.004, HOLE, SOCKET_Y - 0.014, SOCKET_Y, "shell", 0.004),
        box(add(at, (0, 0.001, 0)), (HOLE, 0.002, HOLE), "rubber", 0),  # the dark bottom of the hole
    ]
    return {"peg": ("peg_mesh", [box((0, PEG_Y / 2, 0), (CUBE, PEG_Y, CUBE), "terracotta", 0.011)]), "socket": ("socket_mesh", socket)}


def insert():
    """Lifts the peg, turns it over the socket until it fits, drops it in and lets go. Then the same backwards."""
    c, half = Clip(12.0, True), Clip(6.0, False)
    grasp, hover, turned = 0.165, 0.35, -20 - PEG_PAN  # the peg stands at a yaw of -20
    pan = half.keys((0, PEG_PAN), (1.85, PEG_PAN), (3.05, SOCKET_PAN), (6, SOCKET_PAN), soft=0.05)
    roll = half.keys((0, turned), (3.1, turned), (3.95, SOCKET_YAW - SOCKET_PAN), (6, SOCKET_YAW - SOCKET_PAN), soft=0.04)
    y = half.keys((0, hover), (0.15, hover), (0.95, grasp), (1.35, grasp), (2.1, hover), (4.1, hover), (4.75, grasp), (5.1, grasp), (5.75, hover), (6, hover))
    wide = half.keys((0, 24), (0.9, 24), (1.18, 0), (4.85, 0), (5.08, 24), (6, 24), soft=0.02)
    pan, roll, y, wide = (there_and_back(c, x, 0) for x in (pan, roll, y, wide))
    beat = np.minimum(c.t, c.seconds - c.t)
    held = np.clip(beat, 1.24, 4.82)  # the peg follows the jaws while they are closed
    at = np.round(held * fb.FPS).astype(int)
    p = np.radians(pan[at])
    return c, {
        **joints(c, pan, FAR_OUT, y, 0),
        ("wrist_roll", "rotation_quaternion"): spin(c, y=roll),
        ("gripper", "rotation_quaternion"): spin(c, z=wide),
        ("peg", "location"): place(c, FAR_OUT * np.sin(p), np.maximum(y[at] - grasp, 0), FAR_OUT * np.cos(p)),
        ("peg", "rotation_quaternion"): spin(c, y=pan[at] + roll[at]),
        ("socket", "rotation_quaternion"): spin(c, y=SOCKET_YAW),
    }


# --- biped on its test rig ---------------------------------------------------------------------------

DECK, ANKLE_Y, THIGH, SHIN = 0.03, 0.105, 0.35, 0.34
HIP = (0.0, ANKLE_Y + THIGH + SHIN, 0.0)
LEG_Z, CHEST, CHEST_X = 0.105, 0.27, 0.092  # leg from the middle; chest above the hips; half its depth
PAD_X, PAD_HALF = 0.40, 0.03  # where the pads wait
ROD_END, SLEEVE = 0.94, 0.55  # a rod runs back into a fixed sleeve
RAM_Y = HIP[1] - 0.045 + CHEST  # he stands with bent knees
BIPED = {
    "root": (None, (0.0, 0.0, 0.0)),
    "torso": ("root", HIP),
    "ram_left": ("root", (-PAD_X, RAM_Y, 0.0)),
    "ram_right": ("root", (PAD_X, RAM_Y, 0.0)),
}
for _s, _z in (("l", LEG_Z), ("r", -LEG_Z)):
    BIPED[f"thigh_{_s}"] = ("torso", (0.0, HIP[1], _z))
    BIPED[f"shin_{_s}"] = (f"thigh_{_s}", (0.0, HIP[1] - THIGH, _z))
    BIPED[f"foot_{_s}"] = (f"shin_{_s}", (0.0, ANKLE_Y, _z))


def biped_parts():
    """Hips, knees and ankles that bend in one plane, like the task's; two rams stand in for its two pushes."""
    rig = [box((0, DECK / 2, 0), (2.06, DECK, 0.52), "graphite", 0.01)]
    rig += [box((x, DECK, 0.235), (0.008, 0.004, 0.03), "shell", 0) for x in np.arange(-5, 6) * 0.12]
    for s in (-1, 1):
        rig += [
            box((s * 0.88, 0.055, 0), (0.17, 0.06, 0.24), "graphite", 0.012),
            box((s * 0.88, (RAM_Y + 0.05) / 2, 0), (0.07, RAM_Y - 0.05, 0.09), "graphite", 0.012),
            box((s * 0.86, RAM_Y, 0), (0.20, 0.13, 0.14), "shell", 0.022),
            rod((s * SLEEVE, RAM_Y, 0), (s * 0.80, RAM_Y, 0), 0.028, "graphite", n=20, bevel=0.004),
            rod((s * (SLEEVE - 0.004), RAM_Y, 0), (s * (SLEEVE + 0.02), RAM_Y, 0), 0.034, "terracotta", n=24, bevel=0.005),
        ]
    out = {"root": ("rig_mesh", rig)}
    for name, s in (("ram_left", -1), ("ram_right", 1)):
        out[name] = (f"{name}_mesh", [
            rod((s * (PAD_X + 0.02), RAM_Y, 0), (s * ROD_END, RAM_Y, 0), 0.017, "shell", n=16, bevel=0.003),
            rod((s * (PAD_X + 0.005), RAM_Y, 0), (s * (PAD_X + 0.035), RAM_Y, 0), 0.05, "terracotta", n=24, bevel=0.007),
            rod((s * (PAD_X - PAD_HALF), RAM_Y, 0), (s * (PAD_X + 0.012), RAM_Y, 0), 0.062, "rubber", n=24, bevel=0.012),
        ])  # fmt: skip
    x, y, _ = HIP
    out["torso"] = ("torso_mesh", [
        through(HIP, -0.062, 0.062, 0.058, "graphite", 24, 0.01),
        box((x, y + 0.075, 0), (0.115, 0.08, 0.13), "graphite", 0.014),
        box((x, y + 0.245, 0), (0.165, 0.28, 0.25), "shell", 0.034, 1.06),
        box((x, y + 0.12, 0), (0.172, 0.022, 0.245), "terracotta", 0.006),
        box((x + 0.079, y + CHEST, 0), (0.026, 0.13, 0.15), "graphite", 0.008),
        box((x - 0.079, y + CHEST, 0), (0.026, 0.13, 0.15), "graphite", 0.008),
        rod((x, y + 0.375, 0), (x, y + 0.408, 0), 0.045, "graphite", n=24, bevel=0.005),
        box((x, y + 0.44, 0), (0.12, 0.07, 0.19), "shell", 0.022),
        box((x + 0.054, y + 0.44, 0), (0.02, 0.032, 0.15), "screen", 0.006),
    ])  # fmt: skip
    out["light"] = ("status_light", [lathe([(0.014, -0.004), (0.014, 0.002), (0.01, 0.006), (0, 0.008)], (x, y + 0.31, 0.1285), (0, 0, 1), 16, "chest_light")])
    for side, z in (("l", LEG_Z), ("r", -LEG_Z)):
        hip, knee, ankle = (x, y, z), (x, y - THIGH, z), (x, ANKLE_Y, z)
        out[f"thigh_{side}"] = (f"thigh_{side}_mesh", [
            through(hip, -0.042, 0.042, 0.056, "graphite", 24, 0.01),
            through(hip, -0.047, 0.047, 0.032, "terracotta", 20, 0.005),
            box(add(hip, (0, -THIGH / 2 - 0.004, 0)), (0.092, THIGH - 0.115, 0.076), "shell", 0.02, 1.14),
            box(add(hip, (0.047, -THIGH / 2 + 0.01, 0)), (0.012, 0.13, 0.036), "graphite", 0.004),
            through(knee, -0.027, 0.027, 0.047, "shell", 24, 0.008),
        ])  # fmt: skip
        out[f"shin_{side}"] = (f"shin_{side}_mesh", [
            through(knee, -0.041, -0.029, 0.045, "graphite", 24, 0.004),
            through(knee, 0.029, 0.041, 0.045, "graphite", 24, 0.004),
            through(knee, -0.046, 0.046, 0.025, "terracotta", 20, 0.004),
            box(add(knee, (0, -SHIN / 2 - 0.012, 0)), (0.062, SHIN - 0.10, 0.074), "graphite", 0.014, 1.15),
            box(add(knee, (0.03, -SHIN / 2 - 0.005, 0)), (0.024, 0.17, 0.056), "shell", 0.009),
            through(ankle, -0.024, 0.024, 0.033, "graphite", 20, 0.006),
        ])  # fmt: skip
        out[f"foot_{side}"] = (f"foot_{side}_mesh", [
            box((x, DECK + 0.011, z), (0.27, 0.022, 0.108), "rubber", 0.006),
            box((x, DECK + 0.034, z), (0.25, 0.03, 0.096), "shell", 0.011, 0.86),
            *(box(add(ankle, (0, -0.012, s * 0.034)), (0.06, 0.082, 0.014), "graphite", 0.006) for s in (-1, 1)),
            through(ankle, -0.045, 0.045, 0.017, "terracotta", 16, 0.003),
        ])  # fmt: skip
    return out


def recover():
    """Pushed from the left he leans, bends his knees and steps forward; pushed from the right he steps back."""
    c = Clip(9.6, True)
    first, second = 1.3, 6.1
    pushed = c.keys((0, 0), (first, 0), (first + 0.3, 1), (second, 1), (second + 0.3, 0), (c.seconds, 0), soft=0.05)
    lean = -20 * c.lag(pushed, 0.62, 0.42) + 0.5 * c.wave(3)  # away from the push, a little too far back, upright
    hips = -0.065 + 0.13 * c.keys((0, 0), (first + 0.05, 0), (first + 0.95, 1), (second + 0.05, 1), (second + 0.95, 0), (c.seconds, 0), soft=0.08)
    hips = hips + 0.6 * c.lag(hips, 1.1, 0.5) + 0.004 * c.wave(5, 0.2)
    dips = [(t0 + t, v) for t0 in (first, second) for t, v in ((0.1, 0), (0.5, 1), (0.8, 0.8), (1.6, 0))]
    drop = 0.045 + 0.035 * c.keys((0, 0), *dips, (c.seconds, 0), soft=0.07) + 0.003 * c.wave(4)
    # The far foot steps between 0.13 behind and 0.13 in front of the near one.
    on, off = first + 0.35, second + 0.35
    step = -0.13 + 0.26 * c.keys((0, 0), (on, 0), (on + 0.45, 1), (off, 1), (off + 0.45, 0), (c.seconds, 0), soft=0.03)
    lift = c.keys((0, 0), (on, 0), (on + 0.22, 1), (on + 0.45, 0), (off, 0), (off + 0.22, 1), (off + 0.45, 0), (c.seconds, 0), soft=0.03)
    curves = {("torso", "location"): place(c, x=hips, y=-drop), ("torso", "rotation_quaternion"): spin(c, z=-lean)}
    for side, x, y in (("l", 0 * step, 0 * lift), ("r", step, 0.055 * lift)):
        out, down = x - hips, HIP[1] - drop - (ANKLE_Y + y)
        d = np.hypot(out, down)
        assert d.max() < THIGH + SHIN - 0.002, "a leg is too short"
        thigh = np.degrees(np.arctan2(out, down) + np.arccos((THIGH**2 + d**2 - SHIN**2) / (2 * THIGH * d)))
        knee = np.degrees(np.arccos((THIGH**2 + SHIN**2 - d**2) / (2 * THIGH * SHIN))) - 180
        curves["thigh_" + side, "rotation_quaternion"] = spin(c, z=thigh + lean)
        curves["shin_" + side, "rotation_quaternion"] = spin(c, z=knee)
        curves["foot_" + side, "rotation_quaternion"] = spin(c, z=-thigh - knee)
    chest = hips + CHEST * np.sin(np.radians(lean))
    for name, s, t in (("ram_left", 1, first), ("ram_right", -1, second)):
        reach = c.keys((0, 0), (t - 0.55, 0), (t + 0.22, 1), (t + 0.38, 1), (t + 1.25, 0), (c.seconds, 0), soft=0.05)
        gap = s * chest - CHEST_X - PAD_HALF + PAD_X  # from the waiting pad to his chest
        stroke = c.soften(np.minimum(0.42 * reach, gap), 0.02)  # never into him
        assert stroke.max() < ROD_END - SLEEVE - 0.02, "the rod leaves its sleeve"
        curves[name, "location"] = place(c, x=s * stroke)
    return c, curves


# --- block push: a planar pusher under a gantry -------------------------------------------------------

TOP, BEAM_Y = 0.12, 0.56  # table top, gantry beam
BLOCK, BLOCK_Y, BALL = 0.17, 0.10, 0.042
LINE = 12.0  # degrees between the pushing line and the beam
FAR = 0.40  # the block goes from -FAR to FAR along that line
PUSH = {
    "root": (None, (0.0, 0.0, 0.0)),
    "bridge": ("root", (0.0, TOP, 0.0)),
    "carriage": ("bridge", (0.0, BEAM_Y, 0.0)),
    "block": ("root", (0.0, TOP + BLOCK_Y / 2, 0.0)),
    "goal": ("root", (0.0, TOP, 0.0)),
    "wall": ("root", (0.0, TOP, 0.0)),
}
GAP = 0.31


def push_parts():
    table = [box((0, TOP - 0.025, 0), (1.80, 0.05, 1.10), "shell", 0.014), box((0, TOP - 0.062, 0), (1.70, 0.03, 1.0), "graphite", 0.006)]
    table += [box((x, 0.025, z), (0.10, 0.05, 0.10), "rubber", 0.012) for x in (-0.76, 0.76) for z in (-0.42, 0.42)]
    for s in (-1, 1):
        table.append(box((s * 0.82, TOP + 0.014, 0), (0.05, 0.028, 1.04), "graphite", 0.007))
        table += [box((s * 0.82, TOP + 0.022, z), (0.066, 0.044, 0.03), "terracotta", 0.008) for z in (-0.52, 0.52)]
    bridge = [box((0, BEAM_Y, 0), (1.60, 0.055, 0.055), "graphite", 0.008), box((0, BEAM_Y, 0.029), (1.46, 0.012, 0.008), "shell", 0.002)]
    for s in (-1, 1):
        bridge += [
            box((s * 0.82, TOP + 0.055, 0), (0.09, 0.06, 0.17), "shell", 0.016),
            box((s * 0.82, (TOP + BEAM_Y) / 2 + 0.03, 0), (0.05, BEAM_Y - TOP - 0.03, 0.07), "shell", 0.013),
            box((s * 0.82, BEAM_Y, 0), (0.08, 0.09, 0.09), "graphite", 0.012),
            across((s * 0.82, BEAM_Y, 0), 0.047, 0.026, "terracotta", 20, 0.004),
        ]
    foot = (0.0, TOP + BALL + 0.006, 0.0)
    carriage = [
        box((0, BEAM_Y, 0), (0.15, 0.11, 0.12), "shell", 0.022),
        rod((0, BEAM_Y - 0.05, 0), (0, BEAM_Y - 0.085, 0), 0.036, "graphite", n=24, bevel=0.005),
        rod((0, BEAM_Y - 0.075, 0), (0, BEAM_Y - 0.09, 0), 0.041, "terracotta", n=24, bevel=0.004),
        rod((0, BEAM_Y - 0.08, 0), add(foot, (0, 0.03, 0)), 0.0155, "graphite", n=16, bevel=0.003),
        ball(foot, BALL, "rubber", 24, 13),
    ]
    block = [box((0, TOP + BLOCK_Y / 2 + 0.001, 0), (BLOCK, BLOCK_Y, BLOCK), "terracotta", 0.012)]
    half, w = BLOCK / 2 + 0.028, 0.014  # a frame, so it stays visible round the block that stands on it
    goal = [box((s * half, TOP + 0.002, 0), (w, 0.004, 2 * half + w), "eyes") for s in (-1, 1)]
    goal += [box((0, TOP + 0.002, s * half), (2 * half - w, 0.004, w), "eyes") for s in (-1, 1)]
    deep = 0.5 - GAP / 2
    wall = []
    for s in (-1, 1):
        z = s * (GAP / 2 + deep / 2)
        wall += [box((0, TOP + 0.05, z), (0.055, 0.10, deep), "graphite", 0.008), box((0, TOP + 0.103, z), (0.061, 0.012, deep + 0.004), "shell", 0.004)]
    lamp = [lathe([(0.013, -0.004), (0.013, 0.002), (0.009, 0.006), (0, 0.008)], (0.045, BEAM_Y + 0.022, 0.06), (0, 0, 1), 16, "chest_light")]
    return {"root": ("table_mesh", table), "bridge": ("bridge_mesh", bridge), "carriage": ("carriage_mesh", carriage), "block": ("block_mesh", block),
            "goal": ("goal_mesh", goal), "wall": ("wall_mesh", wall), "light": ("status_light", lamp)}  # fmt: skip


def push():
    """Pushes the block onto the goal; the goal moves to the other side, the pusher goes round and pushes it back.
    The second half is the first one turned by 180 degrees. With the wall shown, the line runs through its gap."""
    c = Clip(9.6, True)
    half, touch = c.seconds / 2, BLOCK / 2 + BALL
    n = round(half * fb.FPS)

    def twice(stops, sign=-1):
        return [*stops[:-1], *((t + half, sign * v) for t, v in stops)]

    behind = -FAR - touch
    along = c.keys(*twice([(0, behind - 0.05), (0.35, behind), (0.5, behind), (2.85, FAR - touch), (3.0, FAR - touch), (3.35, FAR - touch - 0.06), (3.65, FAR - touch - 0.05), (4.5, FAR + touch + 0.05), (half, FAR + touch + 0.05)]), soft=0.045)
    aside = c.keys(*twice([(0, 0), (3.05, 0), (3.75, 0.215), (3.95, 0.215), (4.65, 0), (half, 0)]), soft=0.06)
    block = np.maximum(along[: n + 1] + touch, -FAR)
    block = np.minimum(np.maximum.accumulate(block), FAR)  # the ball never pulls
    block = np.concatenate([block, -block[1:]])
    block[-1] = block[0]
    goal = c.keys(*twice([(0, FAR), (3.35, FAR), (4.3, -FAR), (half, -FAR)]), soft=0.06)
    veer = 2.5 * c.keys(*twice([(0, 0), (0.5, 0), (1.2, 1), (2.1, -1), (2.85, 0), (half, 0)], 1), soft=0.08)  # sliding is never quite straight
    u = np.radians(LINE)

    def on_line(a, b=0.0):
        return a * cos(u) + b * sin(u), -a * sin(u) + b * cos(u)  # x, z

    x, z = on_line(along, aside)
    bx, bz = on_line(block)
    gx, gz = on_line(goal)
    return c, {
        ("bridge", "location"): place(c, z=z),
        ("carriage", "location"): place(c, x=x),
        ("block", "location"): place(c, x=bx, z=bz),
        ("block", "rotation_quaternion"): spin(c, y=LINE + veer),
        ("goal", "location"): place(c, x=gx, z=gz),
        ("goal", "rotation_quaternion"): spin(c, y=LINE),
    }


# --- gantry pick and place: the planar gripper of pick_place ---------------------------------------------

SIZE = 1.9  # drawn size over task size, for all but the travel
CRATE = 0.06 * SIZE
GRIP_LOW, GRIP_HIGH = 0.045 * SIZE, 0.33  # finger centres above the table
OPEN = 0.0665  # how far each finger moves in to touch the box
SIDE_X = 0.52
RAIL_Z = -0.09  # the beam runs behind the lifting rod
GANTRY = {
    "root": (None, (0.0, 0.0, 0.0)),
    "carriage": ("root", (0.0, TOP + BEAM_Y, 0.0)),
    "gripper": ("carriage", (0.0, TOP + GRIP_LOW, 0.0)),
    "finger_l": ("gripper", (-0.075 * SIZE, TOP + GRIP_LOW, 0.0)),
    "finger_r": ("gripper", (0.075 * SIZE, TOP + GRIP_LOW, 0.0)),
    "box": ("root", (0.0, TOP + CRATE / 2, 0.0)),
    "pad_left": ("root", (-SIDE_X, TOP, 0.0)),
    "pad_right": ("root", (SIDE_X, TOP, 0.0)),
}


def gantry_parts():
    beam = TOP + BEAM_Y
    table = [box((0, TOP - 0.025, 0), (1.90, 0.05, 0.66), "shell", 0.014), box((0, TOP - 0.062, 0), (1.80, 0.03, 0.56), "graphite", 0.006)]
    table += [box((x, 0.025, z), (0.10, 0.05, 0.10), "rubber", 0.012) for x in (-0.80, 0.80) for z in (-0.21, 0.21)]
    table += [box((0, beam, RAIL_Z), (1.66, 0.06, 0.05), "graphite", 0.008), box((0, beam + 0.033, RAIL_Z), (1.52, 0.01, 0.018), "shell", 0.002)]
    for s in (-1, 1):
        table += [
            box((s * 0.85, TOP + 0.012, RAIL_Z), (0.12, 0.024, 0.17), "graphite", 0.008),
            box((s * 0.85, (TOP + beam) / 2, RAIL_Z), (0.05, beam - TOP - 0.02, 0.07), "shell", 0.013),
            box((s * 0.85, beam, RAIL_Z), (0.08, 0.09, 0.09), "graphite", 0.012),
            across((s * 0.85, beam, RAIL_Z), 0.047, 0.026, "terracotta", 20, 0.004),
        ]
    tall = 0.10 * SIZE
    wall = [box((0, TOP + tall / 2 - 0.006, 0), (0.038, tall - 0.012, 0.52), "graphite", 0.006), box((0, TOP + tall - 0.006, 0), (0.044, 0.012, 0.524), "shell", 0.004)]
    carriage = [
        box((0, beam, -0.002), (0.16, 0.12, 0.11), "shell", 0.022),
        box((0, beam + 0.058, RAIL_Z + 0.01), (0.13, 0.03, 0.11), "graphite", 0.008),
        *(rod((0, beam + s * 0.055, 0), (0, beam + s * 0.075, 0), 0.036, "terracotta", n=24, bevel=0.004) for s in (-1, 1)),
    ]
    y = TOP + GRIP_LOW
    palm = y + 0.05 * SIZE
    gripper = [
        rod((0, palm, 0), (0, beam + 0.12, 0), 0.0165, "graphite", n=16, bevel=0.004),
        rod((0, palm + 0.01, 0), (0, palm + 0.04, 0), 0.032, "graphite", n=24, bevel=0.005),
        box((0, palm, 0), (0.36, 0.036, 0.075), "shell", 0.011),
        box((0, palm - 0.001, 0.036), (0.25, 0.012, 0.008), "graphite", 0.002),
    ]
    fingers = {}
    for name, s in (("finger_l", -1), ("finger_r", 1)):
        x, thick = s * 0.075 * SIZE, 0.02 * SIZE
        fingers[name] = (f"{name}_mesh", [
            box((x, y, 0), (thick, 0.076 * 2, 0.06 * SIZE), "graphite", 0.008),
            box((x, palm - 0.012, 0), (0.05, 0.034, 0.09), "terracotta", 0.008),
            box((x - s * (thick / 2 - 0.003), y - 0.028, 0), (0.0065, 0.08, 0.09), "rubber", 0.001),
        ])  # fmt: skip
    crate = [box((0, TOP + CRATE / 2 + 0.001, 0), (CRATE,) * 3, "terracotta", 0.011)]

    def pad(x):
        """A frame, as in the block push: it stays visible round the box that stands on it."""
        wide, deep, w = 0.045 * SIZE, 0.105 * SIZE, 0.014
        sides = [box((x + s * wide, TOP + 0.002, 0), (w, 0.004, 2 * deep + w), "eyes") for s in (-1, 1)]
        return sides + [box((x, TOP + 0.002, s * deep), (2 * wide - w, 0.004, w), "eyes") for s in (-1, 1)]

    lamp = [lathe([(0.013, -0.004), (0.013, 0.002), (0.009, 0.006), (0, 0.008)], (0.048, beam + 0.024, 0.053), (0, 0, 1), 16, "chest_light")]
    return {"root": ("table_mesh", table), "root:wall": ("wall_mesh", wall), "carriage": ("carriage_mesh", carriage), "gripper": ("gripper_mesh", gripper), **fingers,
            "box": ("box_mesh", crate), "pad_left": ("pad_left_mesh", pad(-SIDE_X)), "pad_right": ("pad_right_mesh", pad(SIDE_X)), "light": ("status_light", lamp)}  # fmt: skip


def gantry():
    """Lifts the box over the wall onto the pad and lets go. A new pad lights up on the other side, and it goes back."""
    c = Clip(9.6, True)
    half = c.seconds / 2

    def twice(stops, sign=1):
        return [*stops[:-1], *((t + half, sign * v) for t, v in stops)]

    x = c.keys(*twice([(0, -SIDE_X), (1.7, -SIDE_X), (3.0, SIDE_X), (half, SIDE_X)], -1), soft=0.06)
    high, low = GRIP_HIGH, GRIP_LOW
    y = c.keys(*twice([(0, high), (0.15, high + 0.005), (0.95, low), (1.3, low), (2.0, high + 0.02), (2.7, high + 0.02), (3.5, low), (3.85, low), (4.65, high), (half, high)]), soft=0.04)
    shut = c.keys(*twice([(0, 0), (0.9, 0), (1.2, 1), (3.6, 1), (3.9, 0), (half, 0)]), soft=0.025)
    held = np.zeros_like(c.t)
    where = np.where(c.t < 1.25, -SIDE_X, np.where(c.t < half + 1.25, SIDE_X, -SIDE_X))
    for a, b in ((1.25, 3.55), (half + 1.25, half + 3.55)):
        now = (c.t >= a) & (c.t <= b)
        held[now], where[now] = np.maximum(y[now] - low, 0), x[now]

    def lit(*stops):
        return np.maximum(c.keys(*stops, soft=0.03), 1e-3)

    right = lit((0, 1), (4.1, 1), (4.4, 0), (half + 4.35, 0), (half + 4.7, 1), (c.seconds, 1))
    left = late(c, right, half)
    return c, {
        ("carriage", "location"): place(c, x=x),
        ("gripper", "location"): place(c, y=y - low),
        ("finger_l", "location"): place(c, x=OPEN * shut),
        ("finger_r", "location"): place(c, x=-OPEN * shut),
        ("box", "location"): place(c, x=where, y=held),
        ("pad_left", "scale"): place(c, left, left, left),
        ("pad_right", "scale"): place(c, right, right, right),
    }


# --- foreman's clipboard: a prop for his claw and a clip for the bones of web/mascot/foreman.glb --------------

GRIP = (fb.WRIST[0], fb.WRIST[1] - 0.15, 0.0)
CLIPBOARD = {**fb.BONES, "clipboard": ("arm_hand", GRIP)}


def clipboard_parts():
    """Held by its bottom edge: the board runs on from the fingertips and its paper faces -x."""
    def at(across, down, out):
        return add(GRIP, (-out, -down, across))

    def slab(across, down, out, wide, tall, thick, material, bevel=0.0):
        return box(at(across, down, out), (thick, tall, wide), material, bevel)

    board = [
        slab(0, 0.17, 0, 0.27, 0.36, 0.014, "terracotta", 0.005),
        slab(0, 0.165, 0.0095, 0.236, 0.31, 0.006, "shell", 0.001),
        slab(0, 0.33, 0.010, 0.12, 0.04, 0.026, "graphite", 0.006),
    ]
    for k, w in enumerate((0.13, 0.17, 0.15, 0.17, 0.10)):
        board.append(slab(0.073 - w / 2, 0.275 - 0.05 * k, 0.0132, w, 0.012, 0.002, "graphite"))
        board.append(slab(0.093, 0.275 - 0.05 * k, 0.0132, 0.02, 0.02, 0.002, "terracotta"))
    return {"clipboard": ("clipboard_mesh", board)}


def inspect():
    """Reads the clipboard, looks up, follows the cart with his eyes, nods, reads on. In step with `balance`."""
    c = Clip(9.6, True)
    reads = c.keys((0, 1), (0.9, 1), (1.6, 0), (5.7, 0), (6.4, 1), (9.6, 1), soft=0.07)
    looks = 1 - reads
    cart = cart_path(c)
    lines = c.keys((0, -1), (0.75, 1), (1.6, 0), (6.4, 0), (6.7, -1), (7.5, 1), (7.75, -1), (8.55, 1), (8.8, -1), (9.6, -1))
    nod = c.keys((0, 0), (4.55, 0), (4.75, 1), (4.98, -0.25), (5.2, 0.8), (5.5, 0), (9.6, 0), soft=0.03)
    tap = c.keys((0, 0), (8.7, 0), (8.85, 1), (9.02, -0.2), (9.2, 0), (9.6, 0), soft=0.03)
    c["head.yaw"] = 20 * reads + looks * (33 + 16 * cart)
    c["head.pitch"] = 13 * reads + 3 * looks + 8 * nod
    c["head.roll"] = -3 * reads + 1.5 * looks
    c["eyes.yaw"] = 3 * reads + 2.6 * lines * reads + looks * (4 + 8 * cart)
    c["root.yaw"] = 8 + 9 * looks
    c["body.pitch"] = 2.5 * reads + 0.8 * c.wave(3) + 2 * nod
    c["body.roll"] = -1.5 * looks
    c["body.stretch"] = 0.007 * c.wave(3, 0.1) - 0.012 * nod
    c["root.z"] = 0.012 * c.wave(2, 0.1)
    c["hat.roll"] = 1.5 * c.wave(2)
    # The page faces up between him and the viewer; he lowers it to look at the cart.
    c["arm_shoulder.pitch"] = -52 * reads - 36 * looks + 1.2 * c.wave(3, -0.2) - 4 * tap
    c["arm_shoulder.roll"] = 35 * reads + 24 * looks
    c["arm_elbow.pitch"] = -20 * reads - 30 * looks - 3 * tap
    c["arm_hand.pitch"] = -60 + 3 * tap
    c["arm_hand.twist"] = -78 * reads - 70 * looks
    c["claw"] = -9
    c["lids"] = c.blink(1.5, 3.4, 5.75, 8.65)
    return c


def clipboard_curves():
    c = inspect()
    return c, fb.bone_curves(c.follow_through())


def mend_turns(path):
    """Blender's exporter writes every turn with w >= 0 and spoils the tangents there, so a wheel that turns past 180
    degrees would snap back. Give such keys the sign of the key before them, and that track new tangents."""
    data = bytearray(path.read_bytes())
    size = struct.unpack_from("<I", data, 12)[0]
    gltf = json.loads(data[20 : 20 + size])
    for animation in gltf["animations"]:
        for channel in animation["channels"]:
            sampler = animation["samplers"][channel["sampler"]]
            if channel["target"]["path"] != "rotation" or sampler["interpolation"] != "CUBICSPLINE":
                continue
            accessor = gltf["accessors"][sampler["output"]]
            start = 28 + size + gltf["bufferViews"][accessor["bufferView"]].get("byteOffset", 0) + accessor.get("byteOffset", 0)
            rows = np.frombuffer(data, "<f4", accessor["count"] * 4, start).reshape(-1, 4)  # a view: writes go to data
            keys, flipped = rows[1::3], False  # in-tangent, value, out-tangent
            for before, key in zip(keys, keys[1:]):
                if before @ key < 0:
                    key *= -1
                    flipped = True
            if flipped:  # every clip here loops, so the slope at either end looks across the seam
                view = gltf["bufferViews"][gltf["accessors"][sampler["input"]]["bufferView"]]
                at = np.frombuffer(data, "<f4", len(keys), 28 + size + view.get("byteOffset", 0) + gltf["accessors"][sampler["input"]].get("byteOffset", 0))
                times = np.concatenate([[at[-2] - at[-1]], at, [at[-1] + at[1]]])
                rows[0::3] = rows[2::3] = np.gradient(np.concatenate([keys[-2:-1], keys, keys[1:2]]), times, axis=0)[1:-1]
    path.write_bytes(data)


# --- files ----------------------------------------------------------------------------------------


def build(name, bones, meshes, clips, lamp="root"):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.scene.render.fps = fb.FPS
    fb.build_materials()
    armature = fb.build_rig(f"{name}_rig", bones)
    for bone, (mesh, parts) in meshes().items():  # "root:wall" is a second mesh on root
        assemble(mesh, parts, armature, {"light": lamp}.get(bone, bone.split(":")[0]))
    for bone in armature.pose.bones:
        bone.rotation_mode = "QUATERNION"
    for clip, make in clips.items():
        c, curves = make()
        fb.bake(armature, clip, curves, c.loop)
    fb.export(armature, OUT / f"{name}.glb")
    mend_turns(OUT / f"{name}.glb")


def main():
    OUT.mkdir(exist_ok=True)
    build("cartpole", CARTPOLE, cartpole_parts, {"balance": balance}, "cart")
    build("arm", ARM, arm_parts, {"pick_place": pick_place, "reach": reach})
    build("insert", INSERT, insert_parts, {"insert": insert})
    build("biped", BIPED, biped_parts, {"recover": recover}, "torso")
    build("push", PUSH, push_parts, {"push": push}, "carriage")
    build("swingup", cart_bones(SWING_RAIL_Y), swingup_parts, {"swingup": swingup}, "cart")
    build("acrobot", ACROBOT, acrobot_parts, {"acrobot": acrobot})
    build("gantry", GANTRY, gantry_parts, {"gantry": gantry}, "carriage")
    build("clipboard", CLIPBOARD, clipboard_parts, {"inspect": clipboard_curves})


if __name__ == "__main__":
    main()
