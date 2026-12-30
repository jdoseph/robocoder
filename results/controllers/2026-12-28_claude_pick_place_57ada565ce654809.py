"""Pick-and-place state machine with rate-limited position targets."""
import math

DT = 0.02
CARRY_Z = 0.25   # fingertips at 0.21, well above the 0.10 m wall
GRASP_Z = 0.042
CLOSE = 0.04

_s = {}


def reset(seed: int = 0) -> None:
    _s.clear()


def _go(phase):
    _s["phase"] = phase
    _s["timer"] = 0.0


def _move(goal_x, goal_z, vmax, amax=1.2):
    """Advance the commanded target toward the goal with bounded speed and acceleration."""
    dx = goal_x - _s["x"]
    dz = goal_z - _s["z"]
    dist = math.hypot(dx, dz)
    if dist < 1e-6:
        _s["vx"] = _s["vz"] = 0.0
        return
    speed = min(vmax, math.sqrt(2 * amax * dist), dist / DT)
    wx, wz = dx / dist * speed, dz / dist * speed
    ex, ez = wx - _s["vx"], wz - _s["vz"]
    e = math.hypot(ex, ez)
    lim = amax * DT
    if e > lim:
        ex, ez = ex * lim / e, ez * lim / e
    _s["vx"] += ex
    _s["vz"] += ez
    _s["x"] += _s["vx"] * DT
    _s["z"] += _s["vz"] * DT


def control(obs: dict, t: float) -> list[float]:
    gx, gz = obs["gripper"]
    gvx, gvz = obs["gripper_vel"]
    bx, bz = obs["box"]
    bvx, bvz = obs["box_vel"]
    pad = obs["pad_x"]

    if "phase" not in _s or t == 0.0:
        _s.clear()
        _s.update(x=gx, z=gz, vx=0.0, vz=0.0, close=0.0)
        _go("approach")

    phase = _s["phase"]
    _s["timer"] += DT
    speed = math.hypot(gvx, gvz)
    box_still = math.hypot(bvx, bvz) < 0.02

    # Box dropped while being carried: fetch it again.
    if phase in ("lift", "carry", "lower") and (abs(bx - gx) > 0.05 or abs(bz - gz) > 0.05):
        _go("approach")
        phase = "approach"

    if phase == "approach":
        # Open fingers, travel high to above the box.
        _s["close"] = 0.0
        if _s["z"] < CARRY_Z - 0.02 and abs(gx - bx) > 0.02:
            _move(_s["x"], CARRY_Z, 0.5)
        else:
            _move(bx, CARRY_Z, 0.6)
        if abs(gx - bx) < 0.01 and abs(gz - CARRY_Z) < 0.03 and speed < 0.08:
            _go("descend")

    elif phase == "descend":
        _move(bx, GRASP_Z, 0.35)
        if abs(gz - GRASP_Z) < 0.006 and abs(gx - bx) < 0.012 and speed < 0.03:
            _go("grasp")
        elif _s["timer"] > 3.0:
            _go("approach")

    elif phase == "grasp":
        _move(_s["x"], GRASP_Z, 0.1)
        _s["close"] = min(CLOSE, _s["close"] + 0.1 * DT)
        if _s["timer"] > 0.65:
            if obs["gap"] > 0.055:
                _go("lift")
            else:
                _go("approach")

    elif phase == "lift":
        _move(_s["x"], CARRY_Z, 0.4)
        if gz > CARRY_Z - 0.01:
            _go("carry")

    elif phase == "carry":
        goal = pad - (bx - gx)
        _move(goal, CARRY_Z, 0.55, 0.9)
        if abs(bx - pad) < 0.012 and abs(gvx) < 0.04 and abs(bvx) < 0.05:
            _go("lower")

    elif phase == "lower":
        goal = pad - (bx - gx)
        _move(goal, 0.04, 0.25)
        if bz < 0.033 and gz < 0.046 and speed < 0.02 and box_still:
            _go("release")
        elif _s["timer"] > 3.0 and bz < 0.035:
            _go("release")

    elif phase == "release":
        _move(_s["x"], _s["z"], 0.1)
        _s["close"] = max(0.0, _s["close"] - 0.08 * DT)
        if _s["timer"] > 0.6:
            _go("retreat")

    elif phase == "retreat":
        _s["close"] = 0.0
        _move(_s["x"], 0.2, 0.25)
        # Missed the pad: pick the box up and try again.
        if gz > 0.18 and box_still and (abs(bx - pad) > 0.028 or bz > 0.035):
            _go("approach")

    return [float(_s["x"]), float(_s["z"]), float(_s["close"])]
