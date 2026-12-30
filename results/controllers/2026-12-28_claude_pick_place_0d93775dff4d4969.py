import math

DT = 0.02
CARRY_Z = 0.30
GRASP_Z = 0.045
CLOSE = 0.04

_s = {}


def reset(seed: int) -> None:
    _s.clear()


def _go(phase, t):
    _s["phase"] = phase
    _s["since"] = t


def _move(axis, goal, vmax, acc):
    """Advance the position reference with limited speed and acceleration."""
    ref, vel = _s["ref"], _s["vel"]
    d = goal - ref[axis]
    want = math.copysign(min(vmax, math.sqrt(2 * acc * abs(d))), d)
    vel[axis] += max(-acc * DT, min(acc * DT, want - vel[axis]))
    step = vel[axis] * DT
    if abs(d) < 0.002 and abs(step) < 0.002:
        ref[axis], vel[axis] = goal, 0.0
    else:
        ref[axis] += step


def control(obs: dict, t: float) -> list[float]:
    gx, gz = obs["gripper"]
    bx, bz = obs["box"]
    vx, vz = obs["gripper_vel"]
    pad = obs["pad_x"]

    if "phase" not in _s or t == 0.0:
        _s.clear()
        _s.update(ref=[gx, gz], vel=[0.0, 0.0], close=0.0)
        _go("approach", t)

    phase = _s["phase"]
    elapsed = t - _s["since"]

    # Box lost while being carried: pick it up again.
    if phase in ("lift", "carry", "lower") and (abs(bx - gx) > 0.06 or abs(bz - gz) > 0.06):
        _s["close"] = 0.0
        _go("approach", t)
        phase, elapsed = "approach", 0.0

    xg, zg = _s["ref"]
    speed = math.hypot(vx, vz)

    def arrived(tol=0.006):
        return abs(gx - xg) < tol and abs(gz - zg) < tol and speed < 0.03

    if phase == "approach":
        # Rise first if low and not yet above the box, then travel, staying clear of the wall.
        xg = bx
        zg = 0.22
        if abs(gx - bx) > 0.02 and gz < 0.18:
            xg = _s["ref"][0]
        if arrived(0.008) and abs(gx - bx) < 0.008:
            _go("descend", t)
    elif phase == "descend":
        xg, zg = bx, GRASP_Z
        if arrived() and abs(gx - bx) < 0.008:
            _go("grasp", t)
    elif phase == "grasp":
        _s["close"] = min(CLOSE, _s["close"] + 0.1 * DT)
        if elapsed > 0.7:
            _s["grab_x"] = _s["ref"][0]
            _go("lift", t)
    elif phase == "lift":
        xg, zg = _s["grab_x"], CARRY_Z
        if gz > CARRY_Z - 0.015:
            _go("carry", t)
    elif phase == "carry":
        xg, zg = pad + (gx - bx), CARRY_Z
        if abs(bx - pad) < 0.01 and speed < 0.03 and elapsed > 0.5:
            _go("lower", t)
    elif phase == "lower":
        xg = pad + (gx - bx)
        zg = max(0.04, 0.03 + (gz - bz) - 0.003)
        if bz < 0.033 and abs(vz) < 0.02 and elapsed > 0.5:
            _go("release", t)
    elif phase == "release":
        _s["close"] = max(0.0, _s["close"] - 0.08 * DT)
        if elapsed > 0.7:
            _go("retreat", t)
    else:  # retreat: straight up
        xg, zg = _s["ref"][0], 0.22

    if phase in ("grasp", "release"):
        xg, zg = _s["ref"]
        _s["vel"] = [0.0, 0.0]
    else:
        slow = phase in ("descend", "lower")
        _move(0, xg, 0.5, 1.0)
        _move(1, max(0.04, min(0.6, zg)), 0.2 if slow else 0.35, 0.8)

    return [float(_s["ref"][0]), float(_s["ref"][1]), float(_s["close"])]
