import math
import numpy as np

# SO-101 kinematic chain (body pos, body quat wxyz); every joint is about local z.
CHAIN = [
    ((0.0388353, 0.0, 0.0624), (0.0, 0.0, 1.0, 0.0)),
    ((-0.0303992, -0.0182778, -0.0542), (0.5, -0.5, -0.5, -0.5)),
    ((-0.11257, -0.028, 0.0), (0.707107, 0.0, 0.0, 0.707107)),
    ((-0.1349, 0.0052, 0.0), (0.707107, 0.0, 0.0, -0.707107)),
    ((0.0, -0.0611, 0.0181), (0.0172091, -0.0172091, 0.706897, 0.706897)),
]
SITE = np.array([-0.0079, -0.000218121, -0.0981274])
LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])


def quat_mat(q):
    w, x, y, z = np.array(q, float) / np.linalg.norm(q)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])


LINKS = [(np.array(p), quat_mat(q)) for p, q in CHAIN]
# correction of the model, estimated from the observed `ee` (gripper-frame tip offset)
tip_fix = np.zeros(3)


def fk(q):
    R = np.eye(3)
    p = np.zeros(3)
    for (tp, tR), a in zip(LINKS, q):
        p = p + R @ tp
        R = R @ tR
        c, s = math.cos(a), math.sin(a)
        R = R @ np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    return p + R @ (SITE + tip_fix), R


def residual(q, pos, psi):
    p, R = fk(q)
    c = np.array([math.cos(psi), math.sin(psi), 0.0])
    return np.concatenate([p - pos, 0.06 * (-R[:, 2] - np.array([0.0, 0.0, -1.0])), 0.04 * (R[:, 0] - c)])


def ik(pos, psi, q0, iters):
    q = np.array(q0, float)
    for _ in range(iters):
        r = residual(q, pos, psi)
        J = np.zeros((len(r), 5))
        for i in range(5):
            d = q.copy()
            d[i] += 1e-5
            J[:, i] = (residual(d, pos, psi) - r) / 1e-5
        step = np.linalg.solve(J.T @ J + 2e-5 * np.eye(5), -J.T @ r)
        n = np.linalg.norm(step)
        if n > 0.4:
            step *= 0.4 / n
        q = np.clip(q + step, LO, HI)
    return q, float(np.linalg.norm(residual(q, pos, psi)))


def best_grasp(pos, yaw, avoid=None):
    """Pick the face pair (yaw + k*90 deg) giving the most comfortable top-down IK."""
    pan = -math.atan2(pos[1], pos[0] - 0.0388)
    best = None
    for k in range(4):
        psi = yaw + k * math.pi / 2
        for roll in (-1.57, 0.0, 1.57):
            q, e = ik(pos, psi, [pan, -0.2, 0.2, 1.5, roll], 25)
            cost = e + 0.002 * abs(q[4])
            if avoid is not None:
                # on a re-pick next to the base cube, keep the jaws from closing across it
                d = avoid[:2] - pos[:2]
                n = np.linalg.norm(d)
                if n < 0.06:
                    cost += 0.02 * abs(d[0] * math.cos(psi) + d[1] * math.sin(psi)) / max(n, 1e-6)
            if best is None or cost < best[0]:
                best = (cost, psi, q, e)
    return best[1], best[2]


def yaw_of(quat):
    w, x, y, z = quat
    return math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


def smooth(s):
    s = min(max(s, 0.0), 1.0)
    return s * s * s * (10 - 15 * s + 6 * s * s)


S = {}


def reset(seed: int) -> None:
    S.clear()
    tip_fix[:] = 0.0


def go(phase, t):
    S["phase"] = phase
    S["t0"] = t
    S.pop("from", None)


def can_retry(t):
    return S["tries"] < 2 and t < 12.0


def retry(t):
    S["tries"] += 1
    S["corr"] = np.zeros(3)
    # compress the remaining phases to fit the time that is left
    S["speed"] = min(0.75, max(0.55, (17.5 - t) / 13.0))
    go("retreat", t)


def stacked(obs, A, B):
    return (math.hypot(A[0] - B[0], A[1] - B[1]) < 0.015 and abs(A[2] - B[2] - 0.025) < 0.004
            and obs["cube_ab_contact"] > 0)


def control(obs: dict, t: float) -> list[float]:
    q = np.array(obs["q_rad"], float)[:5]
    meas = np.array(obs["q"], float)
    ee = np.array(obs["ee"], float)
    A = np.array(obs["cube_a"], float)
    B = np.array(obs["cube_b"], float)

    if "phase" not in S:
        p, R = fk(q)
        err = ee - p
        print("so101 fk error at start [m]:", np.round(err, 4).tolist())
        if np.linalg.norm(err) < 0.02:
            tip_fix[:] = R.T @ err
        S.update(integ=np.zeros(5), corr=np.zeros(3), qdes=q.copy(), grip=45.0, tries=0, speed=0.9,
                 A=A.copy(), B=B.copy())
        go("approach", t)

    # slow filtering of the model correction (sensor noise on q_rad)
    p, R = fk(q)
    tip_fix[:] += 0.02 * (R.T @ (ee - p))
    tip_fix[:] = np.clip(tip_fix, -0.012, 0.012)

    ph = S["phase"]
    tau = (t - S["t0"]) / S["speed"]
    held = obs["cube_a_contacts"][0] > 0 or obs["cube_a_contacts"][1] > 0
    new = "from" not in S

    if ph == "retreat":
        # go straight up from wherever we are before moving sideways again
        if new:
            S["from"], R0 = fk(S["qdes"])
            S["psi_up"] = math.atan2(R0[1, 0], R0[0, 0])
        S["grip"] = 45.0
        top = np.array([S["from"][0], S["from"][1], max(S["from"][2], 0.09)])
        target = S["from"] + smooth(tau / 0.7) * (top - S["from"])
        S["qdes"], _ = ik(target, S["psi_up"], S["qdes"], 3)
        if tau > 0.8:
            go("approach", t)

    elif ph == "approach":
        if new:
            S["A"] = A.copy()
            psi, qseed = best_grasp(np.array([A[0], A[1], 0.03]), yaw_of(obs["cube_a_quat"]), B)
            c = np.array([math.cos(psi), math.sin(psi), 0.0])
            S["psi"] = psi
            # grasp height follows the cube (it may be resting on the base cube on a re-pick)
            S["pick"] = np.array([A[0], A[1], 0.0]) - 0.0145 * c + np.array([0, 0, max(A[2], 0.0125) - 0.005])
            above = S["pick"] + np.array([0, 0, 0.065])
            S["qgoal"], _ = ik(above, psi, qseed, 30)
            S["from"] = S["qdes"].copy()
        S["grip"] = 45.0
        S["qdes"] = S["from"] + smooth(tau / 1.4) * (S["qgoal"] - S["from"])
        if tau > 1.8:
            go("descend", t)

    elif ph == "descend":
        if new:
            S["from"] = S["pick"] + np.array([0, 0, 0.065])
        s = smooth(tau / 1.2)
        target = S["from"] + s * (S["pick"] - S["from"])
        if tau > 0.6:
            e = target - ee
            e[2] *= 0.7
            S["corr"] = np.clip(S["corr"] + 0.025 * e, -0.02, 0.02)
        S["qdes"], _ = ik(target + S["corr"], S["psi"], S["qdes"], 3)
        # close once the tip has converged; allow extra time if it has not
        d = S["pick"] - ee
        converged = math.hypot(d[0], d[1]) < 0.0035 and abs(d[2]) < 0.005
        if (tau > 1.6 and converged) or tau > 2.4:
            go("close", t)

    elif ph == "close":
        if new:
            S["from"] = S["pick"].copy()
        S["grip"] = max(0.0, 45.0 - 60.0 * tau)
        if tau > 1.2:
            # a missed grasp shows in the contacts, so there is no need to lift first
            both = obs["cube_a_contacts"][0] > 0 and obs["cube_a_contacts"][1] > 0
            if not both and can_retry(t):
                retry(t)
            else:
                go("lift", t)

    elif ph == "lift":
        if new:
            S["from"] = S["pick"] + S["corr"]
            S["corr"] = np.zeros(3)
        S["grip"] = 0.0
        target = S["from"] + np.array([0, 0, 0.09 * smooth(tau / 1.0)])
        S["qdes"], _ = ik(target, S["psi"], S["qdes"], 3)
        if tau > 1.2:
            if A[2] > 0.045:
                go("carry", t)
            elif can_retry(t):
                retry(t)
            else:
                go("carry", t)

    elif ph == "carry":
        if new:
            p0, R0 = fk(S["qdes"])
            S["from"] = p0
            S["B"] = B.copy()
            dyaw = yaw_of(obs["cube_b_quat"]) - yaw_of(obs["cube_a_quat"])
            base = S["psi"] + dyaw
            pan = -math.atan2(B[1], B[0] - 0.0388)
            best = None
            for k in range(4):
                psi = base + k * math.pi / 2
                goal = np.array([B[0], B[1], 0.10])
                qg, e = ik(goal, psi, [pan, -0.2, 0.2, 1.5, 0.0], 30)
                cost = e + 0.002 * abs(qg[4])
                if best is None or cost < best[0]:
                    best = (cost, psi, qg)
            psi = best[1]
            c = np.array([math.cos(psi), math.sin(psi), 0.0])
            S["psi_place"] = psi
            S["psi_from"] = S["psi"]
            S["place"] = np.array([B[0], B[1], 0.0]) - 0.0137 * c + np.array([0, 0, 0.034])
        S["grip"] = 0.0
        a, b = S["from"], np.array([S["place"][0], S["place"][1], 0.10])
        s = smooth(tau / 2.2)
        # interpolate in cylindrical coordinates about the pan axis
        ra, rb = math.hypot(a[0] - 0.0388, a[1]), math.hypot(b[0] - 0.0388, b[1])
        ta, tb = math.atan2(a[1], a[0] - 0.0388), math.atan2(b[1], b[0] - 0.0388)
        r, th = ra + s * (rb - ra), ta + s * (tb - ta)
        target = np.array([0.0388 + r * math.cos(th), r * math.sin(th), a[2] + s * (b[2] - a[2])])
        dpsi = (S["psi_place"] - S["psi_from"] + math.pi) % (2 * math.pi) - math.pi
        S["qdes"], _ = ik(target, S["psi_from"] + s * dpsi, S["qdes"], 4)
        if not held and A[2] < 0.03 and can_retry(t):
            retry(t)  # dropped on the way
        elif tau > 2.6:
            go("lower", t)

    elif ph == "lower":
        if new:
            S["from"] = np.array([S["place"][0], S["place"][1], 0.10])
            S["corr"] = np.zeros(3)
        S["grip"] = 0.0
        s = smooth(tau / 1.8)
        goal_a = np.array([B[0], B[1], B[2] + 0.0255])
        target = S["from"] + s * (S["place"] - S["from"])
        # servo the observed cube onto the base cube
        if tau > 0.4 and A[2] > 0.03:
            e = goal_a + np.array([0, 0, (1 - s) * (0.10 - S["place"][2])]) - A
            gain = np.array([0.025, 0.025, 0.02])
            S["corr"] = np.clip(S["corr"] + gain * e, -0.03, 0.03)
        S["qdes"], _ = ik(target + S["corr"], S["psi_place"], S["qdes"], 3)
        settled = (math.hypot(A[0] - B[0], A[1] - B[1]) < 0.006
                   and obs["cube_ab_contact"] > 0 and A[2] - B[2] < 0.0270)
        aligned = math.hypot(A[0] - B[0], A[1] - B[1]) < 0.011
        if not held and obs["cube_ab_contact"] == 0 and A[2] < 0.03 and can_retry(t):
            retry(t)  # dropped beside the base cube
        # do not let go while the cube is still in the air, if there is time to keep lowering
        elif ((tau > 2.0 and settled) or (tau > 3.5 and aligned and obs["cube_ab_contact"] > 0)
              or (tau > 4.5 and (obs["cube_ab_contact"] > 0 or t > 14.0)) or tau > 6.0):
            go("open", t)

    elif ph == "open":
        if new:
            S["from"] = S["qdes"].copy()
        S["grip"] = min(38.0, 36.0 * tau)
        if tau > 1.0:
            go("back", t)

    elif ph == "back":
        if new:
            p0, _ = fk(S["qdes"])
            S["from"] = p0
        S["grip"] = 38.0
        c = np.array([math.cos(S["psi_place"]), math.sin(S["psi_place"]), 0.0])
        target = S["from"] - 0.006 * smooth(tau / 0.5) * c
        target[2] += 0.08 * smooth((tau - 0.5) / 1.2)
        S["qdes"], _ = ik(target, S["psi_place"], S["qdes"], 3)
        if tau > 1.7 and not stacked(obs, A, B) and can_retry(t):
            retry(t)  # the stack did not stay: pick the cube up again

    # joint integral action against gravity sag
    e = S["qdes"] - q
    if S["phase"] not in ("close", "open"):
        S["integ"] = np.clip(S["integ"] + 0.03 * np.clip(e, -0.08, 0.08), -0.12, 0.12)
    cmd = S["qdes"] + S["integ"]
    u = (cmd - LO) / (HI - LO) * 200.0 - 100.0
    u = np.clip(u, meas[:5] - 13.0, meas[:5] + 13.0)
    g = float(np.clip(S["grip"], meas[5] - 11.0, meas[5] + 11.0))
    return [float(x) for x in np.clip(u, -100, 100)] + [max(0.0, min(100.0, g))]
