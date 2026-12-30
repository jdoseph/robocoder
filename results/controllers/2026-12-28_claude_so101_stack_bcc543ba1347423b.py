"""SO-101 cube stacking: own FK/IK (from the public SO-101 description) + feedback state machine."""
import math
import numpy as np


def _rpy(r, p, y):
    cr, sr, cp, sp, cy, sy = math.cos(r), math.sin(r), math.cos(p), math.sin(p), math.cos(y), math.sin(y)
    return np.array([[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
                     [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
                     [-sp, cp * sr, cp * cr]])


_CHAIN = [(np.array(p), _rpy(*r)) for p, r in [
    ((0.0388353, 0.0, 0.0624), (math.pi, 0.0, -math.pi)),
    ((-0.0303992, -0.0182778, -0.0542), (-math.pi / 2, -math.pi / 2, 0.0)),
    ((-0.11257, -0.028, 0.0), (0.0, 0.0, math.pi / 2)),
    ((-0.1349, 0.0052, 0.0), (0.0, 0.0, -math.pi / 2)),
    ((0.0, -0.0611, 0.0181), (math.pi / 2, 0.0486795, math.pi)),
]]
_LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
_HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])
_MID, _HALF = (_LO + _HI) / 2, (_HI - _LO) / 2
_SITE = np.array([-0.0079, -0.000218, -0.0981274])   # fixed jaw tip in gripper frame
_DOWN = np.array([0.0, 0.0, -1.0])
DT = 0.02


def _fk(q):
    p = np.zeros(3)
    R = np.eye(3)
    for (tp, tR), a in zip(_CHAIN, q):
        p = p + R @ tp
        c, s = math.cos(a), math.sin(a)
        R = R @ tR @ np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    return p, R


def _to_norm(q):
    return (q - _MID) / _HALF * 100.0


def _residual(q, target, psi, off, depth):
    p, R = _fk(q)
    g = p + R @ (_SITE + np.array([off, 0.0, depth]))
    close = np.array([math.cos(psi), math.sin(psi), 0.0])
    return np.concatenate([g - target, 0.06 * (-R[:, 2] - _DOWN), 0.04 * (R[:, 0] - close)])


def _ik(q0, target, psi, off, depth, iters):
    q = np.clip(q0, _LO, _HI)
    lam = 1e-5
    for _ in range(iters):
        r = _residual(q, target, psi, off, depth)
        J = np.empty((9, 5))
        for i in range(5):
            d = q.copy()
            d[i] += 1e-5
            J[:, i] = (_residual(d, target, psi, off, depth) - r) / 1e-5
        step = np.linalg.solve(J.T @ J + lam * np.eye(5), -J.T @ r)
        q = np.clip(q + np.clip(step, -0.3, 0.3), _LO, _HI)
    return q, float(np.linalg.norm(_residual(q, target, psi, off, depth)))


def _best_ik(target, psis, off, depth):
    """Search several wrist/yaw branches; return (q, psi)."""
    pan = -math.atan2(target[1], target[0] - 0.0388)
    best = None
    for psi in psis:
        for roll in (-1.5, 0.0, 1.5):
            q0 = np.array([pan, -0.2, 0.3, 1.4, roll])
            q, err = _ik(q0, target, psi, off, depth, 25)
            cost = err + 0.0005 * abs(q[4])
            if best is None or cost < best[0]:
                best = (cost, q, psi)
    return best[1], best[2]


def _yaw(quat):
    """Yaw (mod 90 deg) of a cube resting on any face."""
    w, x, y, z = quat
    R = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
                  [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
                  [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]])
    i = int(np.argmin(np.abs(R[2, :])))      # most horizontal body axis
    return math.atan2(R[1, i], R[0, i])


def _wrap90(a):
    return (a + math.pi / 4) % (math.pi / 2) - math.pi / 4


def _smooth(s):
    s = min(max(s, 0.0), 1.0)
    return s * s * (3 - 2 * s)


class _Ctx:
    def __init__(self):
        self.obs = None
        self.qdes = None          # desired arm joints (rad)
        self.grip = 55.0          # desired gripper (normalized)
        self.integ = np.zeros(5)
        self.bias = np.zeros(3)   # observed ee minus model ee
        self.off = 0.0145
        self.depth = 0.009

    def update(self, obs):
        self.obs = obs
        q = np.array(obs["q_rad"][:5], dtype=float)
        p, R = _fk(q)
        err = np.array(obs["ee"]) - (p + R @ _SITE)
        if np.linalg.norm(err) < 0.04:
            self.bias += 0.05 * (err - self.bias)
        if self.qdes is None:
            self.qdes = q.copy()

    def action(self):
        meas = np.array(self.obs["q"], dtype=float)
        des = _to_norm(self.qdes)
        self.integ = np.clip(self.integ + 0.04 * np.clip(des - meas[:5], -4, 4), -6, 6)
        cmd = np.empty(6)
        cmd[:5] = np.clip(des + self.integ, meas[:5] - 11, meas[:5] + 11)
        cmd[:5] = np.clip(cmd[:5], -100, 100)
        cmd[5] = np.clip(np.clip(self.grip, meas[5] - 11, meas[5] + 11), 0, 100)
        return [float(v) for v in cmd]

    def solve(self, target, psi, iters=3):
        self.qdes, _ = _ik(self.qdes, np.asarray(target) - self.bias, psi, self.off, self.depth, iters)


def _joint_move(c, goal, speed=1.3, min_time=0.6):
    start = c.qdes.copy()
    dur = max(min_time, 1.5 * float(np.max(np.abs(goal - start))) / speed)
    n = int(dur / DT)
    for k in range(1, n + 1):
        c.qdes = start + (goal - start) * _smooth(k / n)
        yield


def _line(c, a, b, psi, dur):
    n = int(dur / DT)
    for k in range(1, n + 1):
        c.solve(a + (b - a) * _smooth(k / n), psi)
        yield


def _wait(c, dur):
    for _ in range(int(dur / DT)):
        yield


def _policy(c):
    # (jaw offset, depth) tried in order if a grasp fails
    tries = [(0.0145, 0.009), (0.0115, 0.010), (0.018, 0.009), (0.013, 0.006), (0.016, 0.007)]
    yield
    for off, depth in tries:
        c.off, c.depth, c.grip = off, depth, 55.0
        a = np.array(c.obs["cube_a"])
        yaw = _yaw(c.obs["cube_a_quat"])
        psis = [yaw + k * math.pi / 2 for k in range(4)]
        hover = np.array([a[0], a[1], 0.07])
        q, psi = _best_ik(hover - c.bias, psis, off, depth)
        yield from _joint_move(c, q)
        yield from _wait(c, 0.2)
        a = np.array(c.obs["cube_a"])
        grasp = np.array([a[0], a[1], 0.0125])
        yield from _line(c, hover, grasp, psi, 1.0)
        # settle and trim residual tracking error
        trim = np.zeros(3)
        for _ in range(20):
            p, R = _fk(np.array(c.obs["q_rad"][:5]))
            actual = p + c.bias + R @ (_SITE + np.array([off, 0.0, depth]))
            trim = np.clip(trim + 0.08 * (grasp - actual), -0.012, 0.012)
            c.solve(grasp + trim, psi)
            yield
        grasp = grasp + trim
        start = c.grip
        for k in range(30):
            c.grip = start * (1 - (k + 1) / 30)
            yield
        yield from _wait(c, 0.2)
        c.grip = max(0.0, c.obs["q"][5] - 6.0)
        up = np.array([grasp[0], grasp[1], 0.095])
        yield from _line(c, grasp, up, psi, 0.9)
        if c.obs["cube_a"][2] > 0.05:
            break
        c.grip = 55.0
        yield from _wait(c, 0.3)

    # transport above cube_b, matching face yaw
    b = np.array(c.obs["cube_b"])
    rel = _wrap90(_yaw(c.obs["cube_b_quat"]) - _yaw(c.obs["cube_a_quat"]))
    psis = [psi + rel + k * math.pi / 2 for k in range(4)]
    above = np.array([b[0], b[1], 0.085])
    q, psi_b = _best_ik(above - c.bias, psis, c.off, c.depth)
    yield from _joint_move(c, q, speed=1.4, min_time=1.2)

    # closed-loop alignment and descent using the observed cube positions
    target = above.copy()
    for k in range(300):
        a = np.array(c.obs["cube_a"])
        b = np.array(c.obs["cube_b"])
        err = b[:2] - a[:2]
        dist = float(np.hypot(*err))
        gap = a[2] - b[2] - 0.025
        if c.obs["cube_ab_contact"] > 0 and dist < 0.008 and gap < 0.002:
            break
        if dist < 0.05:
            target[:2] += 0.05 * np.clip(err, -0.02, 0.02)
        if gap > 0.02:
            if dist < 0.008:
                target[2] -= 0.05 * DT
        elif dist < 0.004:
            target[2] -= 0.018 * DT
        elif gap < 0.006:
            target[2] += 0.02 * DT   # lift off to realign without dragging cube_b
        target[2] = max(target[2], b[2] + 0.018)
        c.solve(target, psi_b)
        yield
    yield from _wait(c, 0.3)

    # release: open, slide the fixed jaw off the cube, then go straight up
    start = c.obs["q"][5]
    for k in range(35):
        c.grip = start + (45.0 - start) * (k + 1) / 35
        yield
    away = target - 0.007 * np.array([math.cos(psi_b), math.sin(psi_b), 0.0])
    away[2] += 0.002
    yield from _line(c, target, away, psi_b, 0.5)
    top = away + np.array([0.0, 0.0, 0.07])
    yield from _line(c, away, top, psi_b, 1.3)
    while True:
        yield


_ctx = None
_gen = None


def reset(seed: int) -> None:
    global _ctx, _gen
    _ctx, _gen = None, None


def control(obs: dict, t: float) -> list[float]:
    global _ctx, _gen
    if _ctx is None or t < DT / 2:
        _ctx = _Ctx()
        _gen = _policy(_ctx)
    _ctx.update(obs)
    next(_gen)
    return _ctx.action()
