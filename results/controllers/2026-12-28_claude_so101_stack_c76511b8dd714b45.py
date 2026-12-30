"""SO-101 cube stacking: hand-written FK + damped-least-squares IK + state machine."""
import math
import numpy as np


def _quat(w, x, y, z):
    n = math.sqrt(w * w + x * x + y * y + z * z)
    w, x, y, z = w / n, x / n, y / n, z / n
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


# (body position, body rotation) of the MJCF chain; every joint turns about local z.
_CHAIN = [
    (np.array([0.0388353, 0.0, 0.0624]), _quat(0, 0, -1, 0)),
    (np.array([-0.0303992, -0.0182778, -0.0542]), _quat(0.5, -0.5, -0.5, -0.5)),
    (np.array([-0.11257, -0.028, 0.0]), _quat(1, 0, 0, 1)),
    (np.array([-0.1349, 0.0052, 0.0]), _quat(1, 0, 0, -1)),
    (np.array([0.0, -0.0611, 0.0181]), _quat(0.0172091, -0.0172091, 0.706897, 0.706897)),
]
_SITE = np.array([-0.0079, -0.000218, -0.0981274])   # gripperframe (fixed jaw tip)
_GRASP = np.array([0.0057, -0.0002, -0.0850])        # where a held cube centre sits

_LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
_HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])
_DOWN = np.array([0.0, 0.0, -1.0])


def _fk(q):
    """Gripper body pose for 5 arm joint angles (rad)."""
    p = np.zeros(3)
    R = np.eye(3)
    for (bp, bR), a in zip(_CHAIN, q):
        p = p + R @ bp
        c, s = math.cos(a), math.sin(a)
        R = R @ bR @ np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    return p, R


def _residual(q, target, close_dir):
    p, R = _fk(q)
    return np.concatenate([
        p + R @ _GRASP - target,
        0.06 * (-R[:, 2] - _DOWN),
        0.025 * (R[:, 0] - close_dir)])


def _ik(target, close_dir, q0, iters):
    q = np.clip(q0, _LO, _HI)
    for _ in range(iters):
        r = _residual(q, target, close_dir)
        J = np.empty((len(r), 5))
        for i in range(5):
            d = q.copy()
            d[i] += 1e-5
            J[:, i] = (_residual(d, target, close_dir) - r) / 1e-5
        step = np.linalg.solve(J.T @ J + 2e-5 * np.eye(5), -J.T @ r)
        n = np.max(np.abs(step))
        if n > 0.3:
            step *= 0.3 / n
        q = np.clip(q + step, _LO, _HI)
    return q, float(np.linalg.norm(_residual(q, target, close_dir)))


def _yaw(quat):
    w, x, y, z = quat
    return math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


def _choose_dir(pos, cube_yaw):
    """Pick the cube face normal (of four) that the arm can best align the jaws with."""
    best = None
    for k in range(4):
        a = cube_yaw + k * math.pi / 2
        d = np.array([math.cos(a), math.sin(a), 0.0])
        pan = -math.atan2(pos[1], pos[0] - 0.0388)
        q0 = np.array([pan, 0.0, 0.0, 1.5, 0.0])
        q, err = _ik(np.array([pos[0], pos[1], 0.015]), d, q0, 40)
        cost = err + 0.002 * abs(q[4])
        if best is None or cost < best[0]:
            best = (cost, d, q)
    return best[1], best[2]


def _smooth(s):
    s = min(max(s, 0.0), 1.0)
    return s * s * (3 - 2 * s)


def _cyl_lerp(p0, p1, s):
    """Interpolate around the pan axis so paths never cut through the base."""
    c = np.array([0.0388, 0.0])
    a, b = p0[:2] - c, p1[:2] - c
    ra, rb = np.linalg.norm(a), np.linalg.norm(b)
    ta, tb = math.atan2(a[1], a[0]), math.atan2(b[1], b[0])
    r, th = ra + (rb - ra) * s, ta + (tb - ta) * s
    return np.array([c[0] + r * math.cos(th), c[1] + r * math.sin(th),
                     p0[2] + (p1[2] - p0[2]) * s])


_S = {}
MAX_STEP = 1.6   # arm command change per 20 ms, normalized units (about 2.3 rad/s)


def reset(seed: int) -> None:
    _S.clear()


def _enter(phase, t):
    _S.update(phase=phase, t0=t, start=_S["ref"].copy(), dir0=_S["dir"].copy())


def _turn(target_dir, s):
    a0 = math.atan2(_S["dir0"][1], _S["dir0"][0])
    a1 = math.atan2(target_dir[1], target_dir[0])
    ang = a0 + ((a1 - a0 + math.pi) % (2 * math.pi) - math.pi) * s
    return np.array([math.cos(ang), math.sin(ang), 0.0])


def control(obs: dict, t: float) -> list[float]:
    q_meas = np.array(obs["q"], dtype=float)
    q_rad = np.array(obs["q_rad"], dtype=float)[:5]
    ee = np.array(obs["ee"], dtype=float)
    a = np.array(obs["cube_a"], dtype=float)
    b = np.array(obs["cube_b"], dtype=float)
    _, R = _fk(q_rad)
    # Actual grasp point: measured tip plus the tip-to-grasp offset from FK orientation.
    actual = ee + R @ (_GRASP - _SITE)

    if not _S:
        d0 = np.array([R[0, 0], R[1, 0], 0.0])
        d0 /= max(np.linalg.norm(d0), 1e-6)
        _S.update(ref=actual.copy(), dir=d0, q=q_rad.copy(), bias=np.zeros(3),
                  corr=np.zeros(3), grip=55.0, u=q_meas[:5].copy(),
                  phase="start", t0=t)

    if _S["phase"] == "start":
        _S["pick_dir"], q_seed = _choose_dir(a, _yaw(obs["cube_a_quat"]))
        # Bias the fixed jaw 4 mm clear of the cube face; closing pushes the cube onto it.
        goal = np.array([a[0], a[1], 0.070]) - 0.004 * _S["pick_dir"]
        _S["q_goal"], _ = _ik(goal, _S["pick_dir"], q_seed, 40)
        _S["goal"] = goal
        _S["u0"] = _S["u"].copy()
        _S["corr"] = np.zeros(3)
        _S["bias"] = np.zeros(3)
        _S["grip"] = 55.0
        _enter("approach", t)

    ph = _S["phase"]
    dt = t - _S["t0"]
    ref, d, start = _S["ref"], _S["dir"], _S["start"]
    integrate = True

    if ph == "approach":
        # Pure joint-space move, so joint speed stays bounded whatever the start pose.
        u_goal = _to_u(_S["q_goal"])
        span = float(np.max(np.abs(u_goal - _S["u0"])))
        T = max(1.0, 1.5 * span / 60.0)   # smoothstep peak of 60 units/s
        if dt > T + 0.2:
            _S["q"] = _S["q_goal"].copy()
            _S["ref"] = _S["goal"].copy()
            _S["dir"] = _S["pick_dir"].copy()
            _enter("above", t)
        return _send(_S["u0"] + (u_goal - _S["u0"]) * _smooth(dt / T), q_meas)
    elif ph == "above":
        # Settle above the cube while the integral term removes servo sag.
        if dt > 0.6:
            _enter("descend", t)
    elif ph == "descend":
        goal = np.array([a[0], a[1], 0.017]) - 0.004 * _S["pick_dir"]
        ref = start + (goal - start) * _smooth(dt / 1.1)
        if dt > 1.6:
            _enter("close", t)
    elif ph == "close":
        _S["grip"] = max(0.0, 55.0 - 80.0 * dt)
        integrate = False
        if dt > 1.0:
            _enter("lift", t)
    elif ph == "lift":
        goal = np.array([start[0], start[1], 0.095])
        ref = start + (goal - start) * _smooth(dt / 0.9)
        if dt > 1.1:
            c = obs["cube_a_contacts"]
            if a[2] > 0.05 and c[0] + c[1] > 0:
                _S["place_dir"], _ = _choose_dir(b, _yaw(obs["cube_b_quat"]))
                _enter("carry", t)
            else:
                _S["grip"] = 55.0
                _enter("start", t)
    elif ph == "carry":
        s = _smooth(dt / 2.0)
        goal = np.array([b[0], b[1], 0.085])
        ref = _cyl_lerp(start, goal, s)
        d = _turn(_S["place_dir"], s)
        if dt > 2.4:
            _S["corr"] = np.zeros(3)
            _enter("align", t)
    elif ph in ("align", "lower"):
        # Servo the carried cube itself onto the base cube.
        height = 0.055
        if ph == "lower":
            height += (0.0252 - 0.055) * _smooth(dt / 1.5)
        goal = np.array([b[0], b[1], b[2] + height])
        err = goal - a
        if np.linalg.norm(err) < 0.05:
            _S["corr"] = np.clip(_S["corr"] + 0.03 * err, -0.035, 0.035)
        s = _smooth(dt / 0.7) if ph == "align" else 1.0
        ref = start + (goal - start) * s
        integrate = False
        xy = math.hypot(a[0] - b[0], a[1] - b[1])
        if a[2] < 0.03 and xy > 0.03:   # dropped on the way
            _S["grip"] = 55.0
            _S["corr"] = np.zeros(3)
            _enter("start", t)
        elif ph == "align" and dt > 1.0 and (xy < 0.004 or dt > 2.0):
            _enter("lower", t)
        elif ph == "lower" and dt > 1.6 and (obs["cube_ab_contact"] > 0 or dt > 2.5):
            # Freeze the current command before letting go.
            _S["ref"] = ref + _S["corr"]
            _S["corr"] = np.zeros(3)
            _enter("open", t)
            _S["grip"] = float(q_meas[5])   # open from where the jaw actually is
            ref = _S["ref"]
    elif ph == "open":
        # Open slowly while easing the fixed jaw away from the cube.
        _S["grip"] = min(48.0, _S["grip"] + 0.8)
        ref = start - 0.005 * _smooth(dt / 0.6) * d
        integrate = False
        if dt > 0.8:
            _enter("retract", t)
    elif ph == "retract":
        goal = np.array([start[0], start[1], 0.11])
        ref = start + (goal - start) * _smooth(dt / 1.0)
        integrate = False
        if dt > 2.0:
            stacked = (math.hypot(a[0] - b[0], a[1] - b[1]) < 0.015
                       and abs(a[2] - b[2] - 0.025) < 0.004)
            if not stacked and t < 11.0:
                _S["bias"] = np.zeros(3)
                _enter("start", t)

    _S["ref"], _S["dir"] = ref, d

    # Integral action on the Cartesian error cancels servo sag and model mismatch.
    if integrate:
        err = ref - actual
        if np.linalg.norm(err) < 0.035:
            _S["bias"] = np.clip(_S["bias"] + 0.04 * err, -0.04, 0.04)

    target = ref + _S["bias"] + _S["corr"]
    q_des, _ = _ik(target, d, _S["q"], 3)
    _S["q"] = q_des

    return _send(_to_u(q_des), q_meas)


def _to_u(q):
    return 200.0 * (q - _LO) / (_HI - _LO) - 100.0


def _send(arm, q_meas):
    """Slew-limit the arm command (bounds joint speed) and clip to the envelope."""
    out = np.empty(6)
    out[:5] = np.clip(arm, _S["u"] - MAX_STEP, _S["u"] + MAX_STEP)
    out[5] = _S["grip"]
    out = np.clip(out, q_meas - 12.0, q_meas + 12.0)
    out[:5] = np.clip(out[:5], -100.0, 100.0)
    out[5] = min(max(out[5], 0.0), 100.0)
    _S["u"] = out[:5].copy()
    return [float(v) for v in out]
