"""Pick-and-place state machine with rate-limited position targets."""
import math

DT = 0.02
SAFE_Z = 0.30      # travel height, clears the 0.10 m wall with the box held
GRASP_Z = 0.045    # finger-centre height for grasping
CLOSE = 0.04

_s = {}


def reset(seed: int = 0) -> None:
    _s.clear()
    _s.update(phase="rise", sp=None, v=0.0, close=0.0, timer=0.0, x=0.0)


reset()


def _go(phase):
    _s["phase"] = phase
    _s["timer"] = 0.0
    _s["v"] = 0.0


def _move(goal, vmax, acc):
    """Advance the setpoint along a straight line with a smooth speed profile."""
    sp = _s["sp"]
    dx, dz = goal[0] - sp[0], goal[1] - sp[1]
    d = math.hypot(dx, dz)
    if d < 1e-9:
        _s["v"] = 0.0
        return
    v = min(vmax, _s["v"] + acc * DT, math.sqrt(2 * acc * d))
    _s["v"] = v
    k = min(1.0, max(v * DT, 0.0005) / d)
    sp[0] += dx * k
    sp[1] += dz * k


def _arrived(obs, goal, tol=0.008, vtol=0.03):
    g, v, sp = obs["gripper"], obs["gripper_vel"], _s["sp"]
    return (math.hypot(goal[0] - sp[0], goal[1] - sp[1]) < 1e-3
            and math.hypot(goal[0] - g[0], goal[1] - g[1]) < tol
            and math.hypot(v[0], v[1]) < vtol)


def control(obs: dict, t: float) -> list[float]:
    gx, gz = obs["gripper"]
    bx, bz = obs["box"]
    pad = obs["pad_x"]
    if _s["sp"] is None:
        _s["sp"] = [gx, gz]
        _s["x"] = gx
    _s["timer"] += DT
    p = _s["phase"]

    # Box lost while being carried: start over.
    if p in ("lift", "carry", "lower") and (abs(bx - gx) > 0.05 or abs(bz - gz) > 0.06):
        _s["x"] = gx
        _s["close"] = 0.0
        _go("rise")
        p = "rise"

    if p == "rise":
        goal = (_s["x"], SAFE_Z)
        _move(goal, 0.5, 2.0)
        if _arrived(obs, goal, 0.02, 0.08):
            _go("above")
    elif p == "above":
        goal = (bx, SAFE_Z)
        _move(goal, 0.7, 1.5)
        if _arrived(obs, goal):
            _go("descend")
    elif p == "descend":
        goal = (bx, GRASP_Z)
        _move(goal, 0.4, 1.2)
        if _arrived(obs, goal):
            _s["x"] = _s["sp"][0]
            _go("grasp")
    elif p == "grasp":
        _s["close"] = min(CLOSE, _s["close"] + 0.12 * DT)
        if _s["timer"] > 0.55:
            _go("lift")
    elif p == "lift":
        goal = (_s["x"], SAFE_Z)
        _move(goal, 0.4, 1.0)
        if _arrived(obs, goal, 0.02, 0.05):
            _go("carry")
    elif p == "carry":
        goal = (pad - (bx - gx), SAFE_Z)
        _move(goal, 0.6, 1.0)
        if _arrived(obs, goal, 0.01, 0.03):
            _go("lower")
    elif p == "lower":
        # Put the box centre at z = 0.03 over the pad, correcting grasp offsets.
        goal = (pad - (bx - gx), max(0.04, 0.031 + (gz - bz)))
        _move(goal, 0.35, 0.8)
        if (bz < 0.033 and abs(obs["gripper_vel"][1]) < 0.02) or _s["timer"] > 3.0:
            _s["x"] = _s["sp"][0]
            _go("release")
    elif p == "release":
        _s["close"] = max(0.0, _s["close"] - 0.08 * DT)
        if _s["timer"] > 0.7:
            _go("retreat")
    elif p == "retreat":
        goal = (_s["x"], 0.22)
        _move(goal, 0.3, 1.0)
        # If the box ended up off the pad, try again.
        if _arrived(obs, goal, 0.02, 0.05) and _s["timer"] > 1.5 and abs(bx - pad) > 0.028:
            _go("rise")

    return [float(_s["sp"][0]), float(_s["sp"][1]), float(_s["close"])]
