"""SO-101 peg insertion: own FK/IK plus closed-loop servoing on the observed peg pose."""
import math
import numpy as np

LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385, -0.174533])
HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121, 1.74533])
DT = 0.02


def _rpy(r, p, y):
    cr, sr, cp, sp, cy, sy = math.cos(r), math.sin(r), math.cos(p), math.sin(p), math.cos(y), math.sin(y)
    return np.array([[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
                     [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
                     [-sp, cp * sr, cp * cr]])


def _tf(xyz, rpy):
    T = np.eye(4)
    T[:3, :3] = _rpy(*rpy)
    T[:3, 3] = xyz
    return T


CHAIN = [
    _tf((0.0388353, 0.0, 0.0624), (3.14159265, 0.0, -3.14159265)),
    _tf((-0.0303992, -0.0182778, -0.0542), (-1.5707963, -1.5707963, 0.0)),
    _tf((-0.11257, -0.028, 0.0), (0.0, 0.0, 1.5707963)),
    _tf((-0.1349, 0.0052, 0.0), (0.0, 0.0, -1.5707963)),
    _tf((0.0, -0.0611, 0.0181), (1.5707963, 0.0486795, 3.14159265)),
]
TOOL = _tf((-0.0079, -0.000218121, -0.0981274), (0.0, 3.14159265, 0.0))


def fk(q):
    """Return tip position, tool pointing axis, jaw closing axis (gripper +x)."""
    T = np.eye(4)
    for i in range(5):
        c, s = math.cos(q[i]), math.sin(q[i])
        Rz = np.array([[c, -s, 0, 0], [s, c, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1.0]])
        T = T @ CHAIN[i] @ Rz
    R = T[:3, :3]
    p = (T @ TOOL)[:3, 3]
    return p, -R[:, 2], R[:, 0]


def _resid(q, pos, axis, yaw):
    p, a, x = fk(q)
    return np.concatenate([p - pos, 0.08 * (a - axis),
                           0.05 * (x[:2] - np.array([math.cos(yaw), math.sin(yaw)]))])


def ik(pos, yaw, q0, axis=(0.0, 0.0, -1.0), iters=4):
    q = np.array(q0[:5], float)
    axis = np.asarray(axis, float)
    axis = axis / np.linalg.norm(axis)
    for _ in range(iters):
        r = _resid(q, pos, axis, yaw)
        J = np.empty((len(r), 5))
        for j in range(5):
            dq = q.copy()
            dq[j] += 1e-5
            J[:, j] = (_resid(dq, pos, axis, yaw) - r) / 1e-5
        step = np.linalg.solve(J.T @ J + 2e-6 * np.eye(5), -J.T @ r)
        n = np.max(np.abs(step))
        if n > 0.3:
            step *= 0.3 / n
        q = np.clip(q + step, LO[:5], HI[:5])
    return q


def solve_global(pos, yaw):
    best = None
    pan = -math.atan2(pos[1], pos[0] - 0.0388)
    for seed in ([pan, 0.0, 0.0, 1.5, yaw + pan - 1.57], [pan, -0.3, 0.5, 1.3, 0.0],
                 [pan, 0.2, -0.3, 1.6, 1.57], [pan, -0.3, 0.5, 1.3, -1.57]):
        q = ik(pos, yaw, np.clip(seed, LO[:5], HI[:5]), iters=30)
        c = np.linalg.norm(_resid(q, pos, np.array([0, 0, -1.0]), yaw))
        score = c + 0.0005 * abs(q[4])
        if best is None or score < best[0]:
            best = (score, q, c)
    return best[1], best[2]


def yaw_of(quat):
    w, x, y, z = quat
    return math.atan2(2 * (x * y + w * z), 1 - 2 * (y * y + z * z))


def up_of(quat):
    w, x, y, z = quat
    return np.array([2 * (x * z + w * y), 2 * (y * z - w * x), 1 - 2 * (x * x + y * y)])


def wrap90(a):
    return (a + math.pi / 4) % (math.pi / 2) - math.pi / 4


S = {}


def reset(seed: int) -> None:
    S.clear()


def go(phase):
    S["phase"] = phase
    S["n"] = 0
    print("phase", phase, "t=%.2f" % S.get("t", 0.0), "peg", np.round(S.get("peg", 0), 4),
          "ee_err", np.round(S.get("fkoff", 0), 4))


def toward(target, speed):
    d = target - S["ref"]
    n = np.linalg.norm(d)
    step = speed * DT
    S["ref"] = target.copy() if n <= step else S["ref"] + d * step / n
    return n <= step


def turn(target, rate=1.5):
    d = target - S["yaw"]
    S["yaw"] += max(-rate * DT, min(rate * DT, d))


def plan_grasp(obs):
    peg = np.array(obs["peg"], float)
    sock = np.array(obs["socket"], float)
    py = yaw_of(obs["peg_quat"])
    delta = wrap90(yaw_of(obs["socket_quat"]) - py)
    best = None
    for k in range(4):
        psi = py + k * math.pi / 2
        psi = math.atan2(math.sin(psi), math.cos(psi))
        x = np.array([math.cos(psi), math.sin(psi), 0])
        pos = np.array([peg[0], peg[1], 0.09]) - S["off"] * x
        q, c = solve_global(pos, psi)
        x2 = np.array([math.cos(psi + delta), math.sin(psi + delta), 0])
        q2, c2 = solve_global(np.array([sock[0], sock[1], 0.07]) - S["off"] * x2, psi + delta)
        score = 20 * (c + c2) + 0.15 * (abs(q[4]) + abs(q2[4])) + abs(q[4] - q2[4]) * 0.1
        if best is None or score < best[0]:
            best = (score, psi, q, pos)
    S["psi"], S["qgoal"], S["pre"] = best[1], best[2], best[3]
    S["delta"] = delta
    S["peg0"] = peg.copy()


def command(q5, grip_norm, qm):
    # integral compensation of servo sag / model offsets in joint space
    err = q5 - qm[:5]
    if np.max(np.abs(q5 - S["qlast"])) < 0.02:
        S["bias"] = np.clip(S["bias"] + 0.03 * np.where(np.abs(err) < 0.12, err, 0), -0.07, 0.07)
    S["qlast"] = q5.copy()
    a = (q5 + S["bias"] - LO[:5]) / (HI[:5] - LO[:5]) * 200 - 100
    return [float(v) for v in np.clip(a, -100, 100)] + [float(grip_norm)]


def control(obs: dict, t: float) -> list[float]:
    qm = np.array(obs["q_rad"], float)
    peg = np.array(obs["peg"], float)
    sock = np.array(obs["socket"], float)
    ee = np.array(obs["ee"], float)
    up = up_of(obs["peg_quat"])
    contacts = obs["peg_contacts"]
    S["t"], S["peg"] = t, peg
    p_fk = fk(qm)[0]
    if "phase" not in S:
        S.update(off=0.011, n=0, grip=35.0, bias=np.zeros(5), fkoff=ee - p_fk, tries=0,
                 q_cmd=qm[:5].copy(), qlast=qm[:5].copy(), q_start=qm[:5].copy())
        plan_grasp(obs)
        S["home"], S["psi0"] = peg.copy(), S["psi"]
        S["redo"], S["pending"] = False, False
        go("approach")
    S["fkoff"] = 0.9 * S["fkoff"] + 0.1 * np.clip(ee - p_fk, -0.03, 0.03)
    S["n"] += 1
    ph, n = S["phase"], S["n"]
    axis = np.array([0.0, 0.0, -1.0])
    grip = S["grip"]
    dyaw = 0.0

    if ph == "approach":
        fast = S["redo"]
        dur = max(0.6 if fast else 1.0, np.max(np.abs(S["qgoal"] - S["q_start"])) / (2.2 if fast else 1.3))
        s = min(1.0, n * DT / dur)
        s = s * s * (3 - 2 * s)
        q = S["q_start"] + s * (S["qgoal"] - S["q_start"])
        if n * DT > dur + (0.14 if fast else 0.35):
            S["ref"], S["yaw"], S["q_cmd"] = S["pre"].copy(), S["psi"], q.copy()
            go("descend")
        return command(q, grip, qm)

    x = np.array([math.cos(S["yaw"]), math.sin(S["yaw"]), 0.0])

    if ph == "descend":
        base = S["peg0"] if S["ref"][2] < 0.065 else peg
        goal = np.array([base[0], base[1], 0.036]) - S["off"] * x
        if S["ref"][2] > 0.062:
            goal_now = np.array([goal[0], goal[1], 0.06])
        else:
            goal_now = goal
        done = toward(goal_now, 0.095 if S["redo"] else 0.07) and goal_now[2] < 0.05
        hit = (contacts[0] > 0 or contacts[1] > 0) and (
            np.linalg.norm(peg[:2] - S["peg0"][:2]) > 0.002 or up[2] < 0.997)
        if hit and S["tries"] < 3 and up[2] > 0.95:
            S["off"] += 0.004 if contacts[0] > 0 else -0.004
            S["tries"] += 1
            go("retreat")
        elif done:
            S["settle"] = S.get("settle", 0) + 1
            if S["settle"] > (9 if S["redo"] else 15):
                S["settle"] = 0
                go("close")
    elif ph == "retreat":
        if toward(np.array([S["ref"][0], S["ref"][1], 0.09]), 0.08):
            S["peg0"] = peg.copy()
            S["psi"] = S["yaw"] = S["yaw"] + wrap90(yaw_of(obs["peg_quat"]) - S["yaw"])
            S["grip"] = 35.0
            go("descend")
    elif ph == "close":
        S["grip"] = grip = max(0.0, S["grip"] - (55 if S["redo"] else 40) * DT)
        both = contacts[0] > 0 and contacts[1] > 0
        S["both"] = S.get("both", 0) + 1 if both else 0
        if S["both"] > 12:
            # squeeze harder on a retry so the peg pivots less between the jaws
            S["grip"] = grip = max(0.0, float(obs["q"][5]) - (14.0 if S["redo"] else 8.0))
            S["corr"] = S["ref"] - peg
            S["ref"] = peg.copy()
            S["delta"] = wrap90(yaw_of(obs["socket_quat"]) - yaw_of(obs["peg_quat"]))
            S["yawgoal"] = S["yaw"] + S["delta"]
            S["tilt"] = np.zeros(2)
            S["both"] = 0
            go("lift")
        elif S["grip"] <= 0.0 and n * DT > 1.4:
            S["off"] += -0.003 if S["tries"] % 2 == 0 else 0.006
            S["tries"] += 1
            go("retreat")

    if ph in ("lift", "carry", "align", "insert"):
        # here ref is the desired PEG position; corr maps it to the tip command
        S["lost"] = S.get("lost", 0) + 1 if (contacts[0] == 0 and contacts[1] == 0) else 0
        if S["lost"] > 20 and np.linalg.norm(peg - ee) > 0.03:
            S["lost"] = 0
            S["ref"] = ee.copy()
            S["peg0"] = peg.copy()
            S["psi"] = S["yaw"]
            go("retreat")
            ph = "retreat"
        # jammed (usually tilted in the jaws): stand the peg back on the table and regrasp, once
        jammed = (not S["redo"] and peg[2] > 0.03 and t < 11.0 and
                  ((ph == "insert" and n * DT > 2.0) or (ph in ("align", "insert") and t > 8.0)))
        if jammed:
            S["redo"] = S["pending"] = True
            S["ref"] = S["ref"] + S["corr"]
            go("bup")
            ph = "bup"
        yerr = wrap90(yaw_of(obs["socket_quat"]) - yaw_of(obs["peg_quat"]))
        xyerr = np.linalg.norm(peg[:2] - sock[:2])
        if ph == "lift":
            if toward(np.array([S["ref"][0], S["ref"][1], 0.082]), 0.08) and n * DT > 0.8:
                go("carry")
        elif ph == "carry":
            turn(S["yawgoal"], 1.2)
            done = toward(np.array([sock[0], sock[1], 0.078]), 0.12)
            if done and n * DT > 0.8 and xyerr < 0.01:
                go("align")
        elif ph == "align":
            toward(np.array([sock[0], sock[1], 0.053]), 0.05)
            ok = (xyerr < 0.0008 and abs(yerr) < 0.035 and abs(peg[2] - 0.053) < 0.004
                  and math.hypot(up[0], up[1]) < 0.04
                  and np.linalg.norm(obs["peg_vel"]) < 0.02)
            S["ok"] = S.get("ok", 0) + 1 if ok else 0
            if S["ok"] > 8 or (n * DT > 2.5 and xyerr < 0.0015 and abs(yerr) < 0.07):
                S["ok"] = 0
                # lag0: steady height offset between peg and reference before descending
                S["lag0"] = float(np.clip(peg[2] - S["ref"][2], -0.005, 0.005))
                S["corr0"] = S["corr"].copy()
                S["search"], S["stuck"] = 0.0, 0
                go("insert")
        elif ph == "insert":
            outside = peg[2] > 0.042
            touching = outside and peg[2] - S["ref"][2] - S["lag0"] > 0.0025
            toward(np.array([sock[0], sock[1], 0.0245]), 0.025)
            # press only lightly: the reference may not run far below a caught peg
            S["ref"][2] = max(S["ref"][2], min(0.053, peg[2] - S["lag0"] - 0.005))
            if touching:
                S["search"] += DT
            S["stuck"] = S["stuck"] + 1 if outside and S["search"] > 0 else 0
            if S["stuck"] > 130:
                S["ref"][2] = 0.055
                S["corr"] = S["corr0"].copy()
                go("align")
            elif (peg[2] < 0.0272 and S["ref"][2] < 0.0247) or (n * DT > 2.5 and peg[2] < 0.03):
                S["ref"] = ee.copy()
                go("open")

        if S["phase"] in ("lift", "carry", "align", "insert"):
            gain = {"lift": 0.0, "carry": 0.02, "align": 0.05, "insert": 0.04}[S["phase"]]
            e = S["ref"] - peg
            # no windup while the carry reference is still travelling
            if S["phase"] == "carry" and np.linalg.norm(S["ref"][:2] - sock[:2]) > 0.001:
                gain = 0.0
            # peg caught on the socket rim: freeze the integrators so they do not wind up
            caught = (S["phase"] == "insert" and peg[2] > 0.042
                      and peg[2] - S["ref"][2] - S["lag0"] > 0.0025)
            if not caught:
                if S["phase"] == "insert":
                    e = np.clip(e, -0.003, 0.003)
                S["corr"] = S["corr"] + gain * e
            S["corr"][:2] = np.clip(S["corr"][:2], -0.06, 0.06)
            if S["phase"] == "insert":
                S["corr"] = S["corr0"] + np.clip(S["corr"] - S["corr0"], -0.005, 0.005)
            if S["phase"] in ("align", "insert"):
                S["yaw"] += 0.04 * max(-0.2, min(0.2, yerr))
                if peg[2] > 0.035 and not caught:
                    S["tilt"] = np.clip(S["tilt"] + 0.02 * up[:2], -0.25, 0.25)
            axis = np.array([S["tilt"][0], S["tilt"][1], -1.0])
            pos = S["ref"] + S["corr"]
            if S["phase"] == "insert" and peg[2] > 0.042 and S["search"] > 0:
                # search for the hole: widening circle plus a small yaw dither
                ts = S["search"]
                r = min(0.0025, 0.0004 + 0.0012 * ts)
                pos = pos + r * np.array([math.cos(7.5 * ts), math.sin(7.5 * ts), 0.0])
                dyaw = 0.05 * math.sin(4.3 * ts)
        else:
            if S["phase"] == "open":
                S["axis"] = np.array([S["tilt"][0], S["tilt"][1], -1.0])
            pos = S["ref"].copy()
    elif ph == "open":
        axis = S["axis"]
        S["grip"] = grip = min(30.0, S["grip"] + (65 if S["redo"] else 35) * DT)
        pos = S["ref"].copy()
        if S["grip"] >= 30.0:
            S["leave"] = S["ref"] - 0.004 * x
            go("leave")
    elif ph == "leave":
        axis = S["axis"]
        toward(S["leave"], 0.015)
        pos = S["ref"].copy()
        if n * DT > (0.28 if S["redo"] else 0.4):
            S["leave"] = np.array([S["ref"][0], S["ref"][1], 0.1])
            go("up")
    elif ph == "up":
        axis = S["axis"]
        arrived = toward(S["leave"], 0.13 if S["pending"] else 0.06)
        pos = S["ref"].copy()
        if arrived and S["pending"]:
            S["pending"] = False
            plan_grasp(obs)
            S["q_start"] = S["q_cmd"].copy()
            S["grip"] = grip = 35.0
            S["ok"], S["both"], S["lost"], S["settle"], S["tries"] = 0, 0, 0, 0, 0
            go("approach")
    elif ph in ("bup", "bmove", "bdown"):
        # carry the peg back to where it first stood and set it down
        S["tilt"] = S["tilt"] * 0.95
        axis = np.array([S["tilt"][0], S["tilt"][1], -1.0])
        home = S["home"]
        tip = np.array([home[0], home[1], 0.036]) - S["off"] * x
        if ph == "bup":
            if toward(np.array([S["ref"][0], S["ref"][1], 0.095]), 0.14):
                go("bmove")
        elif ph == "bmove":
            turn(S["psi0"], 2.0)
            if toward(np.array([tip[0], tip[1], 0.08]), 0.22):
                go("bdown")
        elif toward(tip, 0.1):
            S["settle"] = S.get("settle", 0) + 1
            if S["settle"] > 10:
                S["settle"] = 0
                S["tilt"] = np.zeros(2)
                S["axis"] = np.array([0.0, 0.0, -1.0])
                go("open")
        pos = S["ref"].copy()
    else:
        # on the step that switches to "lift", ref already means the peg position
        pos = S["ref"] + S["corr"] if S["phase"] == "lift" else S["ref"].copy()

    if S["phase"] in ("open", "leave", "up") and "axis" in S:
        axis = S["axis"]
    q = ik(pos - S["fkoff"], S["yaw"] + dyaw, S["q_cmd"], axis=axis)
    S["q_cmd"] = q
    return command(q, S["grip"], qm)
