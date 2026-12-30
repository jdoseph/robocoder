"""Scripted pick-and-place for the SO-101: IK on a small FK plus a timed state machine."""
import math

import numpy as np


def _quat_T(pos, quat):
    w, x, y, z = np.array(quat, float) / np.linalg.norm(quat)
    T = np.eye(4)
    T[:3, :3] = [
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ]
    T[:3, 3] = pos
    return T


# Body transforms (SO-101 MJCF); every joint is about the local z axis.
_CHAIN = [
    _quat_T([0.0388353, 0.0, 0.0624], [0, 0, -1, 0]),
    _quat_T([-0.0303992, -0.0182778, -0.0542], [0.5, -0.5, -0.5, -0.5]),
    _quat_T([-0.11257, -0.028, 0.0], [0.707107, 0, 0, 0.707107]),
    _quat_T([-0.1349, 0.0052, 0.0], [0.707107, 0, 0, -0.707107]),
    _quat_T([0.0, -0.0611, 0.0181], [0.0172091, -0.0172091, 0.706897, 0.706897]),
]
_SITE = np.array([-0.0079, -0.000218, -0.0981274])
# Cube centre in the gripper frame when held: beside the fixed jaw (+x), slightly behind the tip.
_GRASP = _SITE + np.array([0.0125 + 0.0035, 0.0, 0.009])

_LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385, -0.174533])
_HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121, 1.74533])
_SHOULDER = np.array([0.0388353, 0.0])

_OPEN = 50.0
_HOVER = 0.085


def _fk(q):
    T = np.eye(4)
    for body, a in zip(_CHAIN, q):
        T = T @ body
        c, s = math.cos(a), math.sin(a)
        R = T[:3, :3].copy()
        T[:3, 0] = c * R[:, 0] + s * R[:, 1]
        T[:3, 1] = -s * R[:, 0] + c * R[:, 1]
    return T[:3, :3], T[:3, 3]


def _grasp_point(q):
    R, p = _fk(q)
    return p + R @ _GRASP, R


def _ik(target, q0, jaw=None, roll=None, iters=4):
    """Put the grasp point at target with the tool down; set jaw direction or wrist roll."""
    def residual(q):
        p, R = _grasp_point(q)
        down = R[:, 2] - np.array([0.0, 0.0, 1.0])  # tool points along local -z
        if roll is None:
            h = R[:2, 0]
            last = 0.03 * (h / (np.linalg.norm(h) + 1e-9) - jaw)
        else:
            last = np.array([0.1 * (q[4] - roll), 0.0])
        return np.concatenate([p - target, 0.025 * down, last])

    q = np.array(q0, float)
    for _ in range(iters):
        r = residual(q)
        J = np.zeros((len(r), 5))
        for i in range(5):
            d = q.copy()
            d[i] += 1e-5
            J[:, i] = (residual(d) - r) / 1e-5
        dq = -np.linalg.solve(J.T @ J + 2e-5 * np.eye(5), J.T @ r)
        q = np.clip(q + np.clip(dq, -0.3, 0.3), _LO[:5], _HI[:5])
    return q


def _initial_guess(target):
    """Best of a few well-converged solutions, to avoid a bad IK branch."""
    d = target[:2] - _SHOULDER
    pan = -math.atan2(d[1], d[0])
    best, best_err = None, 1e9
    for lift, elbow, wrist in ((-0.3, 0.3, 1.5), (0.0, 0.0, 1.5), (-0.8, 0.8, 1.4)):
        q = np.array([pan, lift, elbow, wrist, 0.0])
        q = _ik(target, q, roll=0.0, iters=40)
        p, R = _grasp_point(q)
        err = np.linalg.norm(p - target) + 0.02 * np.linalg.norm(R[:, 2] - [0, 0, 1])
        if err < best_err:
            best, best_err = q, err
    return best


def _smooth(s):
    s = min(max(s, 0.0), 1.0)
    return s * s * (3 - 2 * s)


_S = {}


def reset(seed: int) -> None:
    _S.clear()


def _enter(phase, t):
    _S["phase"] = phase
    _S["t0"] = t
    _S["start"] = _S["cmd"].copy()


def _plan_grasp(obs, q):
    """Fix the grasp target and jaw direction from the current cube pose."""
    cube = np.array(obs["cube"], float)
    w, x, y, z = obs["cube_quat"]
    yaw = math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
    guess = _initial_guess(cube)
    natural = _fk(guess)[0][:2, 0]
    nat = math.atan2(natural[1], natural[0])
    ang = yaw + round((nat - yaw) / (math.pi / 2)) * (math.pi / 2)
    _S["jaw"] = np.array([math.cos(ang), math.sin(ang)])
    _S["cube0"] = cube
    _S["q_hover"] = _ik(cube + [0, 0, _HOVER - cube[2]], guess, jaw=_S["jaw"], iters=40)


def control(obs: dict, t: float) -> list[float]:
    q_all = np.array(obs["q_rad"], float)
    q = q_all[:5]
    qn = np.array(obs["q"], float)
    cube = np.array(obs["cube"], float)
    goal = np.array(obs["goal"], float)

    if "phase" not in _S:
        _S.update(cmd=q.copy(), integ=np.zeros(5), grip=_OPEN, roll=0.0)
        _plan_grasp(obs, q)
        _enter("hover", t)

    # Correct for any mismatch between this FK and the simulator's.
    R_now, site = _fk(q)
    bias = np.array(obs["ee"], float) - (site + R_now @ _SITE)
    if np.linalg.norm(bias) > 0.03:
        bias = np.zeros(3)

    ph = _S["phase"]
    el = t - _S["t0"]
    cmd = _S["cmd"]
    grip = _S["grip"]
    settled = False

    if ph == "hover":
        s = _smooth(el / 1.6)
        cmd = _S["start"] + s * (_S["q_hover"] - _S["start"])
        grip = _OPEN
        settled = el > 1.6
        if el > 2.1:
            _enter("descend", t)

    elif ph == "descend":
        c = _S["cube0"]
        z = _HOVER + _smooth(el / 1.2) * (c[2] - _HOVER)
        cmd = _ik(np.array([c[0], c[1], z]) - bias, cmd, jaw=_S["jaw"])
        settled = el > 1.2
        if el > 1.9:
            _enter("close", t)

    elif ph == "close":
        grip = _OPEN * (1 - _smooth(el / 0.6))
        settled = True
        if el > 0.9:
            _S["roll"] = float(cmd[4])
            _S["p_from"] = _grasp_point(cmd)[0]
            _enter("lift", t)

    elif ph == "lift":
        grip = 0.0
        p0 = _S["p_from"]
        z = p0[2] + _smooth(el / 0.9) * (_HOVER - p0[2])
        cmd = _ik(np.array([p0[0], p0[1], z]), cmd, roll=_S["roll"])
        if el > 1.2:
            if cube[2] < 0.04:  # missed: open and try again
                _plan_grasp(obs, q)
                _enter("hover", t)
            else:
                _S["p_from"] = _grasp_point(cmd)[0]
                _enter("carry", t)

    elif ph in ("carry", "place"):
        grip = 0.0
        p_cmd, R = _grasp_point(cmd)
        # Where the cube actually sits relative to the grasp point, in gripper coordinates.
        if ph == "carry":
            _S["off"] = R_now.T @ (cube - (site + R_now @ _GRASP))
        offset = R @ _S["off"]
        end = np.array([goal[0] - offset[0], goal[1] - offset[1], _HOVER])
        if ph == "carry":
            s = _smooth(el / 1.8)
            # Interpolate in polar coordinates about the shoulder to stay within reach.
            a = _S["p_from"][:2] - _SHOULDER
            b = end[:2] - _SHOULDER
            a0 = math.atan2(a[1], a[0])
            da = math.atan2(b[1], b[0]) - a0
            r = np.linalg.norm(a) + s * (np.linalg.norm(b) - np.linalg.norm(a))
            ang = a0 + s * da
            target = np.array([*(_SHOULDER + r * np.array([math.cos(ang), math.sin(ang)])), _HOVER])
            cmd = _ik(target - bias, cmd, roll=_S["roll"])
            if el > 2.2:
                _enter("place", t)
        else:
            low = 0.0135 - offset[2]
            z = _HOVER + _smooth(el / 1.3) * (low - _HOVER)
            cmd = _ik(np.array([end[0], end[1], z]) - bias, cmd, roll=_S["roll"])
            settled = el > 1.3
            if el > 2.1:
                _enter("open", t)
        if cube[2] < 0.02 and ph == "carry":  # dropped on the way
            _plan_grasp(obs, q)
            _enter("hover", t)

    elif ph == "open":
        grip = 35.0 * _smooth(el / 0.6)
        settled = True
        if el > 0.7:
            p, R = _grasp_point(cmd)
            _S["p_from"] = p
            _S["away"] = -R[:, 0]  # moves the fixed jaw off the cube
            _enter("retreat", t)

    elif ph == "retreat":
        grip = 35.0
        p0 = _S["p_from"]
        side = 0.008 * _smooth(el / 0.4) * _S["away"]
        up = np.array([0, 0, (_HOVER + 0.02 - p0[2]) * _smooth((el - 0.4) / 1.0)])
        cmd = _ik(p0 + side + up, cmd, roll=_S["roll"])
        if el > 2.0:
            off_goal = np.linalg.norm(cube[:2] - goal[:2]) > 0.027
            if off_goal and t < 9.0:
                _plan_grasp(obs, q)
                _enter("hover", t)

    _S["cmd"] = cmd
    _S["grip"] = grip

    # Integral action removes gravity sag once the reference has stopped moving.
    if settled:
        _S["integ"] = np.clip(_S["integ"] + 0.06 * (cmd - q), -0.12, 0.12)
    out = cmd + _S["integ"]

    norm = 200.0 * (out - _LO[:5]) / (_HI[:5] - _LO[:5]) - 100.0
    norm = np.clip(norm, qn[:5] - 12.0, qn[:5] + 12.0)
    g = float(np.clip(grip, qn[5] - 14.0, qn[5] + 14.0)) if grip > 0 else max(0.0, qn[5] - 14.0)
    return [float(v) for v in np.clip(norm, -100, 100)] + [g]
