"""SO-101 peg insertion: analytic FK + damped least-squares IK + visual servoing on the peg pose."""
import math
import numpy as np

UP = np.array([0.0, 0.0, 1.0])


def _qmat(q):
    w, x, y, z = np.asarray(q, float) / np.linalg.norm(q)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]])


def _rz(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1.0]])


# SO-101 kinematic chain (body position, body quaternion); every joint turns about local z
CHAIN = [(np.array(p), _qmat(q)) for p, q in [
    ((0.0388353, 0.0, 0.0624), (0.0, 0.0, 1.0, 0.0)),
    ((-0.0303992, -0.0182778, -0.0542), (0.5, -0.5, -0.5, -0.5)),
    ((-0.11257, -0.028, 0.0), (0.707107, 0, 0, 0.707107)),
    ((-0.1349, 0.0052, 0.0), (0.707107, 0, 0, -0.707107)),
    ((0.0, -0.0611, 0.0181), (0.0172091, -0.0172091, 0.706897, 0.706897))]]
SITE = np.array([-0.0079, -0.000218, -0.0981274])
LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])


def fk(q):
    p = np.zeros(3)
    R = np.eye(3)
    for (bp, bR), a in zip(CHAIN, q):
        p = p + R @ bp
        R = R @ bR @ _rz(a)
    return p + R @ SITE, R


def ik(pos, R, q0, iters=4):
    q = np.array(q0, float)
    w = 0.12

    def res(qq):
        p, G = fk(qq)
        return np.concatenate([pos - p, w * (R[:, 2] - G[:, 2]), w * (R[:, 0] - G[:, 0])])

    for _ in range(iters):
        r = res(q)
        J = np.zeros((9, 5))
        for i in range(5):
            dq = q.copy()
            dq[i] += 1e-5
            J[:, i] = (r - res(dq)) / 1e-5
        step = np.linalg.solve(J.T @ J + 2e-6 * np.eye(5), J.T @ r)
        m = np.max(np.abs(step))
        if m > 0.3:
            step *= 0.3 / m
        q = np.clip(q + step, LO, HI)
    return q


def rotvec(R):
    c = max(-1.0, min(1.0, (np.trace(R) - 1) / 2))
    a = math.acos(c)
    v = np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]])
    s = math.sin(a)
    return v * (a / (2 * s)) if s > 1e-6 else v / 2


def expm(v):
    a = np.linalg.norm(v)
    if a < 1e-9:
        return np.eye(3)
    k = v / a
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + math.sin(a) * K + (1 - math.cos(a)) * K @ K


def grip_R(yaw):
    """Tool pointing straight down, jaw closing direction (fixed -> moving) along yaw."""
    return _rz(yaw)


def wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def yaw_of(R):
    return math.atan2(R[1, 0], R[0, 0])


S = {}


def reset(seed: int) -> None:
    S.clear()
    S.update(phase="init", t0=0.0, off=0.011, tries=0)


reset(0)


def _go(name, t):
    S["phase"] = name
    S["t0"] = t
    S["n"] = 0


def _plan(obs, t, q):
    """Choose the grasp yaw (one of four faces) and set up the approach."""
    peg = np.array(obs["peg"], float)
    sock = np.array(obs["socket"], float)
    py = yaw_of(_qmat(obs["peg_quat"]))
    sy = yaw_of(_qmat(obs["socket_quat"]))
    # free peg tilt must be correctable where it is inserted, so use the socket's radial direction
    radial = math.atan2(sock[1], sock[0] - 0.0388)
    best = None
    for k in range(4):
        yaw = wrap(py + k * math.pi / 2)
        dyaw = (sy - py + math.pi / 4) % (math.pi / 2) - math.pi / 4
        rolls = []
        err = 0.0
        for p, y in ((peg, yaw), (sock, yaw + dyaw)):
            target = np.array([p[0], p[1], 0.06])
            pan = -math.atan2(p[1], p[0] - 0.0388)
            sols = []
            for r0 in (-1.5, 0.0, 1.5):
                sol = ik(target, grip_R(y), [pan, 0.0, 0.0, 1.5, r0], 25)
                pp, G = fk(sol)
                e = np.linalg.norm(pp - target) + 0.1 * np.linalg.norm(G - grip_R(y))
                sols.append((e, abs(sol[4]), sol))
            e, roll, sol = min(sols, key=lambda s: s[0] + 0.001 * s[1])
            rolls.append(roll)
            err += e
        # jaws closing tangentially lets wrist_flex correct the peg's free tilt
        tang = abs(math.sin(yaw + dyaw - radial))
        cost = 100 * err + 0.3 * max(rolls) + 1.0 * (1 - tang) + (10.0 if tang < 0.7 else 0.0)
        if best is None or cost < best[0]:
            best = (cost, yaw)
    S["yaw"] = best[1]
    S["peg0"] = peg.copy()


def _cart(obs, pos, R, integrate=True):
    """IK command for a gripper pose, with integral correction of the measured ee position."""
    ee = np.array(obs["ee"], float)
    if integrate:
        S["ci"] = np.clip(S["ci"] + 0.04 * (S["last"] - ee), -0.025, 0.025)
    S["last"] = pos.copy()
    S["qt"] = ik(pos + S["ci"] - S["model"], R, S["qt"], 4)


def _ramp(a, b, t, dur):
    s = min(1.0, max(0.0, (t - S["t0"]) / dur))
    s = s * s * (3 - 2 * s)
    return a + (b - a) * s, s


def control(obs: dict, t: float) -> list[float]:
    q = np.array(obs["q_rad"], float)
    qn = np.array(obs["q"], float)
    ee = np.array(obs["ee"], float)
    peg = np.array(obs["peg"], float)
    sock = np.array(obs["socket"], float)
    Rp = _qmat(obs["peg_quat"])
    nom = 200 * (q[:5] - LO) / (HI - LO) - 100
    model = ee - fk(q[:5])[0]

    if S["phase"] == "init":
        S["qt"] = q[:5].copy()
        S["model"] = model
        S["nbias"] = qn[:5] - nom
        S["grip"] = 35.0
        S["ci"] = np.zeros(3)
        _plan(obs, t, q[:5])
        S["qstart"] = q[:5].copy()
        target = np.array([0, 0, 0.085]) + np.append(peg[:2], 0) - S["off"] * grip_R(S["yaw"])[:, 0]
        sol = q[:5].copy()
        pan = -math.atan2(peg[1], peg[0] - 0.0388)
        sols = []
        for r0 in (-1.5, 0.0, 1.5):
            s = ik(target - model, grip_R(S["yaw"]), [pan, 0.0, 0.0, 1.5, r0], 25)
            p, G = fk(s)
            sols.append((np.linalg.norm(p + model - target) + 0.1 * np.linalg.norm(G - grip_R(S["yaw"])), s))
        S["qabove"] = min(sols, key=lambda s: s[0])[1]
        _go("approach", t)

    S["model"] = 0.95 * S["model"] + 0.05 * model
    S["nbias"] = 0.95 * S["nbias"] + 0.05 * (qn[:5] - nom)
    ph = S["phase"]
    el = t - S["t0"]
    Rg = grip_R(S["yaw"])
    d = Rg[:, 0]
    G = fk(q[:5])[1]

    if ph == "approach":
        S["qt"], s = _ramp(S["qstart"], S["qabove"], t, 1.4)
        if el > 1.7:
            S["last"] = fk(S["qt"])[0] + S["model"]
            S["from"] = S["last"].copy()
            S["ci"] = np.zeros(3)
            _go("settle", t)
    elif ph == "settle":
        goal = np.array([peg[0], peg[1], 0.075]) - S["off"] * d
        p, s = _ramp(S["from"], goal, t, 0.5)
        _cart(obs, p, Rg)
        if el > 0.9:
            S["from"] = goal
            _go("descend", t)
    elif ph == "descend":
        c = obs["peg_contacts"]
        if c[0] > 0 and c[1] == 0:
            S["off"] = min(0.018, S["off"] + 0.0003)
        elif c[1] > 0 and c[0] == 0:
            S["off"] = max(0.005, S["off"] - 0.0003)
        goal = np.array([peg[0], peg[1], 0.036]) - S["off"] * d
        p, s = _ramp(S["from"], goal, t, 1.2)
        p[:2] = goal[:2]
        _cart(obs, p, Rg)
        if el > 1.6:
            S["hold"] = goal
            _go("close", t)
    elif ph == "close":
        S["grip"] = max(0.0, S["grip"] - 1.2)
        _cart(obs, S["hold"], Rg, integrate=False)
        if el > 0.9:
            S["from"] = S["hold"]
            _go("lift", t)
    elif ph == "lift":
        goal = np.array([S["hold"][0], S["hold"][1], 0.083])
        p, s = _ramp(S["from"], goal, t, 0.9)
        _cart(obs, p, Rg)
        if el > 1.1:
            c = obs["peg_contacts"]
            if peg[2] > 0.05 and c[0] > 0 and c[1] > 0:
                # measure the grasp transform and set up the carry
                S["prel"] = G.T @ (peg - ee)
                S["Rrel"] = G.T @ Rp
                sy = yaw_of(_qmat(obs["socket_quat"]))
                k = round((yaw_of(Rp) - sy) / (math.pi / 2))
                S["Rdes"] = _rz(sy + k * math.pi / 2)
                S["pfrom"] = peg.copy()
                S["Rfrom"] = Rp.copy()
                S["cp"] = np.zeros(3)
                S["cr"] = np.zeros(3)
                _go("carry", t)
            elif S["tries"] < 2 and Rp[2, 2] > 0.95:
                S["tries"] += 1
                S["off"] = 0.011 + (-0.005 if S["tries"] == 1 else 0.005)
                S["grip"] = 35.0
                S["from"] = np.array([peg[0], peg[1], 0.09]) - S["off"] * d
                S["last"] = S["from"].copy()
                _go("settle", t)
            else:
                S["tries"] += 1
                if S["tries"] > 3:
                    S["tries"] = 3
                else:
                    S["grip"] = 35.0
                    S["phase"] = "init"
    elif ph in ("carry", "align", "insert"):
        axis = Rp[:, 2]
        tip = peg - 0.025 * axis
        yerr = (yaw_of(S["Rdes"]) - yaw_of(Rp) + math.pi) % (2 * math.pi) - math.pi
        above = np.array([sock[0], sock[1], 0.0495])
        ref = tip
        wob = np.zeros(2)
        dyaw = 0.0
        if ph == "carry":
            high = np.array([sock[0], sock[1], 0.069])
            pdes, s = _ramp(S["pfrom"], high, t, 1.6)
            Rdes = expm(s * rotvec(S["Rdes"] @ S["Rfrom"].T)) @ S["Rfrom"]
            gain = 0.0 if s < 0.9 else 0.04
            ref = peg
            if el > 1.8:
                S["afrom"] = high
                _go("align", t)
        elif ph == "align":
            pdes, s = _ramp(S["afrom"], above, t, 0.8)
            Rdes = S["Rdes"]
            gain = 0.05
            exy = np.linalg.norm(tip[:2] - sock[:2])
            ok = (s >= 1.0 and exy < 0.0007 and abs(yerr) < 0.05 and axis[2] > 0.996
                  and np.linalg.norm(obs["peg_vel"]) < 0.01)
            S["n"] = S["n"] + 1 if ok else 0
            if S["n"] >= 8 or (el > 3.0 and exy < 0.0015) or el > 4.0:
                S["z"] = 0.0495
                S["stuck"] = 0
                _go("insert", t)
        else:
            # control the point of the peg axis at the mouth of the hole (the tip while above it)
            ref = tip + min(0.02, max(0.0, 0.02 - tip[2]) / max(0.8, axis[2])) * axis
            exy = np.linalg.norm(ref[:2] - sock[:2])
            inside = tip[2] < 0.017
            # descend only while the peg is not resting on something
            if peg[2] - S["z"] < 0.003:
                if inside or exy < 0.0012:
                    S["z"] = max(0.021, S["z"] - 0.0003)
                S["stuck"] = max(0, S["stuck"] - 2)
            else:
                S["stuck"] += 1
            pdes = np.array([sock[0], sock[1], S["z"]])
            if S["stuck"] > 12:
                # spiral and yaw dither to find the hole
                k = S["stuck"] - 12
                r = min(0.0016, 0.0003 + 0.000015 * k)
                ang = 2 * math.pi * 1.4 * k / 50
                wob = r * np.array([math.cos(ang), math.sin(ang)])
                dyaw = 0.06 * math.sin(2 * math.pi * 0.6 * k / 50)
            if S["stuck"] > 130:
                S["afrom"] = np.array([sock[0], sock[1], max(S["z"], peg[2]) + 0.008])
                S["cr"][:2] *= 0.5
                _go("align", t)
            Rdes = S["Rdes"]
            gain = 0.04
            if peg[2] < 0.0265 and np.linalg.norm(peg[:2] - sock[:2]) < 0.0025 and Rp[2, 2] > 0.99:
                S["seated"] = S.get("seated", 0) + 1
            else:
                S["seated"] = 0
            if S["seated"] > 8 or (t > 17.8 and peg[2] < 0.035):
                S["rpos"] = fk(S["qt"])[0] + S["model"]
                S["rR"] = fk(S["qt"])[1]
                _go("release", t)

        if S["phase"] != "release":
            # integrate the measured peg pose error into the command
            if gain > 0:
                S["cp"][:2] += gain * (pdes[:2] - ref[:2])
                # no vertical integration during insertion, so the push force stays bounded
                if ph != "insert":
                    S["cp"][2] += gain * (pdes[2] - peg[2])
                S["cp"] = np.clip(S["cp"], -0.035, 0.035)
                S["cr"] = S["cr"] + gain * rotvec(Rdes @ Rp.T)
                # the 5-DOF arm cannot tilt the tool about the radial axis: do not wind up there
                az = math.atan2(sock[1], sock[0] - 0.0388)
                er = np.array([math.cos(az), math.sin(az), 0.0])
                S["cr"] -= 0.9 * np.dot(S["cr"], er) * er
                S["cr"] = np.clip(S["cr"], -0.25, 0.25)
            Gt = _rz(dyaw) @ expm(S["cr"]) @ Rdes @ S["Rrel"].T
            pt = pdes + S["cp"] + np.append(wob, 0.0) - Gt @ S["prel"]
            S["qt"] = ik(pt - S["model"], Gt, S["qt"], 4)
    elif ph == "release":
        S["grip"] = min(32.0, S["grip"] + 1.0)
        x = S["rR"][:, 0]
        side = np.array([x[0], x[1], 0.0]) / max(1e-6, math.hypot(x[0], x[1]))
        back, _ = _ramp(np.zeros(3), -0.004 * side, t, 0.6)
        up = 0.0
        if el > 0.7:
            up = 0.06 * min(1.0, (el - 0.7) / 1.2)
        S["qt"] = ik(S["rpos"] + back + up * UP - S["model"], S["rR"], S["qt"], 4)

    cmd = 200 * (S["qt"] - LO) / (HI - LO) - 100 + S["nbias"]
    return [float(v) for v in np.clip(cmd, -100, 100)] + [float(S["grip"])]
