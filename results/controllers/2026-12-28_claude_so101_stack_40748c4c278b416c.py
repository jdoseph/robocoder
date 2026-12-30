"""Scripted pick-and-stack for the SO-101 using a built-in FK and damped least-squares IK."""
import math
import numpy as np


def _rpy(r, p, y):
    cr, sr, cp, sp, cy, sy = math.cos(r), math.sin(r), math.cos(p), math.sin(p), math.cos(y), math.sin(y)
    return np.array([[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
                     [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
                     [-sp, cp * sr, cp * cr]])


# (translation, fixed rotation) of the five arm joints; every joint turns about its local z.
_CHAIN = [(np.array(p), _rpy(*r)) for p, r in [
    ((0.0388353, 0.0, 0.0624), (math.pi, 0.0, -math.pi)),
    ((-0.0303992, -0.0182778, -0.0542), (-math.pi / 2, -math.pi / 2, 0.0)),
    ((-0.11257, -0.028, 0.0), (0.0, 0.0, math.pi / 2)),
    ((-0.1349, 0.0052, 0.0), (0.0, 0.0, -math.pi / 2)),
    ((0.0, -0.0611, 0.0181), (math.pi / 2, 0.0486795, math.pi)),
]]

LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])

TIP = np.array([-0.0079, -0.000218, -0.0981274])      # fixed jaw tip in the gripper frame
GRASP = TIP + np.array([0.0145, 0.0, 0.012])          # where a cube centre sits between the jaws

OPEN = 45.0
Z_HIGH = 0.09


def fk(q):
    """Gripper frame origin and rotation."""
    p = np.zeros(3)
    R = np.eye(3)
    for (t, Rf), a in zip(_CHAIN, q):
        p = p + R @ t
        c, s = math.cos(a), math.sin(a)
        R = R @ Rf @ np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    return p, R


def _residual(q, target, psi):
    p, R = fk(q)
    pos = p + R @ GRASP - target
    tool = -R[:, 2] - np.array([0.0, 0.0, -1.0])          # point straight down
    side = R[:, 0] - np.array([math.cos(psi), math.sin(psi), 0.0])   # jaw closing axis
    return np.concatenate([pos, 0.035 * tool, 0.02 * side])


def ik(target, psi, q0, iters=4):
    q = q0.copy()
    for _ in range(iters):
        r = _residual(q, target, psi)
        J = np.empty((len(r), 5))
        for i in range(5):
            d = q.copy()
            d[i] += 1e-5
            J[:, i] = (_residual(d, target, psi) - r) / 1e-5
        step = np.linalg.solve(J.T @ J + 2e-5 * np.eye(5), -J.T @ r)
        q = np.clip(q + np.clip(step, -0.3, 0.3), LO, HI)
    return q


def best_grasp(target, yaw):
    """Choose which cube face the jaws close on: returns (psi, q)."""
    best = None
    pan = -math.atan2(target[1], target[0] - 0.0388)
    for k in range(4):
        psi = yaw + k * math.pi / 2
        for roll in (-1.5, 0.0, 1.5):
            q = ik(target, psi, np.array([pan, 0.0, 0.0, 1.4, roll]), 20)
            r = _residual(q, target, psi)
            cost = float(r @ r) + 2e-6 * q[4] ** 2
            if best is None or cost < best[0]:
                best = (cost, psi, q)
    return best[1], best[2]


def _yaw(quat):
    w, x, y, z = quat
    return math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


def _smooth(s):
    s = min(max(s, 0.0), 1.0)
    return s * s * s * (10 - 15 * s + 6 * s * s)


S = {}


def reset(seed: int) -> None:
    S.clear()


def _go(name, t):
    S["phase"] = name
    S["t0"] = t
    S.pop("init", None)


def control(obs: dict, t: float) -> list[float]:
    q_meas = np.array(obs["q_rad"], float)[:5]
    a = np.array(obs["cube_a"], float)
    b = np.array(obs["cube_b"], float)
    if "phase" not in S:
        _go("approach", t)
        S["cmd"] = q_meas.copy()
        S["grip"] = float(obs["q"][5])
        S["bias"] = np.zeros(3)

    # Actual grasp point: FK, corrected by the observed tip position to absorb model error.
    _, R = fk(q_meas)
    g_act = np.array(obs["ee"], float) + R @ (GRASP - TIP)

    phase = S["phase"]
    el = t - S["t0"]
    first = "init" not in S
    S["init"] = True
    bias = S["bias"]

    def track(target, psi, gain=0.0):
        if gain:
            bias[:] = np.clip(bias + gain * (target - g_act), -0.025, 0.025)
        S["cmd"] = ik(target + bias, psi, S["cmd"])

    if phase == "approach":
        if first:
            bias[:] = 0
            S["q_from"] = S["cmd"].copy()
            S["pick"] = a.copy()
            high = np.array([a[0], a[1], Z_HIGH])
            S["psi_a"], S["q_to"] = best_grasp(high, _yaw(obs["cube_a_quat"]))
        s = _smooth(el / 1.6)
        S["cmd"] = S["q_from"] + s * (S["q_to"] - S["q_from"])
        S["grip"] += (OPEN - S["grip"]) * 0.1
        if el >= 1.8:
            _go("descend", t)

    elif phase == "descend":
        s = _smooth(el / 1.2)
        pick = S["pick"]
        z = Z_HIGH + s * (pick[2] + 0.002 - Z_HIGH)
        track(np.array([pick[0], pick[1], z]), S["psi_a"], 0.06 if el > 0.5 else 0.0)
        S["grip"] = OPEN
        if el >= 1.7:
            _go("close", t)

    elif phase == "close":
        S["grip"] = max(0.0, OPEN * (1 - el / 0.6))
        if el >= 0.9:
            _go("lift", t)

    elif phase == "lift":
        if first:
            S["from"] = np.array([S["pick"][0], S["pick"][1], S["pick"][2] + 0.002])
        s = _smooth(el / 1.0)
        target = S["from"] + s * np.array([0.0, 0.0, Z_HIGH - S["from"][2]])
        track(target, S["psi_a"])
        S["grip"] = 0.0
        if el >= 1.2:
            if a[2] < 0.05 and t < 9.0:
                _go("approach", t)
            else:
                _go("transport", t)

    elif phase == "transport":
        if first:
            S["q_from"] = S["cmd"].copy()
            high = np.array([b[0], b[1], Z_HIGH + 0.005])
            # Keep the carried cube square with the base cube.
            S["psi_b"], S["q_to"] = best_grasp(high, _yaw(obs["cube_b_quat"]))
            bias[:] = 0
        s = _smooth(el / 2.0)
        S["cmd"] = S["q_from"] + s * (S["q_to"] - S["q_from"])
        S["grip"] = 0.0
        if el >= 2.2:
            _go("align", t)

    elif phase in ("align", "lower"):
        if first and phase == "align":
            S["base"] = b.copy()
            S["z"] = Z_HIGH + 0.005
            S["touch"] = 0
        S["grip"] = 0.0
        base = S["base"]
        held = a[2] > 0.03 and sum(obs["cube_a_contacts"][:2]) > 0
        err = b[:2] - a[:2]
        if held:
            # Servo on the carried cube itself, not the gripper.
            bias[:2] = np.clip(bias[:2] + 0.05 * err, -0.035, 0.035)
        if phase == "lower":
            # Lower the carried cube; go slower close to the base.
            gap = a[2] - (b[2] + 0.025)
            if held and obs["cube_ab_contact"] == 0 and gap > -0.001:
                rate = 0.05 if gap > 0.015 else 0.012
                if gap > 0.008 or np.linalg.norm(err) < 0.006:
                    S["z"] -= rate * 0.02
            S["z"] = max(S["z"], 0.03)
        S["cmd"] = ik(np.array([base[0], base[1], S["z"]]) + bias, S["psi_b"], S["cmd"])
        if phase == "align":
            if not held and a[2] < 0.03 and t < 9.0:
                _go("approach", t)
            elif (el > 0.5 and np.linalg.norm(err) < 0.004) or el > 1.5:
                _go("lower", t)
        else:
            touching = obs["cube_ab_contact"] > 0 and a[2] - (b[2] + 0.025) < 0.002
            S["touch"] = S["touch"] + 1 if touching else 0
            if S["touch"] >= 8 or el > 4.0:
                S["place"] = np.array([base[0], base[1], S["z"]]) + bias
                _go("open", t)

    elif phase == "open":
        S["grip"] = OPEN * min(1.0, el / 0.8)
        if el >= 1.0:
            _go("retract", t)

    elif phase == "retract":
        if first:
            side = fk(S["cmd"])[1][:, 0].copy()
            side[2] = 0.0
            S["side"] = side / np.linalg.norm(side)
        # First back the fixed jaw off sideways, then go straight up.
        target = S["place"] - 0.008 * _smooth(el / 0.5) * S["side"]
        target[2] += 0.07 * _smooth((el - 0.5) / 1.2)
        S["cmd"] = ik(target, S["psi_b"], S["cmd"])
        S["grip"] = OPEN

    meas = np.array(obs["q"], float)
    out = (S["cmd"] - LO) / (HI - LO) * 200.0 - 100.0
    out = np.append(out, S["grip"])
    out = np.clip(out, meas - 14.0, meas + 14.0)
    out[5] = min(max(out[5], 0.0), 100.0)
    return [float(v) for v in np.clip(out, -100.0, 100.0)]
