"""Scripted pick-and-place for SO-101: own FK + damped least-squares IK + phase machine."""
import math

import numpy as np

# (xyz, rpy) of each joint frame, from the SO-101 (new calibration) model; all axes are local z.
CHAIN = [
    ((0.0388353, 0.0, 0.0624), (3.14159265, 0.0, -3.14159265)),
    ((-0.0303992, -0.0182778, -0.0542), (-1.57079633, -1.57079633, 0.0)),
    ((-0.11257, -0.028, 0.0), (0.0, 0.0, 1.57079633)),
    ((-0.1349, 0.0052, 0.0), (0.0, 0.0, -1.57079633)),
    ((0.0, -0.0611, 0.0181), (1.57079633, 0.0486795, 3.14159265)),
]
TIP = np.array([-0.0079, -0.000218121, -0.0981274])
LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])
SCALE = 200.0 / (HI - LO)

OPEN = 45.0
CLOSED = 0.0
HIGH = 0.075      # tip height while travelling
GRASP_Z = 0.008   # tip height when grasping
SIDE = 0.0155     # cube centre offset from the fixed-jaw tip along the jaw axis

S = {}


def _rpy(r, p, y):
    cr, sr, cp, sp, cy, sy = math.cos(r), math.sin(r), math.cos(p), math.sin(p), math.cos(y), math.sin(y)
    return np.array([
        [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
        [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
        [-sp, cp * sr, cp * cr],
    ])


FIXED = [(np.array(p), _rpy(*r)) for p, r in CHAIN]


def fk(q):
    p, R = np.zeros(3), np.eye(3)
    for (off, Rf), a in zip(FIXED, q):
        p = p + R @ off
        c, s = math.cos(a), math.sin(a)
        R = R @ Rf @ np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    return p + R @ TIP, R


def _residual(q, pos, jaw):
    p, R = fk(q)
    # Tool (-z) points down, leaning outward near the edge of reach: straight down
    # there needs more wrist flex than the joint has.
    radial = np.array([pos[0] - 0.0388, pos[1]])
    dist = float(np.linalg.norm(radial))
    tilt = 0.35 * min(max((dist - 0.205) / 0.04, 0.0), 1.0)
    out = radial / max(dist, 1e-6)
    z_des = np.array([-math.sin(tilt) * out[0], -math.sin(tilt) * out[1], math.cos(tilt)])
    z_err = R[:, 2] - z_des
    x_err = R[:2, 0] - jaw                          # jaw axis heading
    return np.concatenate([p - pos, 0.05 * z_err, 0.025 * x_err])


def _solve(q0, pos, jaw, iters=60):
    """Levenberg-Marquardt with joint limits; the error never increases."""
    q = np.clip(np.array(q0, float), LO, HI)
    r = _residual(q, pos, jaw)
    lam = 2e-6
    for _ in range(iters):
        J = np.zeros((len(r), 5))
        for i in range(5):
            dq = q.copy()
            dq[i] += 1e-5
            J[:, i] = (_residual(dq, pos, jaw) - r) / 1e-5
        g = J.T @ r
        # hold joints that sit on a limit and want to go further
        stuck = ((q >= HI - 1e-9) & (g < 0)) | ((q <= LO + 1e-9) & (g > 0))
        J[:, stuck] = 0.0
        g[stuck] = 0.0
        step = np.linalg.solve(J.T @ J + lam * np.eye(5), -g)
        n = np.max(np.abs(step))
        if n < 1e-5:
            break
        if n > 0.3:
            step *= 0.3 / n
        q_new = np.clip(q + step, LO, HI)
        r_new = _residual(q_new, pos, jaw)
        if r_new @ r_new < r @ r:
            q, r = q_new, r_new
            lam = max(lam / 3.0, 2e-6)
        else:
            lam *= 10.0
    return q, float(np.linalg.norm(r))


def ik_search(pos, headings):
    """Try several jaw headings and seeds; return (q, jaw_vector) with the best fit."""
    best = None
    pan = -math.atan2(pos[1], pos[0] - 0.0388)
    for h in headings:
        jaw = np.array([math.cos(h), math.sin(h)])
        for roll in (-1.57, 0.0, 1.57):
            q, err = _solve([pan, 0.0, 0.0, 1.4, roll], pos, jaw, 40)
            cost = err + 0.002 * abs(q[4])
            if best is None or cost < best[0]:
                best = (cost, q, jaw)
    return best[1], best[2]


def reset(seed: int) -> None:
    S.clear()


def _smooth(s):
    s = min(max(s, 0.0), 1.0)
    return s * s * (3 - 2 * s)


def _start(name, t, obs):
    S["phase"], S["t0"] = name, t
    S["from_q"] = S["q_des"].copy()
    S["from_g"] = S["g_des"]
    S["from_p"] = fk(S["q_des"])[0]
    cube = np.array(obs["cube"], float)

    if name == "approach":
        w, x, y, z = obs["cube_quat"]
        yaw = math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
        headings = [yaw + k * math.pi / 2 for k in range(4)]
        grasp = np.array([cube[0], cube[1], GRASP_Z])
        # choose heading using the grasp pose itself
        _, jaw = ik_search(grasp, headings)
        S["jaw"] = jaw
        S["grasp_p"] = grasp - SIDE * np.array([jaw[0], jaw[1], 0.0])
        S["above_p"] = np.array([S["grasp_p"][0], S["grasp_p"][1], HIGH])
        S["to_q"] = ik_search(S["above_p"], [math.atan2(jaw[1], jaw[0])])[0]
    elif name == "transfer":
        # where the cube actually sits in the gripper
        p, R = fk(np.array(obs["q_rad"][:5], float))
        off = R.T @ (cube - np.array(obs["ee"], float))
        goal = np.array(obs["goal"], float)
        radial = math.atan2(goal[1], goal[0] - 0.0388)
        target = np.array([goal[0], goal[1], 0.0145])
        best = None
        for k in range(4):
            tip = target.copy()
            q, jaw = ik_search(tip, [radial + k * math.pi / 2])
            for _ in range(3):
                tip = target - fk(q)[1] @ off
                q, err = _solve(q, tip, jaw)
            # prefer a good fit, little wrist roll and a tip that is not far out
            reach = math.hypot(tip[0] - 0.0388, tip[1])
            cost = err + 0.002 * abs(q[4]) + 0.2 * max(0.0, reach - 0.22)
            if best is None or cost < best[0]:
                best = (cost, q, jaw, tip)
        _, q, jaw, tip = best
        S["jaw"], S["place_p"] = jaw, tip
        S["above_p"] = np.array([tip[0], tip[1], HIGH])
        S["to_q"] = _solve(q, S["above_p"], jaw)[0]
    elif name == "retreat":
        jaw = S["jaw"]
        S["side_p"] = S["from_p"] - 0.006 * np.array([jaw[0], jaw[1], 0.0]) + np.array([0, 0, 0.006])


def _cart(pos):
    S["q_des"] = _solve(S["q_des"], pos, S["jaw"], 8)[0]


def control(obs: dict, t: float) -> list[float]:
    q = np.array(obs["q_rad"][:5], float)
    qn = np.array(obs["q"], float)
    if "phase" not in S:
        S["offset"] = qn[:5] - q * SCALE
        S["q_des"] = q.copy()
        S["g_des"] = float(qn[5])
        S["bias"] = np.zeros(5)
        S["tries"] = 0
        print("fk error", np.round(fk(q)[0] - np.array(obs["ee"]), 4))
        _start("approach", t, obs)

    ph = S["phase"]
    q_prev = S["q_des"].copy()
    dt = t - S["t0"]
    cube = np.array(obs["cube"], float)

    if ph == "approach":
        S["q_des"] = S["from_q"] + _smooth(dt / 1.3) * (S["to_q"] - S["from_q"])
        S["g_des"] = S["from_g"] + _smooth(dt / 0.8) * (OPEN - S["from_g"])
        if dt > 1.8:
            _start("descend", t, obs)
    elif ph == "descend":
        _cart(S["from_p"] + _smooth(dt / 1.0) * (S["grasp_p"] - S["from_p"]))
        if dt > 1.4:
            _start("close", t, obs)
    elif ph == "close":
        S["g_des"] = OPEN + _smooth(dt / 0.7) * (CLOSED - OPEN)
        if dt > 1.0:
            _start("lift", t, obs)
    elif ph == "lift":
        _cart(S["from_p"] + _smooth(dt / 0.8) * (S["above_p"] - S["from_p"]))
        if dt > 1.1:
            if cube[2] < 0.035 and S["tries"] < 1:
                S["tries"] += 1
                _start("approach", t, obs)
            else:
                _start("transfer", t, obs)
    elif ph == "transfer":
        S["q_des"] = S["from_q"] + _smooth(dt / 1.6) * (S["to_q"] - S["from_q"])
        if dt > 2.0:
            _start("lower", t, obs)
    elif ph == "lower":
        _cart(S["from_p"] + _smooth(dt / 1.1) * (S["place_p"] - S["from_p"]))
        if dt > 1.5:
            _start("open", t, obs)
    elif ph == "open":
        S["g_des"] = CLOSED + _smooth(dt / 0.6) * (OPEN - CLOSED)
        if dt > 0.8:
            _start("retreat", t, obs)
    elif ph == "retreat":
        if dt < 0.3:
            _cart(S["from_p"] + _smooth(dt / 0.3) * (S["side_p"] - S["from_p"]))
        else:
            up = np.array([S["side_p"][0], S["side_p"][1], HIGH])
            _cart(S["side_p"] + _smooth((dt - 0.3) / 0.9) * (up - S["side_p"]))

    # speed cap on the joint targets (2 rad/s), well under the 5 rad/s trip
    S["q_des"] = q_prev + np.clip(S["q_des"] - q_prev, -0.04, 0.04)

    # integral correction for gravity sag of the position servos
    S["bias"] = np.clip(S["bias"] + 0.03 * (S["q_des"] - q), -0.08, 0.08)
    cmd = (S["q_des"] + S["bias"]) * SCALE + S["offset"]
    return [float(v) for v in np.clip(cmd, -100, 100)] + [float(S["g_des"])]
