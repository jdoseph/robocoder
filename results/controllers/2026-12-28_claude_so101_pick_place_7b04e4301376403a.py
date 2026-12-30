"""Scripted pick-and-place for the SO-101: own FK + damped least squares IK."""
import math

import numpy as np


def _rpy(r, p, y):
    cr, sr = math.cos(r), math.sin(r)
    cp, sp = math.cos(p), math.sin(p)
    cy, sy = math.cos(y), math.sin(y)
    rz = np.array([[cy, -sy, 0], [sy, cy, 0], [0, 0, 1.0]])
    ry = np.array([[cp, 0, sp], [0, 1.0, 0], [-sp, 0, cp]])
    rx = np.array([[1.0, 0, 0], [0, cr, -sr], [0, sr, cr]])
    return rz @ ry @ rx


# (translation, rotation) of each arm joint frame relative to its parent
CHAIN = [
    (np.array([0.0388353, 0.0, 0.0624]), _rpy(math.pi, 0.0, -math.pi)),
    (np.array([-0.0303992, -0.0182778, -0.0542]), _rpy(-math.pi / 2, -math.pi / 2, 0.0)),
    (np.array([-0.11257, -0.028, 0.0]), _rpy(0.0, 0.0, math.pi / 2)),
    (np.array([-0.1349, 0.0052, 0.0]), _rpy(0.0, 0.0, -math.pi / 2)),
    (np.array([0.0, -0.0611, 0.0181]), _rpy(math.pi / 2, 0.0486795, math.pi)),
]
TIP = np.array([-0.0079, -0.000218, -0.0981274])
LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])
HALF = (HI - LO) / 2
DOWN = np.array([0.0, 0.0, -1.0])
TIP_Z = 0.008       # fixed-jaw tip height while grasping
OPEN = 55.0


def fk(q):
    """Return (tip position, gripper rotation)."""
    p = np.zeros(3)
    R = np.eye(3)
    for (t, Ro), a in zip(CHAIN, q):
        p = p + R @ t
        c, s = math.cos(a), math.sin(a)
        R = R @ Ro @ np.array([[c, -s, 0], [s, c, 0], [0, 0, 1.0]])
    return p + R @ TIP, R


def ik(target, offset, jaw, seed, iters=60, wd=0.05, wj=0.025):
    """Place the gripper-frame point tip + R@offset at target, tool down, x axis along jaw."""
    def res(q):
        p, R = fk(q)
        return np.concatenate([p + R @ offset - target,
                               wd * (-R[:, 2] - DOWN),
                               wj * (R[:, 0] - jaw)])

    q = np.clip(np.array(seed, float), LO, HI)
    r = res(q)
    lam = 1e-4
    for _ in range(iters):
        J = np.empty((9, 5))
        for i in range(5):
            dq = q.copy()
            dq[i] += 1e-5
            J[:, i] = (res(dq) - r) / 1e-5
        step = np.linalg.solve(J.T @ J + lam * np.eye(5), -J.T @ r)
        qn = np.clip(q + step, LO, HI)
        rn = res(qn)
        if rn @ rn < r @ r:
            done = np.abs(qn - q).max() < 1e-4
            q, r = qn, rn
            lam = max(lam * 0.3, 1e-7)
            if done:
                break
        else:
            lam *= 10
            if lam > 1e2:
                break
    return q, float(np.linalg.norm(r))


def follow(target, x_ref, z_ref, seed):
    """One damped step of the tip toward target, softly keeping orientation; stays on the seed's branch."""
    def res(q):
        p, R = fk(q)
        return np.concatenate([p - target, 0.03 * (R[:, 2] - z_ref), 0.01 * (R[:, 0] - x_ref)])

    q = np.array(seed, float)
    r = res(q)
    J = np.empty((9, 5))
    for i in range(5):
        dq = q.copy()
        dq[i] += 1e-5
        J[:, i] = (res(dq) - r) / 1e-5
    step = np.linalg.solve(J.T @ J + 2e-4 * np.eye(5), -J.T @ r)
    return np.clip(q + step, LO, HI)


def best_ik(target, offset, yaw):
    """Try the four cube face directions and keep the most comfortable one."""
    best = None
    pan = -math.atan2(target[1], target[0] - 0.0388)
    for k in range(4):
        ang = yaw + k * math.pi / 2
        jaw = np.array([math.cos(ang), math.sin(ang), 0.0])
        for roll in (-1.57, 0.0, 1.57):
            q, cost = ik(target, offset, jaw, [pan, 0.0, 0.0, 1.4, roll], iters=50)
            score = cost + 0.002 * abs(q[4])
            if best is None or score < best[0]:
                best = (score, q, jaw, cost)
    return best[1], best[2], best[3]


S = {}


def reset(seed: int) -> None:
    S.clear()


def _go(phase, t, q_des):
    S["phase"] = phase
    S["t0"] = t
    S["from"] = S["qdes"].copy()
    S.pop("goal_q", None)


def _smooth(x):
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


def control(obs: dict, t: float) -> list[float]:
    q_rad = np.array(obs["q_rad"], float)
    q_norm = np.array(obs["q"], float)
    q = q_rad[:5]
    ee = np.array(obs["ee"], float)
    cube = np.array(obs["cube"], float)
    goal = np.array(obs["goal"], float)
    p_fk, R = fk(q)
    bias = ee - p_fk   # correction for any FK model error

    if not S:
        S.update(phase="above", t0=t, qdes=q.copy(), integ=np.zeros(5), grip=OPEN, tries=0)
        S["from"] = q.copy()

    phase = S["phase"]
    el = t - S["t0"]
    grip = OPEN

    def cart(a, b, dur, offset, jaw):
        s = _smooth(el / dur)
        pt = a + (b - a) * s
        sol, _ = ik(pt - bias, offset, jaw, S["qdes"], iters=12)
        return sol

    if phase == "above":
        if "goal_q" not in S:
            w, x, y, z = obs["cube_quat"]
            # yaw of the most horizontal cube axis, so a tumbled cube is still read correctly
            axes = [
                (1 - 2 * (y * y + z * z), 2 * (x * y + w * z), 2 * (x * z - w * y)),
                (2 * (x * y - w * z), 1 - 2 * (x * x + z * z), 2 * (y * z + w * x)),
                (2 * (x * z + w * y), 2 * (y * z - w * x), 1 - 2 * (x * x + y * y)),
            ]
            ax = min(axes, key=lambda v: abs(v[2]))
            S["yaw"] = math.atan2(ax[1], ax[0])
            # point between the jaws, expressed in the gripper frame
            S["off"] = np.array([0.0155, 0.0, 0.0])
            S["pick"] = np.array([cube[0], cube[1], TIP_Z])
            tgt = S["pick"] + [0, 0, 0.065]
            S["goal_q"], S["jaw"], cost = best_ik(tgt - bias, S["off"], S["yaw"])
            print("pick", np.round(cube, 4), "goal", np.round(goal, 4), "bias", np.round(bias, 4), "cost", cost)
        # a retry starts close to the cube, so its approach can be shorter
        dur = 0.9 if S["tries"] else 1.2
        qdes = S["from"] + (S["goal_q"] - S["from"]) * _smooth(el / dur)
        if el > dur + 0.25:
            _go("down", t, qdes)
    elif phase == "down":
        a = S["pick"] + [0, 0, 0.065]
        qdes = cart(a, S["pick"], 1.0, S["off"], S["jaw"])
        if el > 1.4:
            print("at grasp: ee", np.round(ee, 4), "cube", np.round(cube, 4), "x", np.round(R[:, 0], 3))
            _go("close", t, qdes)
    elif phase == "close":
        qdes = S["qdes"]
        grip = OPEN * (1 - _smooth(el / 0.6))
        if el > 0.8:
            S["lift_from"] = ee + R @ S["off"]
            print("closed: contacts", obs["cube_contacts"], "q grip", round(float(q_norm[5]), 1))
            _go("lift", t, qdes)
    elif phase == "lift":
        grip = 0.0
        b = np.array([S["pick"][0], S["pick"][1], 0.085])
        qdes = cart(S["lift_from"], b, 0.9, S["off"], S["jaw"])
        if el > 1.1:
            if cube[2] < 0.04 and S["tries"] < 2:
                S["tries"] += 1
                print("grasp failed, retry", np.round(cube, 4))
                _go("above", t, qdes)
            else:
                # measured position of the cube in the gripper frame
                S["held"] = R.T @ (cube - ee)
                _go("carry", t, qdes)
    elif (phase in ("carry", "lower") and S["tries"] < 2
          and np.linalg.norm(cube - ee - R @ S["held"]) > 0.04):
        # the cube slipped out on the way: go back and pick it up again
        S["tries"] += 1
        print("dropped, retry", np.round(cube, 4))
        S.pop("corr", None)
        qdes = S["qdes"]
        _go("above", t, qdes)
    elif phase == "carry":
        grip = 0.0
        if "goal_q" not in S:
            tgt = np.array([goal[0], goal[1], 0.085])
            yaw = math.atan2(goal[1], goal[0] - 0.0388)
            S["goal_q"], S["jaw"], _ = best_ik(tgt - bias, S["held"], yaw)
        qdes = S["from"] + (S["goal_q"] - S["from"]) * _smooth(el / 1.3)
        if el > 1.55:
            S["held"] = R.T @ (cube - ee)
            _go("lower", t, qdes)
    elif phase == "lower":
        grip = 0.0
        a = np.array([goal[0], goal[1], 0.085])
        b = np.array([goal[0], goal[1], 0.0135])
        # close the loop on the measured cube position near the bottom
        if el > 1.0:
            S.setdefault("corr", np.zeros(3))
            err = b - cube
            S["corr"] = np.clip(S["corr"] + 0.04 * err, -0.02, 0.02)
        corr = S.get("corr", np.zeros(3))
        qdes = cart(a + corr, b + corr, 1.2, S["held"], S["jaw"])
        if el > 1.85:
            print("placed: cube", np.round(cube, 4), "goal", np.round(goal, 4))
            _go("open", t, qdes)
    elif phase == "open":
        qdes = S["qdes"]
        grip = OPEN * _smooth(el / 0.6)
        if el > 0.8:
            # retreat is planned from the commanded pose, so it starts without a jump
            S["rel"], R0 = fk(S["qdes"])
            S["rel_x"], S["rel_z"] = R0[:, 0].copy(), R0[:, 2].copy()
            _go("retreat", t, qdes)
    else:
        a = S["rel"]
        side = -0.006 * S["rel_x"]
        if el < 0.4:
            pt = a + side * _smooth(el / 0.4)
        else:
            pt = a + side + np.array([0, 0, 0.07]) * _smooth((el - 0.4) / 1.2)
        qdes = follow(pt, S["rel_x"], S["rel_z"], S["qdes"])

    # limit target speed (0.03 rad per 20 ms = 1.5 rad/s) so an IK jump cannot trip the velocity limit
    S["qdes"] = S["qdes"] + np.clip(np.array(qdes, float) - S["qdes"], -0.03, 0.03)

    # integral action to cancel gravity sag of the position servos
    err = S["qdes"] - q
    slow = np.abs(np.array(obs["qd"], float)[:5]) < 0.3
    S["integ"] = np.clip(S["integ"] + 0.03 * err * slow, -0.12, 0.12)
    cmd = S["qdes"] + S["integ"]

    # rad -> normalized, relative to the measured position
    delta = np.clip((cmd - q) * 100.0 / HALF, -14.0, 14.0)
    out = [float(v) for v in np.clip(q_norm[:5] + delta, -100, 100)]
    g = float(np.clip(grip, q_norm[5] - 14.0, q_norm[5] + 14.0))
    return out + [max(0.0, min(100.0, g))]
