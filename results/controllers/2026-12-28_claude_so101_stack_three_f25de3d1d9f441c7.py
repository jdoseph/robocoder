import math
import numpy as np


def _quat(w, x, y, z):
    n = math.sqrt(w * w + x * x + y * y + z * z)
    w, x, y, z = w / n, x / n, y / n, z / n
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


# SO-101 kinematic chain (MJCF body offsets), all joints about local z
_CHAIN = [(np.array(p), _quat(*q)) for p, q in [
    ((0.0388353, 0.0, 0.0624), (0, 0, 1, 0)),
    ((-0.0303992, -0.0182778, -0.0542), (0.5, -0.5, -0.5, -0.5)),
    ((-0.11257, -0.028, 0.0), (0.707107, 0, 0, 0.707107)),
    ((-0.1349, 0.0052, 0.0), (0.707107, 0, 0, -0.707107)),
    ((0.0, -0.0611, 0.0181), (0.0172091, -0.0172091, 0.706897, 0.706897))]]
_SITE = np.array([-0.0079, -0.000218121, -0.0981274])
_LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385])
_HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121])


def fk(q):
    p = np.zeros(3)
    R = np.eye(3)
    for (t, Rb), a in zip(_CHAIN, q):
        p = p + R @ t
        c, s = math.cos(a), math.sin(a)
        R = R @ Rb @ np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    return p + R @ _SITE, R


def ik(target, pitch, yaw, seed, iters=12):
    """Put the fixed-jaw tip at target; approach axis tilted `pitch` outward
    from straight down; jaw closing axis (gripper x) along heading `yaw`."""
    q = np.array(seed, dtype=float)
    rx, ry = target[0] - 0.0388, target[1]
    n = math.hypot(rx, ry)
    rx, ry = rx / n, ry / n
    d = np.array([math.sin(pitch) * rx, math.sin(pitch) * ry, -math.cos(pitch)])
    x = np.array([math.cos(yaw), math.sin(yaw), 0.0])
    x = x - d * (x @ d)
    x /= np.linalg.norm(x)

    def res(q):
        p, R = fk(q)
        return np.concatenate([target - p, 0.05 * (d + R[:, 2]), 0.025 * (x - R[:, 0])])

    for _ in range(iters):
        r = res(q)
        if np.linalg.norm(r) < 2e-4:
            break
        J = np.zeros((9, 5))
        for i in range(5):
            dq = q.copy()
            dq[i] += 1e-5
            J[:, i] = (res(dq) - r) / 1e-5
        step = np.linalg.solve(J.T @ J + 1e-5 * np.eye(5), -J.T @ r)
        m = np.max(np.abs(step))
        if m > 0.25:
            step *= 0.25 / m
        q = np.clip(q + step, _LO, _HI)
    return q, res(q)


_MID = 0.5 * (_LO + _HI)
_HALF = 0.5 * (_HI - _LO)
_AXIS_X = 0.0388
_OPEN = 38.0
_DT = 0.02

S = {}


def reset(seed: int) -> None:
    S.clear()


def _wrap(a, period=2 * math.pi):
    return (a + period / 2) % period - period / 2


def _cyl(p):
    return math.hypot(p[0] - _AXIS_X, p[1]), math.atan2(p[1], p[0] - _AXIS_X)


def _cube_yaw(q):
    # heading of the most horizontal cube axis, so a tumbled cube still works
    R = _quat(*q)
    i = int(np.argmin(np.abs(R[2])))
    return math.atan2(R[1, i], R[0, i])


def _move(sp, goal, step):
    """Advance the setpoint towards goal along a cylindrical path."""
    r0, a0 = _cyl(sp)
    r1, a1 = _cyl(goal)
    dr, da, dz = r1 - r0, _wrap(a1 - a0), goal[2] - sp[2]
    dist = math.sqrt(dr * dr + (0.5 * (r0 + r1) * da) ** 2 + dz * dz)
    if dist <= step:
        return np.array(goal, dtype=float), True
    f = step / dist
    r, a = r0 + f * dr, a0 + f * da
    return np.array([_AXIS_X + r * math.cos(a), r * math.sin(a), sp[2] + f * dz]), False


def _stacked(obs, top, bottom):
    d = np.array(obs[top]) - np.array(obs[bottom])
    return math.hypot(d[0], d[1]) < 0.012 and abs(d[2] - 0.025) < 0.004


def _next_task(obs):
    if not _stacked(obs, "cube_b", "cube_c"):
        return ("cube_b", "cube_c")
    if not _stacked(obs, "cube_a", "cube_b"):
        return ("cube_a", "cube_b")
    return None


def _go(stage):
    S["stage"] = stage
    S["n"] = 0
    S["arrived"] = 0


def _start_pick(obs, task):
    cube = task[0]
    S["task"] = task
    az = _cyl(obs[cube])[1]
    cy = _cube_yaw(obs[cube + "_quat"])
    S["grasp_yaw"] = az + _wrap(cy - az, math.pi / 2)
    S["redo"] = 0
    _go("hover")


def _grasp_tip(obs):
    """Tip position that puts the cube just beside the fixed jaw's inner face."""
    cube = np.array(obs[S["task"][0]], dtype=float)
    x = np.array([math.cos(S["grasp_yaw"]), math.sin(S["grasp_yaw"]), 0.0])
    return cube - 0.0150 * x + np.array([0.0, 0.0, -0.004])


def control(obs: dict, t: float) -> list[float]:
    q_meas = np.array(obs["q"], dtype=float)
    ee = np.array(obs["ee"], dtype=float)

    if not S:
        _start_pick(obs, ("cube_b", "cube_c"))
        _go("start")
        S["grip"] = _OPEN
        S["bias"] = np.zeros(3)
        S["cmd"] = q_meas[:5].copy()
        goal = _grasp_tip(obs)
        goal[2] = 0.07
        az = _cyl(goal)[1]
        sol = np.array([-az, -0.3, 0.3, 1.4, 0.0])
        for _ in range(4):
            sol, _r = ik(goal, 0.0, S["grasp_yaw"], sol, 30)
        S["sol"] = sol
        S["sp"] = goal
        S["goal"] = goal
        S["yaw"] = S["grasp_yaw"]

    S["n"] += 1
    stage, n = S["stage"], S["n"]
    cube_name, sup_name = S["task"]
    cube = np.array(obs[cube_name], dtype=float)
    sup = np.array(obs[sup_name], dtype=float)
    contacts = obs[cube_name + "_contacts"]
    touch_sup = obs["cube_ab_contact" if cube_name == "cube_a" else "cube_bc_contact"]

    if stage == "start":
        cmd_goal = (S["sol"] - _MID) / _HALF * 100.0
        if np.max(np.abs(cmd_goal - q_meas[:5])) < 4.0 or n > 100:
            S["sp"] = ee.copy()
            _go("hover")
        return _output(cmd_goal, q_meas)

    goal = S["goal"]
    speed = 0.08
    yaw_goal = S["yaw"]
    moving = True

    if (stage in ("hover", "descend") and cube_name == "cube_a"
            and not any(contacts) and not _stacked(obs, "cube_b", "cube_c")
            and not _stacked(obs, "cube_a", "cube_b")):
        # the lower level fell: rebuild it first
        _start_pick(obs, ("cube_b", "cube_c"))
        return _output((S["sol"] - _MID) / _HALF * 100.0, q_meas)

    if stage == "hover":
        goal = _grasp_tip(obs)
        goal[2] = max(0.055, cube[2] + 0.043)
        if math.hypot(goal[0] - S["sp"][0], goal[1] - S["sp"][1]) > 0.035:
            # high transit so that a standing tower is not clipped on the way
            goal[2] = max(goal[2], 0.085)
        yaw_goal = S["grasp_yaw"]
        S["grip"] = _OPEN
        speed = 0.18
    elif stage == "descend":
        if not any(contacts):
            goal = _grasp_tip(obs)
        yaw_goal = S["grasp_yaw"]
        speed = 0.06
    elif stage == "close":
        S["grip"] = max(0.0, S["grip"] - 1.5)
        moving = False
    elif stage == "lift":
        speed = 0.09
    elif stage in ("carry", "align", "lower"):
        yaw_goal = S["place_yaw"]
        z = sup[2] + 0.025 + (0.0005 if stage == "lower" else 0.020)
        if stage == "lower":
            # sag or model error can leave the cube hovering: press on gently
            if S["arrived"] > 10 and not touch_sup:
                S["dz"] = min(0.008, S["dz"] + 0.0002)
            z -= S["dz"]
        S["offset"] += 0.3 * (ee - cube - S["offset"])
        goal = np.array([sup[0], sup[1], z]) + S["offset"]
        speed = {"carry": 0.12, "align": 0.05, "lower": 0.03}[stage]
    elif stage == "open":
        S["grip"] = min(_OPEN, S["grip"] + 1.2)
        moving = False
    elif stage == "slide":
        speed = 0.02

    reached = True
    if moving:
        S["sp"], reached = _move(S["sp"], goal, speed * _DT)
        dy = _wrap(yaw_goal - S["yaw"])
        S["yaw"] += max(-0.04, min(0.04, dy))
        reached = reached and abs(dy) < 0.05
    S["arrived"] = S["arrived"] + 1 if reached else 0

    # integral correction of sag / model error using the measured tip
    if stage not in ("open", "close") and not (stage == "lower" and touch_sup):
        gain = 0.06 if reached else 0.015
        S["bias"] = np.clip(S["bias"] + gain * (S["sp"] - ee), -0.035, 0.035)

    err = np.linalg.norm(goal - ee)
    arrived = S["arrived"]

    if stage == "hover":
        S["goal"] = goal
        if (arrived > 5 and err < 0.004) or arrived > 50:
            _go("descend")
    elif stage == "descend":
        S["goal"] = goal
        if (arrived > 6 and err < 0.0035) or arrived > 45:
            _go("close")
    elif stage == "close":
        if n > 40:
            _go("lift")
            top = 0.090 if cube_name == "cube_a" else 0.072
            S["goal"] = np.array([S["sp"][0], S["sp"][1], top])
    elif stage == "lift":
        if arrived > 15:
            if cube[2] > 0.045 and contacts[0] > 0 and contacts[1] > 0:
                _go("carry")
                S["offset"] = ee - cube
                sy = _cube_yaw(obs[sup_name + "_quat"])
                cy = _cube_yaw(obs[cube_name + "_quat"])
                S["place_yaw"] = S["yaw"] + _wrap(sy - cy, math.pi / 2)
            else:
                _start_pick(obs, S["task"])
    elif stage in ("carry", "align", "lower"):
        dropped = not contacts[0] and not contacts[1] and np.linalg.norm(cube - ee) > 0.035
        if dropped:
            _start_pick(obs, _next_task(obs) or S["task"])
            S["sp"] = ee + np.array([0.0, 0.0, 0.02])
        elif stage == "carry":
            if arrived > 3 or n > 150:
                _go("align")
                S["good"] = 0
        elif stage == "align":
            xy = math.hypot(cube[0] - sup[0], cube[1] - sup[1])
            S["good"] = S["good"] + 1 if xy < 0.003 else 0
            if S["good"] > 8 or n > 130:
                S["touch"] = 0
                S["dz"] = 0.0
                _go("lower")
        else:
            S["touch"] = S["touch"] + 1 if touch_sup else 0
            resting = touch_sup and cube[2] - sup[2] < 0.0265
            if (resting and S["touch"] > 4) or S["touch"] > 15 or arrived > 60:
                off = math.hypot(cube[0] - sup[0], cube[1] - sup[1])
                bad = off > 0.0075 or cube[2] - sup[2] > 0.029
                if bad and S["redo"] < 2 and t < 23.0:
                    # still holding the cube: lift a little and line up again
                    S["redo"] += 1
                    S["good"] = 0
                    _go("align")
                else:
                    _go("open")
    elif stage == "open":
        if n > 40:
            # move the fixed jaw away from the cube before lifting
            _go("slide")
            x = np.array([math.cos(S["yaw"]), math.sin(S["yaw"]), 0.0])
            S["goal"] = S["sp"] - 0.005 * x + np.array([0.0, 0.0, 0.002])
    elif stage == "slide":
        if arrived > 5:
            _go("retreat")
            S["goal"] = np.array([S["sp"][0], S["sp"][1], sup[2] + 0.078])
    elif stage == "retreat":
        if contacts[0] or contacts[1]:
            # the cube is snagged on a jaw: open wider
            S["grip"] = min(60.0, S["grip"] + 1.0)
        if(arrived > 3 and ee[2] > sup[2] + 0.065) or arrived > 30:
            task = _next_task(obs)
            if task is None:
                _go("done")
            else:
                _start_pick(obs, task)
    elif stage == "done":
        touched = any(any(obs[c + "_contacts"]) for c in ("cube_a", "cube_b", "cube_c"))
        if touched and n > 10 and S["goal"][2] < 0.12:
            # still resting against a cube: rise straight up until clear
            S["goal"] = S["goal"] + np.array([0.0, 0.0, 0.001])
        if n > 60:
            task = _next_task(obs)
            if task is not None:
                _start_pick(obs, task)

    S["sol"], _r = ik(S["sp"] + S["bias"], 0.0, S["yaw"], S["sol"], 6)
    return _output((S["sol"] - _MID) / _HALF * 100.0, q_meas)


def _output(cmd_goal, q_meas):
    cmd = S["cmd"] + np.clip(cmd_goal - S["cmd"], -2.5, 2.5)
    cmd = np.clip(cmd, q_meas[:5] - 12.0, q_meas[:5] + 12.0)
    cmd = np.clip(cmd, -100.0, 100.0)
    S["cmd"] = cmd
    grip = min(100.0, max(0.0, S["grip"], q_meas[5] - 12.0))
    return [float(v) for v in cmd] + [float(grip)]
