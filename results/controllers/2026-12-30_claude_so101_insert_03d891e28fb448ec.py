"""SO-101 peg insertion: own forward kinematics, damped least-squares IK and
task-space integral servoing on the observed gripper / peg pose."""

import math

import numpy as np

# ---------------------------------------------------------------- kinematics

LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385, -0.174533])
HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121, 1.74533])


def _qmat(q):
    w, x, y, z = np.array(q, float) / np.linalg.norm(q)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


# (position, rotation) of each joint body in its parent; all joints turn about z
CHAIN = [
    (np.array([0.0388353, 0.0, 0.0624]), _qmat([0, 0, 1, 0])),
    (np.array([-0.0303992, -0.0182778, -0.0542]), _qmat([0.5, -0.5, -0.5, -0.5])),
    (np.array([-0.11257, -0.028, 0.0]), _qmat([1, 0, 0, 1])),
    (np.array([-0.1349, 0.0052, 0.0]), _qmat([1, 0, 0, -1])),
    (np.array([0.0, -0.0611, 0.0181]), _qmat([0.0172091, -0.0172091, 0.706897, 0.706897])),
]
SITE = np.array([-0.0079, -0.000218121, -0.0981274])


def fk(q):
    """Return gripperframe position and gripper body rotation."""
    p = np.zeros(3)
    R = np.eye(3)
    for (pos, rot), a in zip(CHAIN, q):
        p = p + R @ pos
        R = R @ rot
        c, s = math.cos(a), math.sin(a)
        R = R @ np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    return p + R @ SITE, R


def wrap(a, period=2 * math.pi):
    return (a + period / 2) % period - period / 2


def _residual(q, pos, axis, yaw):
    p, R = fk(q)
    a = -R[:, 2]
    y = math.atan2(R[1, 0], R[0, 0])
    return np.concatenate([p - pos, 0.08 * (a - axis), [0.04 * wrap(y - yaw)]])


def ik(q0, pos, axis, yaw, iters):
    q = np.array(q0, float)
    for _ in range(iters):
        r = _residual(q, pos, axis, yaw)
        J = np.empty((len(r), 5))
        for i in range(5):
            d = q.copy()
            d[i] += 1e-5
            J[:, i] = (_residual(d, pos, axis, yaw) - r) / 1e-5
        dq = np.linalg.solve(J.T @ J + 2e-6 * np.eye(5), -J.T @ r)
        n = np.max(np.abs(dq))
        if n > 0.25:
            dq *= 0.25 / n
        q = np.clip(q + dq, LO[:5], HI[:5])
        if n < 1e-4:
            break
    return q


def ik_global(pos, yaw):
    pan = -math.atan2(pos[1], pos[0] - 0.0388)
    best = None
    for roll in (-1.6, 0.0, 1.6):
        q = ik([pan, -0.2, 0.2, 1.5, roll], pos, DOWN, yaw, 60)
        cost = np.linalg.norm(_residual(q, pos, DOWN, yaw))
        score = cost + 1e-4 * abs(q[4])
        if best is None or score < best[0]:
            best = (score, cost, q)
    return best[2], best[1]


DOWN = np.array([0.0, 0.0, -1.0])

# ---------------------------------------------------------------- controller

OPEN = 40.0
Z_HIGH = 0.095
Z_GRASP = 0.036
GRASP_X = 0.0065  # peg centre along gripper x, relative to the site, before closing

S = {}


def reset(seed: int) -> None:
    S.clear()
    S.update(phase="init", t0=0.0, tries=0)


def _go(phase, t):
    S["phase"] = phase
    S["t0"] = t
    S.pop("start", None)


def _smooth(x):
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


def _yaw_of(quat):
    R = _qmat(quat)
    return math.atan2(R[1, 0], R[0, 0]), R


def _plan(obs, peg, sock):
    """Pick which of the four peg faces to align the gripper with."""
    peg_yaw = _yaw_of(obs["peg_quat"])[0]
    delta = wrap(_yaw_of(obs["socket_quat"])[0] - peg_yaw, math.pi / 2)
    best = None
    for k in range(4):
        yaw = wrap(peg_yaw + k * math.pi / 2)
        x = np.array([math.cos(yaw), math.sin(yaw), 0.0])
        g = np.array([peg[0], peg[1], Z_GRASP]) - GRASP_X * x
        q1, c1 = ik_global(g, yaw)
        q2, c2 = ik_global(np.array([sock[0], sock[1], 0.07]), wrap(yaw + delta))
        jump = abs(q2[4] - q1[4])
        score = 100 * (c1 + c2) + max(abs(q1[4]), abs(q2[4])) + (10 if jump > 1.5 else 0)
        if best is None or score < best[0]:
            best = (score, yaw, q1, k)
    S.update(yaw=best[1], delta=delta, k=best[3])


def control(obs: dict, t: float) -> list[float]:
    if not S:
        reset(0)
    q = np.array(obs["q_rad"], float)
    ee = np.array(obs["ee"], float)
    peg = np.array(obs["peg"], float)
    sock = np.array(obs["socket"], float)
    peg_yaw, Rp = _yaw_of(obs["peg_quat"])
    u = Rp[:, 2]
    bottom = peg - 0.025 * u
    p_fk, R = fk(q[:5])

    if S["phase"] == "init":
        print("fk_error", np.round(p_fk - ee, 4).tolist())
        S["bias"] = ee - p_fk
        S["cmd"] = q[:5].copy()
        S["grip"] = OPEN
        S["int"] = np.zeros(3)
        S["tilt"] = np.zeros(3)
        S["yint"] = 0.0
        _plan(obs, peg, sock)
        x = np.array([math.cos(S["yaw"]), math.sin(S["yaw"]), 0.0])
        S["grasp_xy"] = (peg - GRASP_X * x)[:2]
        S["q_goal"] = ik_global(np.array([*S["grasp_xy"], Z_HIGH]), S["yaw"])[0]
        S["q_start"] = q[:5].copy()
        _go("approach", t)

    # compensates model error and sensor bias (ee is observed, q may be noisy)
    S["bias"] += 0.08 * ((ee - p_fk) - S["bias"])
    tau = t - S["t0"]
    ph = S["phase"]
    target = None
    yaw = S["yaw"]

    if ph == "approach":
        s = _smooth(tau / 1.3)
        S["cmd"] = S["q_start"] + s * (S["q_goal"] - S["q_start"])
        S["grip"] = OPEN
        if tau > 1.7:
            S["int"] = np.zeros(3)
            _go("descend", t)

    elif ph == "descend":
        x = np.array([math.cos(yaw), math.sin(yaw), 0.0])
        if "start" not in S:
            S["start"] = True
            S["grasp_xy"] = (peg - GRASP_X * x)[:2]
        z = Z_HIGH + (Z_GRASP - Z_HIGH) * _smooth(tau / 1.3)
        target = np.array([*S["grasp_xy"], z])
        err = target - ee
        S["int"] = np.clip(S["int"] + 0.05 * err, -0.02, 0.02)
        S["goal"] = target
        if (tau > 1.6 and np.linalg.norm(err) < 0.002) or tau > 3.0:
            print("grasp_err", np.round(err, 4).tolist(), "peg", np.round(peg, 4).tolist())
            _go("close", t)

    elif ph == "close":
        target = S["goal"]
        S["grip"] = OPEN * (1 - min(tau / 0.6, 1.0))
        if tau > 0.9:
            S["hold_xy"] = ee[:2].copy()
            _go("lift", t)

    elif ph == "lift":
        z = Z_GRASP + (Z_HIGH - Z_GRASP) * _smooth(tau / 0.9)
        target = np.array([*S["hold_xy"], z])
        S["grip"] = 0.0
        if tau > 1.2:
            print("lift peg", np.round(peg, 4).tolist(), "up", round(float(u[2]), 4))
            if peg[2] > 0.052:
                S["rel"] = ee - peg
                S["from"] = peg.copy()
                _go("carry", t)
            elif u[2] > 0.95 and S["tries"] < 2:
                S["tries"] += 1
                S["grip"] = OPEN
                _plan(obs, peg, sock)
                x = np.array([math.cos(S["yaw"]), math.sin(S["yaw"]), 0.0])
                S["grasp_xy"] = (peg - GRASP_X * x)[:2]
                S["q_start"] = S["cmd"].copy()
                S["q_goal"] = ik_global(np.array([*S["grasp_xy"], Z_HIGH]), S["yaw"])[0]
                _go("approach", t)

    elif ph in ("carry", "align", "insert"):
        S["grip"] = 0.0
        S["rel"] += 0.15 * ((ee - peg) - S["rel"])
        yaw_err = wrap(_yaw_of(obs["socket_quat"])[0] - peg_yaw, math.pi / 2)
        u_h = np.array([u[0], u[1], 0.0])
        xy_err = sock[:2] - bottom[:2]
        if ph == "carry":
            s = _smooth(tau / 1.6)
            goal = np.array([sock[0], sock[1], 0.062])
            des = S["from"] + s * (goal - S["from"])
            des[2] = S["from"][2] + (goal[2] - S["from"][2]) * _smooth((tau - 0.7) / 1.0)
            yaw = S["yaw"] + s * S["delta"]
            if tau > 1.8:
                S["yaw"] = yaw
                _go("align", t)
        else:
            if ph == "align":
                des = np.array([sock[0], sock[1], 0.062])
                good = (np.linalg.norm(xy_err) < 0.001 and np.linalg.norm(u_h) < 0.035
                        and abs(yaw_err) < 0.04)
                S["good"] = S.get("good", 0) + 1 if good else 0
                if S["good"] > 10 or tau > 3.5:
                    print("aligned xy", np.round(xy_err, 4).tolist(), "tilt",
                          np.round(u_h, 3).tolist(), "yaw", round(yaw_err, 3), "t", round(t, 2))
                    S["z"] = 0.062
                    S["retry"] = 0
                    _go("insert", t)
            else:
                # height of the peg bottom above the socket top
                gap = peg[2] - 0.025 - 0.02
                entering = -0.006 < gap < 0.012
                off = np.linalg.norm(xy_err)
                if not (entering and (off > 0.0012 or abs(yaw_err) > 0.07)):
                    S["z"] -= (0.008 if entering else 0.018) * 0.02
                S["z"] = max(S["z"], 0.0235)
                # jammed on the socket: go back up and re-align
                if peg[2] - S["z"] > 0.007:
                    print("jam xy", np.round(xy_err, 4).tolist(), "yaw", round(yaw_err, 3),
                          "z", round(float(peg[2]), 4), "t", round(t, 2))
                    S["z"] = peg[2] + 0.008
                    S["int"][2] = max(S["int"][2], 0.0)
                    S["retry"] += 1
                des = np.array([sock[0], sock[1], S["z"]])
                done = peg[2] < 0.0268 and np.linalg.norm(peg[:2] - sock[:2]) < 0.0028
                S["done"] = S.get("done", 0) + 1 if done else 0
                if S["done"] > 12 or t > 17.5:
                    print("inserted peg", np.round(peg, 4).tolist(), "t", round(t, 2))
                    S["goal"] = ee.copy()
                    S["int"] = np.zeros(3)
                    _go("release", t)
            yaw = S["yaw"]
            if S["phase"] != "release":
                S["yint"] = float(np.clip(S["yint"] + 0.03 * yaw_err, -0.35, 0.35))
                S["tilt"] = np.clip(S["tilt"] + 0.03 * u_h, -0.25, 0.25)
                # integrate the horizontal error of the peg bottom and the height error
                e = np.array([xy_err[0], xy_err[1], des[2] - peg[2]])
                S["int"] = np.clip(S["int"] + np.array([0.05, 0.05, 0.02]) * e, -0.025, 0.025)
        if S["phase"] != "release":
            target = des + S["rel"]
        else:
            target = S["goal"]

    elif ph == "release":
        x = R[:, 0] * np.array([1.0, 1.0, 0.0])
        x /= np.linalg.norm(x)
        S["grip"] = OPEN * min(tau / 0.6, 1.0)
        target = S["goal"] - 0.0045 * x * _smooth((tau - 0.15) / 0.5)
        if tau > 0.8:
            S["goal"] = target
            _go("retreat", t)

    elif ph == "retreat":
        S["grip"] = OPEN
        target = S["goal"] + np.array([0.0, 0.0, 0.07 * _smooth(tau / 1.2)])

    if target is not None:
        a = DOWN + S["tilt"]
        a /= np.linalg.norm(a)
        if S["phase"] in ("release", "retreat"):
            # keep the final wrist pose so that nothing swings into the peg
            if "final" not in S:
                S["final"] = (a, S.get("cmd_yaw", S["yaw"]))
            a, cyaw = S["final"]
            pos = target - S["bias"]
        else:
            cyaw = yaw + S["yint"]
            pos = target - S["bias"] + S["int"]
        if S["phase"] == "release" and "offset" not in S:
            # continue from the last command so the peg is not jolted
            S["offset"] = fk(S["cmd"])[0] - (S["goal"] - S["bias"])
        if S["phase"] in ("release", "retreat"):
            pos = pos + S["offset"]
        S["cmd_yaw"] = cyaw
        S["cmd"] = ik(S["cmd"], pos, a, cyaw, 4)

    out = list((S["cmd"] - LO[:5]) / (HI[:5] - LO[:5]) * 200.0 - 100.0)
    out.append(S["grip"])
    return [float(v) for v in out]
