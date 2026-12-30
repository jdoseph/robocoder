"""Scripted pick-and-place for the SO-101: own forward kinematics + numerical IK."""
import math
import numpy as np


def _quat(w, x, y, z):
    n = math.sqrt(w * w + x * x + y * y + z * z)
    w, x, y, z = w / n, x / n, y / n, z / n
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


# (position, orientation) of each jointed body in its parent; all joint axes are local z.
_CHAIN = [
    (np.array([0.0388353, 0.0, 0.0624]), _quat(0, 0, -1, 0)),
    (np.array([-0.0303992, -0.0182778, -0.0542]), _quat(0.5, -0.5, -0.5, -0.5)),
    (np.array([-0.11257, -0.028, 0.0]), _quat(0.707107, 0, 0, 0.707107)),
    (np.array([-0.1349, 0.0052, 0.0]), _quat(0.707107, 0, 0, -0.707107)),
    (np.array([0.0, -0.0611, 0.0181]), _quat(0.0172091, -0.0172091, 0.706897, 0.706897)),
]
_LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
_HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])
_AXIS_X = 0.0388353                                      # shoulder pan axis
_EE = np.array([-0.0079, -0.000218, -0.098127])          # gripperframe site
_GRASP = np.array([0.0073, -0.000218, -0.0920])          # where the cube centre should sit

_OPEN, _CLOSED = 50.0, 0.0


def _fk(q):
    """Position and rotation of the gripper body for the five arm joints (rad)."""
    p, R = np.zeros(3), np.eye(3)
    for (pos, rot), a in zip(_CHAIN, q):
        p = p + R @ pos
        c, s = math.cos(a), math.sin(a)
        R = R @ rot @ np.array([[c, -s, 0], [s, c, 0], [0, 0, 1.0]])
    return p, R


def _ik(target, local, xdir, seed, iters=8):
    """Put gripper-frame point `local` at `target`, tool down, jaw axis along `xdir`."""
    def err(q):
        p, R = _fk(q)
        return np.concatenate([p + R @ local - target,
                               0.05 * (R[:, 2] - np.array([0, 0, 1.0])),
                               0.03 * (R[:, 0] - xdir)])
    q = np.array(seed, float)
    for _ in range(iters):
        e = err(q)
        J = np.zeros((e.size, 5))
        for i in range(5):
            d = q.copy()
            d[i] += 1e-5
            J[:, i] = (err(d) - e) / 1e-5
        dq = -np.linalg.solve(J.T @ J + 2e-5 * np.eye(5), J.T @ e)
        dq *= min(1.0, 0.3 / (np.max(np.abs(dq)) + 1e-9))
        q = np.clip(q + dq, _LO, _HI)
    return q


def _azimuth(v):
    """Direction of a table point as seen from the pan axis."""
    return math.atan2(v[1], v[0] - _AXIS_X)


def _horizontal(angle):
    return np.array([math.cos(angle), math.sin(angle), 0.0])


def _jaw_angle(point, yaw=None):
    """Heading of the jaw (+x of gripper) axis: radially outward, snapped to a cube face."""
    angle = _azimuth(point)
    if yaw is not None:
        angle = yaw + round((angle - yaw) / (math.pi / 2)) * (math.pi / 2)
    return angle


def _smooth(s):
    s = min(max(s, 0.0), 1.0)
    return s * s * s * (10 - 15 * s + 6 * s * s)


def _arc(a, b, s):
    """Interpolate in cylindrical coordinates about the pan axis."""
    ra, rb = math.hypot(a[0] - _AXIS_X, a[1]), math.hypot(b[0] - _AXIS_X, b[1])
    ta, tb = _azimuth(a), _azimuth(b)
    r, th = ra + s * (rb - ra), ta + s * (tb - ta)
    return np.array([_AXIS_X + r * math.cos(th), r * math.sin(th), a[2] + s * (b[2] - a[2])])


_S = {}


def reset(seed: int) -> None:
    _S.clear()


def _enter(name, t):
    _S["phase"], _S["t0"] = name, t


def control(obs: dict, t: float) -> list[float]:
    qn = np.array(obs["q"], float)
    q = np.array(obs["q_rad"], float)
    cube = np.array(obs["cube"], float)
    goal = np.array(obs["goal"], float)
    p, R = _fk(q[:5])
    bias = np.array(obs["ee"], float) - (p + R @ _EE)    # model error, normally ~0
    if np.linalg.norm(bias) > 0.03:
        bias = bias * 0.03 / np.linalg.norm(bias)

    if not _S or t < _S["t0"]:
        _S.clear()
        _S.update(phase="hover", t0=t, qdes=q[:5].copy(), corr=np.zeros(5), grip=_OPEN,
                  cmd=q[:5].copy())

    ph = _S["phase"]
    el = t - _S["t0"]
    integrate = True

    def solve(point, local, xdir):
        _S["qdes"] = _ik(point - bias, local, xdir, _S["qdes"])

    if ph == "hover":
        if "q0" not in _S:
            w, x, y, z = obs["cube_quat"]
            yaw = math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
            _S["xdir"] = _horizontal(_jaw_angle(cube, yaw))
            _S["jaw_offset"] = _jaw_angle(cube, yaw) - _azimuth(cube)
            _S["pick"] = np.array([cube[0], cube[1], 0.0125])
            _S["above"] = _S["pick"] + np.array([0, 0, 0.06])
            seed = np.array([-_azimuth(cube), 0, 0, 1.4, 0])
            _S["q1"] = _ik(_S["above"] - bias, _GRASP, _S["xdir"], seed, iters=60)
            _S["q0"] = _S["qdes"].copy()
        s = _smooth(el / 1.4)
        _S["qdes"] = _S["q0"] + s * (_S["q1"] - _S["q0"])
        _S["grip"] = _OPEN
        integrate = el > 1.4
        if el > 2.0:
            _enter("descend", t)
    elif ph == "descend":
        s = _smooth(el / 1.2)
        solve(_S["above"] + s * (_S["pick"] - _S["above"]), _GRASP, _S["xdir"])
        if el > 1.8:
            _enter("close", t)
    elif ph == "close":
        _S["grip"] = _OPEN + _smooth(el / 0.6) * (_CLOSED - _OPEN)
        solve(_S["pick"], _GRASP, _S["xdir"])
        integrate = False
        if el > 0.9:
            _enter("lift", t)
    elif ph == "lift":
        solve(_S["pick"] + np.array([0, 0, 0.075 * _smooth(el / 0.9)]), _GRASP, _S["xdir"])
        if el > 1.2:
            if cube[2] > 0.04:
                p_now, R_now = _fk(q[:5])
                _S["held"] = R_now.T @ (cube - bias - p_now)     # cube in gripper frame
                _S["from"] = cube.copy()
                _S["to"] = np.array([goal[0], goal[1], 0.085])
                _S["trim"] = np.zeros(3)
                _enter("carry", t)
            else:                                        # missed: open up and retry
                _S.pop("q0")
                _S["grip"] = _OPEN
                _enter("hover", t)
    elif ph == "carry":
        s = _smooth(el / 1.6)
        point = _arc(_S["from"], _S["to"], s)
        xd = _horizontal(_azimuth(point) + (1 - s) * _S["jaw_offset"])
        solve(point, _S["held"], xd)
        if el > 2.0:
            _enter("lower", t)
    elif ph == "lower":
        s = _smooth(el / 1.2)
        if el > 0.6:                                     # servo on the observed cube position
            err = goal[:2] - cube[:2]
            _S["trim"][:2] = np.clip(_S["trim"][:2] + 0.04 * err, -0.02, 0.02)
        low = np.array([goal[0], goal[1], 0.0130])
        _S["xg"] = _horizontal(_azimuth(goal))
        solve(_S["to"] + s * (low - _S["to"]) + _S["trim"], _S["held"], _S["xg"])
        if el > 2.0 or (el > 1.4 and np.linalg.norm(goal[:2] - cube[:2]) < 0.008
                        and cube[2] < 0.0155):
            _enter("open", t)
    elif ph == "open":
        _S["grip"] = _CLOSED + _smooth(el / 0.6) * (_OPEN - _CLOSED)
        integrate = False
        if el > 0.7:
            # retreat from the *commanded* pose, not the measured one, so the IK
            # target is continuous with what the servos are already being asked to do
            p_c, R_c = _fk(_S["qdes"])
            _S["ee0"] = p_c + R_c @ _GRASP + bias
            _S["xr"] = R_c[:, 0].copy()
            _enter("retreat", t)
    else:  # retreat: clear the fixed jaw sideways, then go straight up
        side = -0.008 * _smooth(el / 0.6) * _S["xr"]
        up = np.array([0, 0, 0.07 * _smooth((el - 0.6) / 1.5)])
        solve(_S["ee0"] + side + up, _GRASP, _S["xr"])
        integrate = False

    qdes = _S["qdes"]
    if integrate:                                        # cancel gravity sag of the servos
        _S["corr"] = np.clip(_S["corr"] + 0.04 * (qdes - q[:5]), -0.12, 0.12)
    cmd = qdes + _S["corr"]
    step = 0.01 if _S["phase"] in ("open", "retreat") else 0.05      # rad per 20 ms
    cmd = _S["cmd"] + np.clip(cmd - _S["cmd"], -step, step)          # never jump the servos
    _S["cmd"] = cmd
    arm = qn[:5] + (cmd - q[:5]) * 200.0 / (_HI - _LO)
    arm = qn[:5] + np.clip(arm - qn[:5], -14.0, 14.0)
    arm = np.clip(arm, -100.0, 100.0)
    return [float(v) for v in arm] + [float(_S["grip"])]
