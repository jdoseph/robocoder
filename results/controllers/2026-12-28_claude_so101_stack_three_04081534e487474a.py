"""Stack three cubes with the SO-101: own FK/IK plus closed-loop placement on cube positions."""
import math

import numpy as np

DT = 0.02


def _rpy(r, p, y):
    cr, sr, cp, sp, cy, sy = math.cos(r), math.sin(r), math.cos(p), math.sin(p), math.cos(y), math.sin(y)
    return np.array([[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
                     [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
                     [-sp, cp * sr, cp * cr]])


# SO-101 chain (so101_new_calib): joint origin translation and rotation; every axis is local z.
CHAIN = [
    (np.array([0.0388353, 0.0, 0.0624]), _rpy(3.14159265, 0.0, -3.14159265)),
    (np.array([-0.0303992, -0.0182778, -0.0542]), _rpy(-1.57079633, -1.57079633, 0.0)),
    (np.array([-0.11257, -0.028, 0.0]), _rpy(0.0, 0.0, 1.57079633)),
    (np.array([-0.1349, 0.0052, 0.0]), _rpy(0.0, 0.0, -1.57079633)),
    (np.array([0.0, -0.0611, 0.0181]), _rpy(1.57079633, 0.0486795, 3.14159265)),
]
LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])
SCALE = 200.0 / (HI - LO)  # normalized units per radian

EE_LOCAL = np.array([-0.0079, -0.000218, -0.098127])   # tip of the fixed jaw
GRASP_LOCAL = np.array([0.0076, -0.000218, -0.0900])   # where a held cube centre sits


def fk(q, local):
    """Position of a gripper-frame point, gripper rotation, joint origins and joint axes."""
    R = np.eye(3)
    p = np.zeros(3)
    origins, axes = [], []
    for i in range(5):
        t, R0 = CHAIN[i]
        p = p + R @ t
        R = R @ R0
        origins.append(p)
        axes.append(R[:, 2].copy())
        c, s = math.cos(q[i]), math.sin(q[i])
        R = R @ np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    return p + R @ local, R, origins, axes


def _cross(a, b):
    return np.array([a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]])


def frame_targets(P, theta, delta, sign):
    r = math.atan2(P[1], P[0] - 0.0388353)
    tool = np.array([math.sin(theta) * math.cos(r), math.sin(theta) * math.sin(r), -math.cos(theta)])
    x = sign * np.array([-math.sin(r + delta), math.cos(r + delta), 0.0])
    x = x - tool * float(x @ tool)
    return tool, x / np.linalg.norm(x)


def ik(P, theta, delta, sign, seed, iters=40):
    tool, xd = frame_targets(P, theta, delta, sign)
    q = np.clip(np.array(seed, float), LO, HI)
    wt, wx = 0.035, 0.022
    J = np.zeros((9, 5))
    for _ in range(iters):
        p, R, origins, axes = fk(q, GRASP_LOCAL)
        g_tool, g_x = -R[:, 2], R[:, 0]
        e = np.concatenate([P - p, wt * (tool - g_tool), wx * (xd - g_x)])
        for i in range(5):
            J[:3, i] = _cross(axes[i], p - origins[i])
            J[3:6, i] = wt * _cross(axes[i], g_tool)
            J[6:, i] = wx * _cross(axes[i], g_x)
        dq = np.linalg.solve(J.T @ J + 2e-6 * np.eye(5), J.T @ e)
        n = float(np.max(np.abs(dq)))
        if n > 0.3:
            dq *= 0.3 / n
        q = np.clip(q + dq, LO, HI)
        if n < 1e-4:
            break
    p, R, _, _ = fk(q, GRASP_LOCAL)
    pos_err = float(np.linalg.norm(P - p))
    ang_err = math.acos(max(-1.0, min(1.0, float(-R[:, 2] @ tool))))
    x_err = math.acos(max(-1.0, min(1.0, float(R[:, 0] @ xd))))
    return q, pos_err, ang_err, x_err


def cube_yaw(quat):
    w, x, y, z = quat
    R = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
                  [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
                  [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]])
    i = int(np.argmin(np.abs(R[2, :])))
    return math.atan2(R[1, i], R[0, i])


class Robot:
    def __init__(self, obs):
        self.obs = obs
        self.q_ref = self.q()
        self.integ = np.zeros(5)
        self.grip = float(obs["q"][5])
        self.bias = np.zeros(3)  # measured ee minus model ee

    def q(self):
        return np.array(self.obs["q_rad"][:5], float)

    def action(self):
        """Command for the current joint reference and gripper value, kept inside the envelope."""
        q = self.q()
        qn = np.array(self.obs["q"], float)
        self.integ = np.clip(self.integ + 0.04 * (self.q_ref - q), -0.07, 0.07)
        ee_model = fk(q, EE_LOCAL)[0]
        self.bias += 0.05 * (np.array(self.obs["ee"], float) - ee_model - self.bias)
        out = qn[:5] + (self.q_ref + self.integ - q) * SCALE
        out = np.clip(out, qn[:5] - 11.0, qn[:5] + 11.0)
        out = np.clip(out, -100.0, 100.0)
        g = min(max(self.grip, qn[5] - 11.0), qn[5] + 11.0)
        g = min(max(g, 0.0), 100.0)
        return [float(v) for v in out] + [float(g)]


def script(rb):
    """Generator: each yield hands out one action; rb.obs is refreshed before resumption."""

    def pos(name):
        return np.array(rb.obs[name], float)

    def hold(duration):
        for _ in range(int(duration / DT)):
            yield rb.action()

    def joint_move(q_goal, speed=1.6):
        q0 = rb.q_ref.copy()
        T = max(0.5, 1.6 * float(np.max(np.abs(q_goal - q0))) / speed)
        n = int(T / DT)
        for k in range(1, n + 1):
            s = k / n
            s = s * s * s * (10 - 15 * s + 6 * s * s)
            rb.q_ref = q0 + (q_goal - q0) * s
            yield rb.action()

    def solve(P, pose, iters=6):
        theta, delta, sign = pose
        return ik(P - rb.bias, theta, delta, sign, rb.q_ref, iters)[0]

    def line(P0, P1, pose, speed):
        n = max(2, int(float(np.linalg.norm(P1 - P0)) / speed / DT))
        for k in range(1, n + 1):
            rb.q_ref = solve(P0 + (P1 - P0) * (k / n), pose)
            yield rb.action()

    def choose_pose(src, dst, level_z, hover_z):
        """Pick tool tilt, yaw offset and jaw side; identical at pick and place keeps the cube level."""
        c = pos(src)
        r = math.atan2(c[1], c[0] - 0.0388353)
        delta = (cube_yaw(rb.obs[src + "_quat"]) - (r + math.pi / 2) + math.pi / 4) % (math.pi / 2) - math.pi / 4
        d = pos(dst)
        points = [np.array([d[0], d[1], level_z]), np.array([d[0], d[1], hover_z]),
                  np.array([c[0], c[1], c[2]]), np.array([c[0], c[1], 0.055])]
        best = None
        for sign in (1.0, -1.0):
            seed0 = np.array([0.0, 0.0, 0.0, 1.4, sign * 1.57])
            for deg in (0, 6, 12, 18, 24, 30, 36, 44):
                theta = math.radians(deg)
                bad, roll = 0.0, 0.0
                for P in points:
                    seed = seed0.copy()
                    seed[0] = -math.atan2(P[1], P[0] - 0.0388353)
                    q, pe, ae, xe = ik(P, theta, delta, sign, seed, 25)
                    bad += max(0.0, pe - 0.0025) * 100 + max(0.0, ae - 0.12) + max(0.0, xe - 0.2)
                    roll = max(roll, abs(q[4]))
                score = bad * 100 + deg * 0.02 + max(0.0, roll - 2.3) * 5 + roll * 0.05
                if best is None or score < best[0]:
                    best = (score, theta, delta, sign)
                yield rb.action()  # spread the planning over control steps
                if bad == 0.0:
                    break
        return best[1], best[2], best[3]

    def pick(name, dst, level, hover_z):
        pose = yield from choose_pose(name, dst, 0.0125 + 0.025 * level, hover_z)
        c = pos(name)
        above = np.array([c[0], c[1], max(0.065, c[2] + 0.05)])
        seed = rb.q_ref.copy()
        seed[0] = -math.atan2(above[1], above[0] - 0.0388353)
        seed[1:4] = (0.0, 0.0, 1.4)
        seed[4] = pose[2] * 1.57
        q_goal = ik(above - rb.bias, pose[0], pose[1], pose[2], seed, 60)[0]
        rb.grip = 48.0
        yield from joint_move(q_goal)
        yield from hold(0.25)
        c = pos(name)
        above = np.array([c[0], c[1], above[2]])
        low = np.array([c[0], c[1], c[2] - 0.001])
        yield from line(above, np.array([c[0], c[1], c[2] + 0.025]), pose, 0.08)
        yield from line(np.array([c[0], c[1], c[2] + 0.025]), low, pose, 0.045)
        yield from hold(0.25)
        # close until the jaw stops
        history = []
        for k in range(70):
            g = float(rb.obs["q"][5])
            history.append(g)
            rb.grip = g - 9.0
            if k > 15 and history[-10] - g < 0.8:
                break
            yield rb.action()
        rb.grip = max(0.0, float(rb.obs["q"][5]) - 9.0)
        yield from hold(0.2)
        top = np.array([low[0], low[1], hover_z])
        yield from line(low, top, pose, 0.07)
        yield from hold(0.15)
        return pose

    def place(name, under, pose, hover_z):
        d = pos(under)
        above = np.array([d[0], d[1], hover_z])
        theta, delta, sign = pose
        q_goal = ik(above - rb.bias, theta, delta, sign, rb.q_ref, 60)[0]
        yield from joint_move(q_goal, speed=1.2)  # slower while carrying
        # start the correction at hover height so the first servo step does not jump
        offset = np.array([0.0, 0.0, hover_z - (pos(under)[2] + 0.041)])

        def correct(target, gain):
            err = target - pos(name)
            offset[:] = np.clip(offset + gain * err, -0.03, 0.03)
            return err

        # align above the supporting cube
        good = 0
        for _ in range(110):
            d = pos(under)
            target = np.array([d[0], d[1], d[2] + 0.025 + 0.016])
            err = correct(target, 0.06)
            rb.q_ref = solve(target + offset, pose)
            good = good + 1 if np.linalg.norm(err) < 0.0025 else 0
            yield rb.action()
            if good > 8:
                break
        # lower until the cube rests on the one below
        z = pos(under)[2] + 0.025 + 0.016
        key = "cube_bc_contact" if under == "cube_c" else "cube_ab_contact"
        touched = 0
        for _ in range(160):
            d = pos(under)
            z = max(z - 0.018 * DT, d[2] + 0.025 - 0.003)
            target = np.array([d[0], d[1], z])
            correct(target, 0.05)
            rb.q_ref = solve(target + offset, pose)
            yield rb.action()
            resting = rb.obs[key] > 0 and pos(name)[2] - pos(under)[2] < 0.0262
            touched = touched + 1 if resting else 0
            if touched >= 4:
                break
        yield from hold(0.25)
        # open gently, back the fixed jaw off, then go straight up
        g0 = float(rb.obs["q"][5])
        for k in range(1, 41):
            rb.grip = g0 + 24.0 * k / 40
            yield rb.action()
        yield from hold(0.15)
        p, R, _, _ = fk(rb.q_ref, GRASP_LOCAL)
        p = p + rb.bias
        away = p - R[:, 0] * 0.005
        yield from line(p, away, pose, 0.02)
        # retreat high enough that the next transit clears the tower
        up = np.array([away[0], away[1], 0.085 if under == "cube_c" else 0.094])
        yield from line(away, up, pose, 0.05)

    def stacked(top, bottom):
        a, b = pos(top), pos(bottom)
        return abs(a[2] - b[2] - 0.025) < 0.004 and math.hypot(a[0] - b[0], a[1] - b[1]) < 0.012

    for name, under, level, hover_z in (("cube_b", "cube_c", 1, 0.069), ("cube_a", "cube_b", 2, 0.091)):
        for attempt in range(3):
            pose = yield from pick(name, under, level, hover_z)
            if pos(name)[2] > 0.042:
                yield from place(name, under, pose, hover_z)
                yield from hold(0.4)
                if stacked(name, under):
                    break
            else:
                rb.grip = 48.0
                yield from hold(0.3)
            print("retry", name, attempt, pos(name), pos(under), "bias", rb.bias)
    while True:
        yield rb.action()


_state = {}


def reset(seed: int) -> None:
    _state.clear()


def control(obs: dict, t: float) -> list[float]:
    if "rb" not in _state:
        _state["rb"] = Robot(obs)
        _state["gen"] = script(_state["rb"])
    _state["rb"].obs = obs
    return next(_state["gen"])
