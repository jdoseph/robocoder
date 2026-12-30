"""SO-101 peg insertion: scripted state machine with own FK/IK and closed-loop
alignment from the observed peg pose."""
import math

import numpy as np

DT = 0.02

# kinematic chain (from the SO-101 MJCF): (body pos, body quat wxyz); joint axis = local z
CHAIN = [
    ((0.0388353, 0.0, 0.0624), (0.0, 0.0, 1.0, 0.0)),
    ((-0.0303992, -0.0182778, -0.0542), (0.5, -0.5, -0.5, -0.5)),
    ((-0.11257, -0.028, 0.0), (0.707107, 0.0, 0.0, 0.707107)),
    ((-0.1349, 0.0052, 0.0), (0.707107, 0.0, 0.0, -0.707107)),
    ((0.0, -0.0611, 0.0181), (0.0172091, -0.0172091, 0.706897, 0.706897)),
]
SITE = np.array([-0.0079, -0.000218, -0.0981274])
LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])

JAW_OFFSET = 0.0115   # peg centre relative to the ee site, along the jaw closing axis
OPEN = 40.0
CLOSED = 4.0


def quat_mat(q):
    w, x, y, z = np.asarray(q, float) / np.linalg.norm(q)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


MATS = [(np.array(p), quat_mat(q)) for p, q in CHAIN]


def fk(q):
    p = np.zeros(3)
    R = np.eye(3)
    for (bp, bR), a in zip(MATS, q):
        p = p + R @ bp
        R = R @ bR
        c, s = math.cos(a), math.sin(a)
        R = R @ np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
    return p + R @ SITE, R


def ik(pos, R_des, q0, iters=8):
    def res(q):
        p, R = fk(q)
        return np.concatenate([p - pos,
                               0.10 * (R[:, 2] - R_des[:, 2]),
                               0.04 * (R[:, 0] - R_des[:, 0])])

    q = np.clip(q0, LO, HI)
    for _ in range(iters):
        r = res(q)
        J = np.zeros((len(r), 5))
        for i in range(5):
            d = q.copy()
            d[i] += 1e-5
            J[:, i] = (res(d) - r) / 1e-5
        step = np.linalg.solve(J.T @ J + 1e-6 * np.eye(5), -J.T @ r)
        n = np.max(np.abs(step))
        if n > 0.3:
            step *= 0.3 / n
        q = np.clip(q + step, LO, HI)
        if n < 1e-5:
            break
    return q, float(np.linalg.norm(res(q)))


def rot_vec(w):
    th = float(np.linalg.norm(w))
    if th < 1e-9:
        return np.eye(3)
    k = np.asarray(w) / th
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + math.sin(th) * K + (1 - math.cos(th)) * K @ K


def down_R(psi, w=(0.0, 0.0)):
    c, s = math.cos(psi), math.sin(psi)
    R = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
    return rot_vec([w[0], w[1], 0.0]) @ R


def wrap90(a):
    return (a + math.pi / 4) % (math.pi / 2) - math.pi / 4


def yaw_of(quat):
    R = quat_mat(quat)
    # use the most horizontal body axis
    col = 0 if abs(R[2, 0]) <= abs(R[2, 1]) else 1
    return wrap90(math.atan2(R[1, col], R[0, col]))


def smooth(s):
    s = min(max(s, 0.0), 1.0)
    return s * s * s * (10 - 15 * s + 6 * s * s)


def to_norm(q):
    return (q - LO) / (HI - LO) * 200.0 - 100.0


S = {}


def reset(seed: int) -> None:
    S.clear()


def go(phase, t):
    S["phase"] = phase
    S["t0"] = t
    S["from_pos"] = S["cmd_pos"].copy()
    S["from_psi"] = S["psi"]
    S["count"] = 0


def plan_grasp(peg, socket, peg_yaw, sock_yaw, q):
    best = None
    delta = wrap90(sock_yaw - peg_yaw)
    for k in range(4):
        psi = peg_yaw + k * math.pi / 2
        cost = 0.0
        sols = []
        for target, a, z in ((peg, psi, 0.036), (peg, psi, 0.095), (socket, psi + delta, 0.085)):
            R = down_R(a)
            pos = np.array([target[0], target[1], z]) - JAW_OFFSET * R[:, 0]
            best_seed = None
            for roll in (-1.6, 0.0, 1.6):
                seed = np.array([-math.atan2(target[1], target[0] - 0.039), 0.0, 0.0, 1.4, roll])
                sol, err = ik(pos, R, seed, iters=60)
                c = err * 100 + 0.15 * abs(sol[4]) / 2.7
                if best_seed is None or c < best_seed[0]:
                    best_seed = (c, sol)
            cost += best_seed[0]
            sols.append(best_seed[1])
        if best is None or cost < best[0]:
            best = (cost, psi, sols)
    return best[1], best[2]


def control(obs: dict, t: float) -> list[float]:
    q = np.array(obs["q_rad"][:5], float)
    ee = np.array(obs["ee"], float)
    peg = np.array(obs["peg"], float)
    socket = np.array(obs["socket"], float)
    peg_R = quat_mat(obs["peg_quat"])
    peg_yaw = yaw_of(obs["peg_quat"])
    sock_yaw = yaw_of(obs["socket_quat"])
    grip_meas = float(obs["q"][5])

    model_ee, model_R = fk(q)

    if not S:
        psi, sols = plan_grasp(peg, socket, peg_yaw, sock_yaw, q)
        S.update(phase="approach", t0=t, psi=psi, from_psi=psi, q_ik=sols[1].copy(),
                 q_start=q.copy(), q_above=sols[1], int_q=np.zeros(5), bias=ee - model_ee,
                 cmd_pos=ee.copy(), from_pos=ee.copy(), grip=OPEN, count=0,
                 peg0=peg.copy(), corr=np.zeros(3), w=np.zeros(2), off=None,
                 q_cmd=q.copy(), retries=0)

    S["bias"] += 0.05 * (ee - model_ee - S["bias"])
    phase = S["phase"]
    el = t - S["t0"]
    q_des = None
    ki = 0.06

    def cart(pos, psi):
        S["cmd_pos"] = np.array(pos, float)
        S["psi"] = psi
        sol, _ = ik(S["cmd_pos"] - S["bias"], down_R(psi, S["w"]), S["q_ik"])
        S["q_ik"] = sol
        return sol

    def grasp_point(z):
        x_axis = down_R(S["psi"])[:, 0]
        return np.array([S["peg0"][0], S["peg0"][1], z]) - JAW_OFFSET * x_axis

    if phase == "approach":
        a = smooth(el / 1.5)
        q_des = S["q_start"] + a * (S["q_above"] - S["q_start"])
        S["q_ik"] = S["q_above"].copy()
        S["cmd_pos"] = fk(q_des)[0] + S["bias"]
        ki = 0.0 if el < 1.5 else 0.08
        if el > 2.0:
            go("descend", t)
    elif phase == "descend":
        a = smooth(el / 1.3)
        goal = grasp_point(0.036)
        q_des = cart(S["from_pos"] + a * (goal - S["from_pos"]), S["psi"])
        if el > 1.8:
            go("close", t)
    elif phase == "close":
        q_des = S["q_ik"]
        ki = 0.0
        S["grip"] = OPEN + (CLOSED - OPEN) * min(el / 0.6, 1.0)
        if el > 0.9:
            go("lift", t)
    elif phase == "lift":
        a = smooth(el / 1.0)
        goal = S["from_pos"].copy()
        goal[2] = 0.095
        q_des = cart(S["from_pos"] + a * (goal - S["from_pos"]), S["psi"])
        if el > 1.3:
            held = peg[2] > 0.055 and np.linalg.norm(peg - ee) < 0.04
            if held:
                S["off"] = ee - peg
                S["delta"] = wrap90(sock_yaw - peg_yaw)
                go("carry", t)
            elif S["retries"] < 2 and peg_R[2, 2] > 0.98 and peg[2] < 0.03:
                S["retries"] += 1
                S["peg0"] = peg.copy()
                S["grip"] = OPEN
                S["psi"] = peg_yaw + round((S["psi"] - peg_yaw) / (math.pi / 2)) * math.pi / 2
                go("reopen", t)
            else:
                S["off"] = ee - peg
                S["delta"] = wrap90(sock_yaw - peg_yaw)
                go("carry", t)
    elif phase == "reopen":
        S["grip"] = OPEN
        a = smooth(el / 1.0)
        goal = grasp_point(0.095)
        q_des = cart(S["from_pos"] + a * (goal - S["from_pos"]), S["psi"])
        if el > 1.2:
            go("descend", t)
    elif phase == "carry":
        a = smooth(el / 1.8)
        S["off"] += 0.2 * (ee - peg - S["off"])
        goal = np.array([socket[0], socket[1], 0.063]) + S["off"]
        pos = S["from_pos"] + a * (goal - S["from_pos"])
        # arc: stay high until near the socket
        pos[2] = S["from_pos"][2] + smooth((el - 0.9) / 0.9) * (goal[2] - S["from_pos"][2])
        q_des = cart(pos, S["from_psi"] + a * S["delta"])
        if el > 2.1:
            S["corr"] = np.zeros(3)
            S["peg_z"] = 0.058
            go("insert", t)
    elif phase == "insert":
        S["off"] += 0.2 * (ee - peg - S["off"])
        err_xy = socket[:2] - peg[:2]
        err_yaw = wrap90(sock_yaw - peg_yaw)
        axis = peg_R[:, 2]
        tilt = np.cross(axis, [0.0, 0.0, 1.0])
        S["corr"][:2] = np.clip(S["corr"][:2] + 0.04 * err_xy, -0.02, 0.02)
        S["psi"] += 0.04 * err_yaw
        S["w"] = np.clip(S["w"] + 0.02 * tilt[:2], -0.2, 0.2)
        aligned = (np.linalg.norm(err_xy) < 0.0009 and abs(err_yaw) < 0.05
                   and axis[2] > 0.995)
        loose = (np.linalg.norm(err_xy) < 0.0018 and abs(err_yaw) < 0.08)
        entered = peg[2] < 0.042 and np.linalg.norm(err_xy) < 0.0025
        S["count"] = S["count"] + 1 if aligned else 0
        if S["peg_z"] > 0.047:
            # hover above the hole until lined up
            if S["count"] > 8 or (el > 2.5 and loose):
                S["peg_z"] = 0.0465
        elif peg[2] - S["peg_z"] > 0.006 and not entered:
            # caught on the rim: back off and realign
            S["peg_z"] = 0.052
            S["count"] = 0
        elif loose or entered:
            S["peg_z"] = max(S["peg_z"] - 0.02 * DT, 0.0245)
        # height correction for servo sag (frozen while the peg is resting on something)
        err_z = S["peg_z"] - peg[2]
        if abs(err_z) < 0.005:
            S["corr"][2] = float(np.clip(S["corr"][2] + 0.04 * err_z, -0.008, 0.008))
        z = S["peg_z"] + S["off"][2] + S["corr"][2]
        pos = np.array([socket[0] + S["off"][0] + S["corr"][0],
                        socket[1] + S["off"][1] + S["corr"][1], z])
        q_des = cart(pos, S["psi"])
        if (peg[2] < 0.0275 and S["peg_z"] < 0.027) or (el > 9.0 and peg[2] < 0.04):
            go("release", t)
    elif phase == "release":
        q_des = S["q_ik"]
        ki = 0.0
        S["grip"] = CLOSED + (OPEN - CLOSED) * min(el / 0.7, 1.0)
        if el > 0.9:
            S["x_axis"] = model_R[:, 0].copy()
            go("clear", t)
    elif phase == "clear":
        # move the fixed jaw away from the peg, then go straight up
        a = smooth(el / 0.5)
        x_axis = S["x_axis"]
        side = np.array([x_axis[0], x_axis[1], 0.0])
        q_des = cart(S["from_pos"] - a * 0.005 * side, S["psi"])
        if el > 0.6:
            go("retreat", t)
    else:
        a = smooth(el / 1.2)
        goal = S["from_pos"].copy()
        goal[2] = 0.11
        q_des = cart(S["from_pos"] + a * (goal - S["from_pos"]), S["psi"])
        ki = 0.02

    # integral action against gravity sag and friction
    err = q_des - q
    if ki > 0:
        S["int_q"] = np.clip(S["int_q"] + ki * np.where(np.abs(err) < 0.15, err, 0.0), -0.15, 0.15)
    cmd = np.clip(q_des + S["int_q"], LO, HI)
    out = to_norm(cmd)
    return [float(v) for v in out] + [float(S["grip"])]
