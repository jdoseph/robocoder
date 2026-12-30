"""Scripted pick-and-stack: analytic FK, damped-least-squares IK, phase machine."""
import math
import numpy as np


def _quat(w, x, y, z):
    n = math.sqrt(w*w + x*x + y*y + z*z)
    w, x, y, z = w/n, x/n, y/n, z/n
    return np.array([[1-2*(y*y+z*z), 2*(x*y-w*z), 2*(x*z+w*y)],
                     [2*(x*y+w*z), 1-2*(x*x+z*z), 2*(y*z-w*x)],
                     [2*(x*z-w*y), 2*(y*z+w*x), 1-2*(x*x+y*y)]])


# SO-101 kinematic chain (body position, body quaternion); every joint is about local z.
_CHAIN = [(np.array(p), _quat(*q)) for p, q in [
    ((0.0388353, 0.0, 0.0624), (0, 0, -1, 0)),
    ((-0.0303992, -0.0182778, -0.0542), (0.5, -0.5, -0.5, -0.5)),
    ((-0.11257, -0.028, 0.0), (0.707107, 0, 0, 0.707107)),
    ((-0.1349, 0.0052, 0.0), (0.707107, 0, 0, -0.707107)),
    ((0.0, -0.0611, 0.0181), (0.0172091, -0.0172091, 0.706897, 0.706897)),
]]
_SITE = np.array([-0.0079, -0.000218, -0.0981274])
_LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
_HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])
_PAN_XY = np.array([0.0388353, 0.0])

_OPEN, _CLOSED = 38.0, 0.0
_HIGH = 0.085
_S = {}


def _fk(q):
    R = np.eye(3)
    p = np.zeros(3)
    for (bp, bR), a in zip(_CHAIN, q):
        p = p + R @ bp
        c, s = math.cos(a), math.sin(a)
        R = R @ bR @ np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    return p, R


def _residual(q, pos, yaw, tool):
    p, R = _fk(q)
    r_pos = p + R @ tool - pos
    r_app = 0.035 * (-R[:, 2] - np.array([0.0, 0.0, -1.0]))
    r_yaw = 0.02 * (R[:, 0] - np.array([math.cos(yaw), math.sin(yaw), 0.0]))
    return np.concatenate([r_pos, r_app, r_yaw])


def _ik(pos, yaw, q0, tool, iters):
    q = np.clip(q0, _LO, _HI)
    for _ in range(iters):
        r = _residual(q, pos, yaw, tool)
        J = np.zeros((9, 5))
        for j in range(5):
            d = q.copy()
            d[j] += 1e-5
            J[:, j] = (_residual(d, pos, yaw, tool) - r) / 1e-5
        dq = -np.linalg.solve(J.T @ J + 2e-5 * np.eye(5), J.T @ r)
        n = np.max(np.abs(dq))
        if n > 0.3:
            dq *= 0.3 / n
        q = np.clip(q + dq, _LO, _HI)
        if n < 1e-4:
            break
    return q


def _yaw_of(quat):
    # valid for a cube resting on any face (a retry may follow a tumble)
    R = _quat(*quat)
    k = int(np.argmin(np.abs(R[2, :])))  # most horizontal cube axis
    return math.atan2(R[1, k], R[0, k])


def _best_yaw(pos, base_yaw, tool, q_ref):
    """Pick one of the four face-aligned jaw directions."""
    best = None
    pan = -math.atan2(pos[1], pos[0] - _PAN_XY[0])
    for k in range(4):
        yaw = base_yaw + k * math.pi / 2
        for roll in (-1.5, 1.5):
            seed = np.array([pan, -0.2, 0.3, 1.4, roll])
            q = _ik(pos, yaw, seed, tool, 25)  # few iterations: 0.5 s step watchdog
            cost = (np.linalg.norm(_residual(q, pos, yaw, tool))
                    + 0.0015 * abs(q[4] - q_ref[4]) + 0.001 * abs(q[4]))
            if best is None or cost < best[0]:
                best = (cost, yaw, q)
    return best[1], best[2]


def _tool(side):
    """Held cube centre in the gripper frame; side = offset from the fixed-jaw tip."""
    return _SITE + np.array([side, 0.0, 0.008])


def reset(seed: int) -> None:
    _S.clear()


def _to_cyl(p):
    d = p[:2] - _PAN_XY
    return np.array([math.hypot(*d), math.atan2(d[1], d[0]), p[2]])


def _from_cyl(c):
    return np.array([_PAN_XY[0] + c[0]*math.cos(c[1]), _PAN_XY[1] + c[0]*math.sin(c[1]), c[2]])


def _smooth(u):
    u = min(max(u, 0.0), 1.0)
    return u*u*u*(10 - 15*u + 6*u*u)


def _wrap(a):
    return math.atan2(math.sin(a), math.cos(a))


def _go(phase, t, goal=None, yaw=None, dur=1.0, q_end=None):
    """Start a new phase, moving from the current reference to goal."""
    _S["phase"], _S["t0"], _S["dur"] = phase, t, dur
    _S["from"], _S["yaw_from"] = _S["ref"].copy(), _S["yaw"]
    _S["to"] = _S["ref"].copy() if goal is None else np.array(goal, float)
    delta = 0.0 if yaw is None else _wrap(yaw - _S["yaw"])
    if q_end is not None:
        # turn the way the joints go (pan axis points down, roll axis up),
        # so that wrist_roll never has to wind through its limit
        expected = -(q_end[0] - _S["qsol"][0]) + (q_end[4] - _S["qsol"][4])
        delta += 2 * math.pi * round((expected - delta) / (2 * math.pi))
    _S["yaw_to"] = _S["yaw"] + delta


def _log(obs, t, msg):
    f = lambda v: [round(float(x), 4) for x in v]
    p, R = _fk(np.array(obs["q_rad"][:5], float))
    print(f"t={t:.2f} {msg} a={f(obs['cube_a'])} b={f(obs['cube_b'])} ee={f(obs['ee'])} "
          f"fk_err={f(np.array(obs['ee']) - (p + R @ _SITE))} "
          f"ca={[int(v) for v in obs['cube_a_contacts']]} "
          f"cb={[int(v) for v in obs['cube_b_contacts']]} grip={float(obs['q'][5]):.1f}")


def _start_pick(obs, t, a):
    """Move to above cube_a, interpolating in joint space (no IK jumps)."""
    goal = np.array([a[0], a[1], _HIGH])
    yaw, q_end = _best_yaw(goal, _yaw_of(obs["cube_a_quat"]), _S["tool"], _S["qsol"])
    q_end = _ik(goal, yaw, q_end, _S["tool"], 30)
    _S["corr"] = np.zeros(3)
    _S["q_from"], _S["q_end"] = _S["qsol"].copy(), q_end
    # min-jerk peak speed is 1.875 * distance / duration: keep it near 1.2 rad/s
    dur = max(1.2, 1.875 * float(np.max(np.abs(q_end - _S["qsol"]))) / 1.2)
    _S["phase"], _S["t0"], _S["dur"] = "above_a", t, dur
    _S["from"], _S["to"], _S["ref"] = goal.copy(), goal.copy(), goal.copy()
    _S["yaw"] = _S["yaw_from"] = _S["yaw_to"] = yaw


def control(obs: dict, t: float) -> list[float]:
    q = np.array(obs["q"], float)
    qr = np.array(obs["q_rad"][:5], float)
    a = np.array(obs["cube_a"], float)
    b = np.array(obs["cube_b"], float)

    p, R = _fk(qr)
    err = np.array(obs["ee"], float) - (p + R @ _SITE)

    if "phase" not in _S:
        _S["bias"] = err.copy()
        _S["integ"] = np.zeros(5)
        _S["qsol"] = qr.copy()
        _S["tool"] = _tool(0.0165)
        _S["ref"] = p + R @ _S["tool"]
        _S["yaw"] = math.atan2(R[1, 0], R[0, 0])
        _S["grip"] = _OPEN
        _start_pick(obs, t, a)

    # the exact ee observation corrects small model / sensor errors
    _S["bias"] += 0.05 * (err - _S["bias"])

    ph = _S["phase"]
    u = (t - _S["t0"]) / _S["dur"]
    s = _smooth(u)
    c0, c1 = _to_cyl(_S["from"]), _to_cyl(_S["to"])
    ref = _from_cyl(c0 + s * (c1 - c0))
    yaw = _S["yaw_from"] + s * (_S["yaw_to"] - _S["yaw_from"])
    if ph == "lower":
        ref = _S["from"] - np.array([0.0, 0.0, 0.0305 * _smooth(u / 0.8)])
    _S["ref"], _S["yaw"] = ref, yaw
    jaws = obs["cube_a_contacts"][0] > 0 and obs["cube_a_contacts"][1] > 0
    xy = math.hypot(a[0] - b[0], a[1] - b[1])

    if ph == "above_a":
        _S["grip"] = _OPEN
        if t - _S["t0"] > _S["dur"] + 0.35:
            _log(obs, t, "descend")
            _go("descend", t, [a[0], a[1], a[2] + 0.001], dur=1.0)
    elif ph == "descend":
        # close only once the tool has arrived (weak gain or latency slows it)
        arrived = np.linalg.norm(p + R @ _S["tool"] + _S["bias"] - ref) < 0.006
        if (u > 1.4 and arrived) or u > 2.0:
            _log(obs, t, "close")
            _go("close", t, dur=0.8)
    elif ph == "close":
        _S["grip"] = max(_CLOSED, _OPEN * (1 - u / 0.6))
        if u > 1.1:
            _log(obs, t, "lift")
            _go("lift", t, [ref[0], ref[1], _HIGH], dur=0.9)
    elif ph == "lift":
        if u > 1.2:
            # one jaw contact may flicker; don't open the gripper in mid-air for that
            touching = obs["cube_a_contacts"][0] > 0 or obs["cube_a_contacts"][1] > 0
            if a[2] < 0.045 or not touching:
                _log(obs, t, "grasp failed, retry")
                _S["grip"] = _OPEN
                _start_pick(obs, t, a)
            else:
                _log(obs, t, "transit")
                goal = np.array([b[0], b[1], b[2] + 0.055])
                yaw_b, q_end = _best_yaw(goal, _yaw_of(obs["cube_b_quat"]), _S["tool"], _S["qsol"])
                _go("transit", t, goal, yaw_b, dur=2.0, q_end=q_end)
    elif ph in ("transit", "lower"):
        # servo the held cube itself onto the target above cube_b
        h = 0.055 if ph == "transit" else 0.055 - 0.0305 * _smooth(u / 0.8)
        if u > 0.9 or ph == "lower":
            e = np.array([b[0], b[1], b[2] + h]) - a
            if np.linalg.norm(e) < 0.06:
                _S["corr"] = np.clip(_S["corr"] + 0.04 * e, -0.03, 0.03)
        if a[2] < 0.03 and xy > 0.03 and not jaws:
            _log(obs, t, "dropped, retry")
            _S["grip"] = _OPEN
            _start_pick(obs, t, a)
        elif ph == "transit" and ((u > 1.15 and xy < 0.006) or u > 2.2):
            # descend onto cube_b only once aligned
            _log(obs, t, "lower")
            _go("lower", t, dur=1.5)
        elif ph == "lower":
            landed = obs["cube_ab_contact"] > 0 and xy < 0.008 and a[2] - b[2] < 0.027
            seated = xy < 0.010 and a[2] - b[2] < 0.029
            # badly placed and time left: go back up and realign, don't drop it
            if u > 2.2 and xy >= 0.012 and t < 12.5 and _S.get("realigns", 0) < 2:
                _S["realigns"] = _S.get("realigns", 0) + 1
                _log(obs, t, f"realign xy={xy:.4f}")
                _go("transit", t, [b[0], b[1], b[2] + 0.055], dur=1.0)
            elif (u > 1.0 and landed) or (u > 2.2 and seated) or u > 3.0:
                _log(obs, t, f"release xy={xy:.4f}")
                _go("release", t, dur=0.6)
    elif ph == "release":
        _S["grip"] = _OPEN * _smooth(u)
        if u > 1.1:
            _log(obs, t, "backoff")
            # move the fixed jaw away from the cube before going up
            goal = ref - 0.006 * np.array([R[0, 0], R[1, 0], 0.0])
            _go("backoff", t, goal, dur=0.5)
    elif ph == "backoff":
        if u > 1.1:
            _go("retreat", t, [ref[0], ref[1], _HIGH + 0.02], dur=1.0)
    elif ph == "retreat":
        stacked = xy < 0.0145 and abs(a[2] - b[2] - 0.025) < 0.0045
        if u > 1.3:
            if stacked:
                if not _S.get("done"):
                    _S["done"] = True
                    _log(obs, t, "done")
            elif np.linalg.norm(obs["cube_a_vel"]) < 0.02:
                _log(obs, t, "stack failed, retry")
                _start_pick(obs, t, a)

    if _S["phase"] == "above_a":
        sq = _smooth((t - _S["t0"]) / _S["dur"])
        _S["qsol"] = _S["q_from"] + sq * (_S["q_end"] - _S["q_from"])
    else:
        target = _S["ref"] + _S["corr"] - _S["bias"]
        _S["qsol"] = _ik(target, _S["yaw"], _S["qsol"], _S["tool"], 4)

    # integral action against gravity sag
    e = _S["qsol"] - qr
    near = np.abs(e) < 0.15
    _S["integ"] = np.clip(_S["integ"] + 0.03 * e * near, -0.12, 0.12)
    # rate-limit the command (1.75 rad/s) and its lead over the measured joints,
    # so the stiff servos never build up enough error to reach the speed trip
    prev = _S.get("cmd", qr)
    cmd_rad = prev + np.clip(_S["qsol"] + _S["integ"] - prev, -0.035, 0.035)
    cmd_rad = qr + np.clip(cmd_rad - qr, -0.15, 0.15)
    _S["cmd"] = cmd_rad

    # command the absolute target, so that joint sensor noise is not fed through;
    # stay within the per-step envelope around the measured position
    out = q.copy()
    target_norm = (cmd_rad - _LO) * 200.0 / (_HI - _LO) - 100.0
    out[:5] = q[:5] + np.clip(target_norm - q[:5], -12.0, 12.0)
    out[:5] = np.clip(out[:5], -100.0, 100.0)
    out[5] = min(max(_S["grip"], q[5] - 14.0, 0.0), q[5] + 14.0)
    return [float(v) for v in out]
