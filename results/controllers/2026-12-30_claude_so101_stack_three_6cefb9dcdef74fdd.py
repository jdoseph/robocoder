"""Stack cube_b on cube_c, then cube_a on cube_b.

Own forward kinematics (SO-101 new-calibration chain), numeric IK with a soft
"point down" orientation, a tool-offset correction learned from obs['ee'], and
closed-loop placement based on the measured cube positions.
"""
import math

import numpy as np

# ---------------------------------------------------------------- kinematics
_CHAIN = [
    ((0.0388353, 0.0, 0.0624), (math.pi, 0.0, -math.pi)),
    ((-0.0303992, -0.0182778, -0.0542), (-math.pi / 2, -math.pi / 2, 0.0)),
    ((-0.11257, -0.028, 0.0), (0.0, 0.0, math.pi / 2)),
    ((-0.1349, 0.0052, 0.0), (0.0, 0.0, -math.pi / 2)),
    ((0.0, -0.0611, 0.0181), (math.pi / 2, 0.0486795, math.pi)),
]
_TIP = np.array([-0.0079, -0.000218, -0.0981274])
# Cube centre when held, in the gripper frame: +x is from the fixed to the
# moving jaw, +z is from the tip back toward the wrist.
_GRASP = _TIP + np.array([0.0155, 0.0, 0.009])

_LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
_HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])
_MID = (_LO + _HI) / 2
_HALF = (_HI - _LO) / 2


def _rpy(r, p, y):
    cr, sr = math.cos(r), math.sin(r)
    cp, sp = math.cos(p), math.sin(p)
    cy, sy = math.cos(y), math.sin(y)
    return np.array([
        [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
        [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
        [-sp, cp * sr, cp * cr],
    ])


_FIXED = [(np.array(xyz), _rpy(*rpy)) for xyz, rpy in _CHAIN]


def _fk(q):
    """Gripper-link position and rotation."""
    p = np.zeros(3)
    R = np.eye(3)
    for (xyz, Rf), a in zip(_FIXED, q):
        p = p + R @ xyz
        R = R @ Rf
        c, s = math.cos(a), math.sin(a)
        R = R @ np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    return p, R


_DOWN = np.array([0.0, 0.0, -1.0])


def _residual(q, target, u, offset):
    p, R = _fk(q)
    return np.concatenate([
        target - (p + R @ offset),
        0.05 * (_DOWN + R[:, 2]),          # approach axis is -z of the link
        0.025 * (u - R[:, 0]),             # jaw closing direction
    ])


def _ik(q0, target, u, offset, iters):
    q = np.array(q0, dtype=float)
    for _ in range(iters):
        r = _residual(q, target, u, offset)
        J = np.zeros((len(r), 5))
        for i in range(5):
            dq = q.copy()
            dq[i] += 1e-5
            J[:, i] = (r - _residual(dq, target, u, offset)) / 1e-5
        step = np.linalg.solve(J.T @ J + 2e-5 * np.eye(5), J.T @ r)
        n = np.max(np.abs(step))
        if n > 0.25:
            step *= 0.25 / n
        q = np.clip(q + step, _LO + 0.02, _HI - 0.02)
        if n < 1e-4:
            break
    return q


def _solve_global(target, u, offset):
    pan = -math.atan2(target[1], target[0] - 0.0388)
    best = None
    for roll in (-1.57, 0.0, 1.57):
        q = _ik([pan, -0.1, 0.1, 1.5, roll], target, u, offset, 30)
        cost = np.linalg.norm(_residual(q, target, u, offset)) + 0.001 * abs(q[4])
        if best is None or cost < best[0]:
            best = (cost, q)
    return best


# ---------------------------------------------------------------- controller
_S = {}


def reset(seed: int) -> None:
    _S.clear()


def _yaw(quat):
    w, x, y, z = quat
    return math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


def _choose_u(cube_pos, cube_yaw, offset):
    """Closing direction: the cube face normal nearest to tangential."""
    radial = math.atan2(cube_pos[1], cube_pos[0] - 0.0388)
    best = None
    for k in range(4):
        ang = cube_yaw + k * math.pi / 2
        miss = math.atan2(math.sin(ang - radial - math.pi / 2),
                          math.cos(ang - radial - math.pi / 2))
        miss = min(abs(miss), math.pi - abs(miss))
        if miss > math.pi / 4 + 0.02:
            continue
        u = np.array([math.cos(ang), math.sin(ang), 0.0])
        target = np.array([cube_pos[0], cube_pos[1], 0.015])
        cost, q = _solve_global(target, u, offset)
        cost += 0.003 * abs(q[4]) + 0.002 * miss
        if best is None or cost < best[0]:
            best = (cost, u, q)
    return best[1], best[2]


def _go(phase):
    _S["phase"] = phase
    _S["n"] = 0


def control(obs: dict, t: float) -> list[float]:
    S = _S
    q_rad = np.array(obs["q_rad"], dtype=float)[:5]
    q_n = np.array(obs["q"], dtype=float)
    ee = np.array(obs["ee"], dtype=float)
    cubes = {k: np.array(obs["cube_" + k], dtype=float) for k in "abc"}

    # learn the tool-point error of the kinematic model
    p, R = _fk(q_rad)
    err = R.T @ (ee - p) - _TIP
    map_err = q_n[:5] - (q_rad - _MID) / _HALF * 100
    if not S:
        S.update(tool_err=err, map_err=map_err, task=0, qref=q_rad.copy(),
                 qik=None, corr=np.zeros(3), gref=float(q_n[5]), ref=None)
        _go("start")
    S["tool_err"] = 0.9 * S["tool_err"] + 0.1 * err
    S["map_err"] = 0.95 * S["map_err"] + 0.05 * map_err
    tool_err = np.clip(S["tool_err"], -0.03, 0.03)
    offset = _GRASP + tool_err
    g_meas = ee + R @ (_GRASP - _TIP)   # true position of the grasp point

    src, dst = ("b", "c") if S["task"] == 0 else ("a", "b")
    cube = cubes[src]
    support = cubes[dst]
    contacts = obs["cube_%s_contacts" % src]
    support_contact = obs["cube_bc_contact" if S["task"] == 0 else "cube_ab_contact"]
    high = 0.072 if S["task"] == 0 else 0.084

    S["n"] += 1
    n = S["n"]
    phase = S["phase"]

    if phase == "start":
        S["u"], S["qik"] = _choose_u(cube, _yaw(obs["cube_%s_quat" % src]), offset)
        S["ref"] = np.array([cube[0], cube[1], high])
        S["uref"] = S["u"].copy()
        S["corr"] = np.zeros(3)
        _go("above")
        phase, n = "above", 0

    goal = S["ref"].copy()
    speed = 0.16
    freeze = False
    arrived = np.linalg.norm(S.get("goal", S["ref"]) - S["ref"]) < 1e-4
    joint_done = S["qik"] is not None and np.max(np.abs(S["qik"] - S["qref"])) < 0.03
    dist = np.linalg.norm(g_meas - S.get("goal", S["ref"]))
    gripper_mode = "open"

    if phase == "above":
        goal = np.array([cube[0], cube[1], high if S["task"] else 0.065])
        if n > 10 and arrived and joint_done and (dist < 0.008 or n > 120):
            _go("descend")
    elif phase == "descend":
        goal = np.array([cube[0], cube[1], 0.0135])
        speed = 0.06
        if arrived and joint_done and ((dist < 0.004 and n > 25) or n > 90):
            S["hold"] = goal.copy()
            _go("close")
    elif phase == "close":
        goal = S["hold"]
        gripper_mode = "close"
        if n > 35:
            _go("lift")
    elif phase == "lift":
        goal = np.array([S["hold"][0], S["hold"][1], high])
        speed = 0.08
        gripper_mode = "hold"
        if arrived and n > 20:
            if cube[2] > 0.04 and contacts[0] > 0 and contacts[1] > 0:
                # turn the jaws tangential at the destination
                radial = math.atan2(support[1], support[0] - 0.0388)
                turn = radial - math.atan2(cube[1], cube[0] - 0.0388)
                tang = np.array([-math.sin(radial), math.cos(radial), 0.0])
                c, s = math.cos(turn), math.sin(turn)
                u = S["u"]
                turned = np.array([c * u[0] - s * u[1], s * u[0] + c * u[1], 0.0])
                S["u"] = tang if tang @ turned >= 0 else -tang
                _go("carry")
            elif n > 50:
                _go("start")
    elif phase in ("carry", "lower"):
        gripper_mode = "hold"
        held = np.clip(g_meas - cube, -0.03, 0.03)
        level = support[2] + 0.025
        xy_err = np.linalg.norm(cube[:2] - support[:2])
        if contacts[0] + contacts[1] == 0 and n > 3 and cube[2] < level - 0.012:
            _go("start")
        elif phase == "carry":
            goal = support + held + np.array([0.0, 0.0, 0.025 + 0.016])
            goal[2] = min(max(goal[2], level + 0.012), 0.088)
            speed = 0.12
            if np.linalg.norm(goal - g_meas) > 0.04:
                goal[2] = max(goal[2], high)
            if n > 30 and xy_err < 0.004 and joint_done:
                S["zt"] = cube[2]
                _go("lower")
            elif n > 200:
                S["zt"] = cube[2]
                _go("lower")
        else:
            # lower the cube target only while it is centred over the support
            if xy_err < 0.005:
                S["zt"] = max(level - 0.002, S["zt"] - 0.0005)
            goal = np.array([support[0], support[1], S["zt"]]) + held
            speed = 0.05
            resting = support_contact > 0 and cube[2] < level + 0.0025
            if (resting and xy_err < 0.008) or n > 200:
                S["hold"] = S["ref"].copy()
                _go("release")
    elif phase == "release":
        freeze = True
        goal = S["ref"].copy()
        gripper_mode = "release"
        if n > 45:
            x = _fk(S["qref"])[1][:, 0]
            x = np.array([x[0], x[1], 0.0])
            S["away"] = S["ref"] - 0.007 * x / (np.linalg.norm(x) + 1e-9)
            goal = S["away"]
            _go("unstick")
    elif phase == "unstick":
        goal = S["away"]
        speed = 0.02
        if n > 25:
            S["up"] = np.array([S["away"][0], S["away"][1],
                                0.092 if S["task"] else 0.082])
            _go("retreat")
    elif phase == "retreat":
        goal = S["up"]
        speed = 0.06
        if n > 45:
            level = support[2] + 0.025
            placed = (abs(cube[2] - level) < 0.005
                      and np.linalg.norm(cube[:2] - support[:2]) < 0.012)
            if not placed:
                _go("start")
            elif S["task"] == 0:
                S["task"] = 1
                _go("start")
            else:
                _go("done")
    else:  # done: stay well clear; rebuild if the tower fell
        goal = S["up"]
        if n > 75:
            ab = np.linalg.norm(cubes["a"][:2] - cubes["b"][:2])
            bc = np.linalg.norm(cubes["b"][:2] - cubes["c"][:2])
            if bc > 0.02 or cubes["b"][2] < 0.03:
                S["task"] = 0
                _go("start")
            elif ab > 0.02 or cubes["a"][2] < 0.055:
                _go("start")

    if n == 1 or int(round(t * 50)) % 100 == 0:   # diagnostics
        print("t=%.2f task=%d %s tool_err=%s a=%s b=%s c=%s g=%s grip=%.0f" % (
            t, S["task"], S["phase"], np.round(tool_err, 4).tolist(),
            np.round(cubes["a"], 3).tolist(), np.round(cubes["b"], 3).tolist(),
            np.round(cubes["c"], 3).tolist(), np.round(g_meas, 3).tolist(), q_n[5]))

    # Cartesian reference, integral correction and IK
    if not freeze:
        S["goal"] = goal.copy()
        d = goal - S["ref"]
        L = np.linalg.norm(d)
        step = speed * 0.02
        S["ref"] = goal.copy() if L <= step else S["ref"] + d * step / L

        du = S["u"] - S["uref"]
        Lu = np.linalg.norm(du)
        S["uref"] = S["u"].copy() if Lu <= 0.04 else S["uref"] + du * 0.04 / Lu
        uref = S["uref"] / (np.linalg.norm(S["uref"]) + 1e-9)

        if joint_done and np.linalg.norm(S["ref"] - g_meas) < 0.03:
            S["corr"] = np.clip(S["corr"] + 0.07 * (S["ref"] - g_meas), -0.025, 0.025)
        S["qik"] = _ik(S["qik"], S["ref"] + S["corr"], uref, offset, 3)

        dq = S["qik"] - S["qref"]
        m = np.max(np.abs(dq))
        limit = 0.032
        if m > limit:
            dq *= limit / m
        S["qref"] = S["qref"] + dq

    arm = (S["qref"] - _MID) / _HALF * 100 + S["map_err"]
    arm = np.clip(arm, q_n[:5] - 13, q_n[:5] + 13)

    g = float(q_n[5])
    if gripper_mode == "open":
        S["gref"] = min(40.0, S["gref"] + 2.0) if S["gref"] < 40 else 40.0
        cmd_g = S["gref"]
    elif gripper_mode == "close":
        S["gref"] = max(0.0, S["gref"] - 1.2)
        cmd_g = max(S["gref"], g - 10.0)
    elif gripper_mode == "hold":
        cmd_g = max(0.0, g - 9.0)
        S["gref"] = g
    else:  # release slowly so the cube is not flicked
        if n == 1:
            S["gref"] = g - 1.0
        S["gref"] = min(40.0, S["gref"] + 0.6)
        cmd_g = S["gref"]
    cmd_g = min(max(cmd_g, g - 13.0, 0.0), g + 13.0, 100.0)

    return [float(v) for v in np.clip(arm, -100, 100)] + [float(cmd_g)]
