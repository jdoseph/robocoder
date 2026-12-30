"""Scripted pick-and-stack controller for so101_stack_three (FK/IK + feedback)."""
import math
import numpy as np

# ---------------- kinematics (SO-101 MJCF chain) ----------------
_CHAIN = [
    ((0.0388353, 0.0, 0.0624), (0.0, 0.0, -1.0, 0.0)),
    ((-0.0303992, -0.0182778, -0.0542), (0.5, -0.5, -0.5, -0.5)),
    ((-0.11257, -0.028, 0.0), (0.707107, 0.0, 0.0, 0.707107)),
    ((-0.1349, 0.0052, 0.0), (0.707107, 0.0, 0.0, -0.707107)),
    ((0.0, -0.0611, 0.0181), (0.0172091, -0.0172091, 0.706897, 0.706897)),
]
_SITE = np.array([-0.0079, -0.000218121, -0.0981274])
_LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
_HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])


def _qmat(q):
    w, x, y, z = np.array(q) / np.linalg.norm(q)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


_FIXED = [(np.array(p), _qmat(q)) for p, q in _CHAIN]


def fk(q):
    R = np.eye(3)
    p = np.zeros(3)
    for (t, F), a in zip(_FIXED, q):
        p = p + R @ t
        c, s = math.cos(a), math.sin(a)
        R = R @ F @ np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    return p + R @ _SITE, R


def _residual(q, target, u):
    p, R = fk(q)
    return np.concatenate([p - target,
                           0.03 * (-R[:, 2] - np.array([0.0, 0.0, -1.0])),
                           0.018 * (R[:, 0] - u)])


def ik(target, u, q0, iters):
    q = np.array(q0, float)
    lam = 2e-6
    for _ in range(iters):
        r = _residual(q, target, u)
        J = np.empty((len(r), 5))
        for i in range(5):
            dq = q.copy()
            dq[i] += 1e-5
            J[:, i] = (_residual(dq, target, u) - r) / 1e-5
        step = np.linalg.solve(J.T @ J + lam * np.eye(5), -J.T @ r)
        n = np.max(np.abs(step))
        if n > 0.25:
            step *= 0.25 / n
        q = np.clip(q + step, _LO, _HI)
    return q, float(np.linalg.norm(_residual(q, target, u)))


# ---------------- helpers ----------------
def _yaw(quat):
    w, x, y, z = quat
    return math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


def _wrap90(a):
    return (a + math.pi / 4) % (math.pi / 2) - math.pi / 4


def _choose_grasp(cube, yaw):
    """Pick one of the four face-aligned closing directions."""
    pan = -math.atan2(cube[1], cube[0] - 0.0388)
    best = None
    for k in range(4):
        a = yaw + k * math.pi / 2
        u = np.array([math.cos(a), math.sin(a), 0.0])
        tgt = cube - 0.014 * u + np.array([0.0, 0.0, -0.004])
        for roll in (-1.57, 0.0, 1.57):
            q, cost = ik(tgt, u, [pan, 0.0, 0.0, 1.45, roll], 25)
            # also require the raised pose to be comfortable
            _, cost_hi = ik(tgt + np.array([0, 0, 0.06]), u, q, 10)
            margin = min(q[4] - _LO[4], _HI[4] - q[4])
            score = cost + 0.5 * cost_hi + 0.01 * max(0.0, 0.6 - margin) + 0.0005 * abs(q[4])
            if best is None or score < best[0]:
                best = (score, u, q)
    return best[1], best[2]


# ---------------- state ----------------
S = {}


def reset(seed: int = 0) -> None:
    S.clear()


def _init(obs):
    q = np.array(obs["q_rad"][:5], float)
    S.update(phase="choose", t0=0.0, sp=np.array(obs["ee"], float), qdes=q.copy(),
             bias=np.zeros(5), corr=np.zeros(3), model=np.zeros(3), grip=40.0,
             u=np.array([0.0, 1.0, 0.0]), job="cube_b", count=0,
             rel=np.zeros(3), goal=None, qsol=q.copy())


def _go(phase, t):
    S["phase"] = phase
    S["t0"] = t
    S["count"] = 0


def _move(goal, speed, dt=0.02):
    d = goal - S["sp"]
    n = float(np.linalg.norm(d))
    step = speed * dt
    if n <= step:
        S["sp"] = goal.copy()
        return True
    S["sp"] = S["sp"] + d * (step / n)
    return False


def _on(obs, top, bottom, contact):
    a = np.array(obs[top])
    b = np.array(obs[bottom])
    return (abs(a[2] - b[2] - 0.025) < 0.005 and math.hypot(*(a[:2] - b[:2])) < 0.012
            and obs[contact] > 0)


def control(obs: dict, t: float) -> list[float]:
    if not S or t == 0.0:
        S.clear()
        _init(obs)
    q = np.array(obs["q_rad"][:5], float)
    ee = np.array(obs["ee"], float)
    g_meas = float(obs["q"][5])
    p_fk, _ = fk(q)
    S["model"] += 0.1 * (np.clip(ee - p_fk, -0.05, 0.05) - S["model"])

    name = S["job"]
    support = "cube_c" if name == "cube_b" else "cube_b"
    contact_key = "cube_bc_contact" if name == "cube_b" else "cube_ab_contact"
    cube = np.array(obs[name], float)
    sup = np.array(obs[support], float)
    touch = obs[name + "_contacts"]
    phase = S["phase"]
    age = t - S["t0"]
    arm_err = float(np.max(np.abs(S["qdes"] - q)))
    move_arm = True

    def servo_ee(gain=0.05):
        if np.linalg.norm(S["sp"] - ee) < 0.03:
            S["corr"] = np.clip(S["corr"] + gain * (S["sp"] - ee), -0.025, 0.025)

    if phase == "choose":
        if not _on(obs, "cube_b", "cube_c", "cube_bc_contact"):
            S["job"] = "cube_b"
        elif not _on(obs, "cube_a", "cube_b", "cube_ab_contact"):
            S["job"] = "cube_a"
        else:
            S["job"] = None
        if S["job"] is None:
            S["job"] = name
            _go("done", t)
        else:
            name = S["job"]
            cube = np.array(obs[name], float)
            u, qsol = _choose_grasp(cube, _yaw(obs[name + "_quat"]))
            S["u"] = u
            S["qsol"] = qsol
            S["corr"] = np.zeros(3)
            S["grip"] = 40.0
            _go("above", t)
        move_arm = False

    elif phase in ("above", "descend"):
        grasp = cube - 0.014 * S["u"] + np.array([0.0, 0.0, -0.004])
        S["grip"] = 40.0
        if phase == "above":
            goal = grasp + np.array([0.0, 0.0, 0.05])
            done = _move(goal, 0.18)
            if done:
                servo_ee()
                if (np.linalg.norm(ee - goal) < 0.005 and arm_err < 0.06) or age > 3.0:
                    _go("descend", t)
        else:
            done = _move(grasp, 0.05)
            servo_ee()
            if done and (np.linalg.norm(ee - grasp) < 0.003 or age > 2.2):
                _go("close", t)

    elif phase == "close":
        S["grip"] = max(0.0, S["grip"] - 1.5)
        if touch[0] > 0 and touch[1] > 0:
            S["count"] += 1
        if S["count"] >= 10:
            S["grip"] = 0.0
            S["goal"] = np.array([cube[0], cube[1], 0.064 if name == "cube_b" else 0.066])
            S["rel"] = cube - ee
            S["corr"] = np.zeros(3)
            _go("lift", t)
        elif age > 2.0:
            _go("abort", t)
        move_arm = False

    elif phase in ("lift", "carry", "hover", "lower"):
        S["grip"] = 0.0
        S["rel"] += 0.15 * ((cube - ee) - S["rel"])
        high = 0.064 if name == "cube_b" else 0.083
        lost = np.linalg.norm(cube - ee) > 0.045 or (touch[0] == 0 and touch[1] == 0)
        S["count"] = S["count"] + 1 if lost else 0
        if S["count"] > 12:
            _go("abort", t)
        elif phase == "lift":
            goal = np.array([S["goal"][0], S["goal"][1], high])
            done = _move(goal - S["rel"], 0.08)
            if (done and cube[2] > high - 0.012) or age > 2.0:
                # align the held cube with the one below
                delta = _wrap90(_yaw(obs[support + "_quat"]) - _yaw(obs[name + "_quat"]))
                c, s = math.cos(delta), math.sin(delta)
                _, R = fk(q)
                x = R[:2, 0] / (np.linalg.norm(R[:2, 0]) + 1e-9)
                S["u"] = np.array([c * x[0] - s * x[1], s * x[0] + c * x[1], 0.0])
                _go("carry" if cube[2] > 0.046 else "abort", t)
        elif phase == "carry":
            goal = np.array([sup[0], sup[1], high])
            done = _move(goal - S["rel"], 0.12)
            if (done and arm_err < 0.08) or age > 3.5:
                _go("hover", t)
        elif phase == "hover":
            goal = np.array([sup[0], sup[1], sup[2] + 0.025 + 0.010])
            done = _move(goal - S["rel"], 0.05)
            err = goal - cube
            if np.linalg.norm(S["sp"] - (goal - S["rel"])) < 0.006:
                S["corr"] = np.clip(S["corr"] + 0.04 * err, -0.03, 0.03)
            good = math.hypot(*err[:2]) < 0.004 and abs(err[2]) < 0.006
            S["good"] = S.get("good", 0) + 1 if good else 0
            if S["good"] >= 10 or age > 3.5:
                S["good"] = 0
                _go("lower", t)
        else:
            goal = np.array([sup[0], sup[1], sup[2] + 0.025 - 0.0015])
            done = _move(goal - S["rel"], 0.025)
            err = goal - cube
            resting = obs[contact_key] > 0 and cube[2] - sup[2] < 0.0275
            if not resting:
                S["corr"] = np.clip(S["corr"] + 0.04 * err, -0.03, 0.03)
            S["rest"] = S.get("rest", 0) + 1 if resting else 0
            if S["rest"] >= 8 or age > 2.5:
                S["rest"] = 0
                _go("open", t)

    elif phase == "open":
        S["grip"] = min(32.0, max(S["grip"], min(g_meas, 25.0)) + 0.8)
        move_arm = False
        if S["grip"] >= 32.0 and age > 0.9:
            # back off: fixed jaw away from the cube, then straight up
            S["goal"] = S["sp"] - 0.004 * S["u"] + np.array([0.0, 0.0, 0.004])
            _go("backoff", t)

    elif phase == "backoff":
        if _move(S["goal"], 0.02):
            S["goal"] = S["sp"] + np.array([0.0, 0.0, 0.042])
            _go("retreat", t)

    elif phase == "retreat":
        if _move(S["goal"], 0.06) and (arm_err < 0.06 or age > 1.5):
            _go("choose", t)

    elif phase == "abort":
        S["grip"] = min(40.0, S["grip"] + 1.5)
        if age < 0.02 + 1e-9:
            S["goal"] = np.array([S["sp"][0], S["sp"][1], max(S["sp"][2], ee[2]) + 0.04])
        if age > 0.5 and _move(S["goal"], 0.06):
            _go("choose", t)

    elif phase == "done":
        S["grip"] = 32.0
        if age > 2.0:
            # verify; redo if the tower fell
            if not (_on(obs, "cube_b", "cube_c", "cube_bc_contact")
                    and _on(obs, "cube_a", "cube_b", "cube_ab_contact")):
                _go("choose", t)
        move_arm = False

    if move_arm:
        target = S["sp"] + S["corr"] - S["model"]
        sol, cost = ik(target, S["u"], S["qsol"], 4)
        if cost > 0.03:
            alt, alt_cost = ik(target, S["u"], [sol[0], 0.0, 0.0, 1.4, sol[4]], 12)
            if alt_cost < cost:
                sol = alt
        S["qsol"] = sol
        d = sol - S["qdes"]
        n = float(np.max(np.abs(d)))
        if n > 0.035:
            d *= 0.035 / n
        S["qdes"] = S["qdes"] + d

    # integral action against gravity sag
    if float(np.max(np.abs(S["qsol"] - S["qdes"]))) < 0.01:
        S["bias"] = np.clip(S["bias"] + 0.025 * np.clip(S["qdes"] - q, -0.1, 0.1), -0.12, 0.12)

    cmd = np.clip(S["qdes"] + S["bias"], _LO, _HI)
    mid = 0.5 * (_LO + _HI)
    half = 0.5 * (_HI - _LO)
    norm = (cmd - mid) / half * 100.0
    meas = np.array(obs["q"][:5], float)
    norm = np.clip(norm, meas - 13.0, meas + 13.0)
    norm = np.clip(norm, -100.0, 100.0)
    grip = min(max(S["grip"], g_meas - 14.0), g_meas + 14.0)
    return [float(v) for v in norm] + [float(min(max(grip, 0.0), 100.0))]
