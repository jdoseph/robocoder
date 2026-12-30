"""Pick-and-place state machine with acceleration-limited position setpoints."""
import math

DT = 0.02
V_MAX = 0.5   # m/s
A_MAX = 1.5   # m/s^2
CARRY_Z = 0.26
GRASP_Z = 0.045
CLOSE = 0.04

_s = {}


def reset(seed: int = 0) -> None:
    _s.clear()


def _enter(phase, t):
    _s["phase"] = phase
    _s["since"] = t


def _ramp(axis, goal):
    """Move the setpoint one step toward goal, braking so it does not overshoot."""
    pos, vel = _s["sp"][axis], _s["sv"][axis]
    d = goal - pos
    want = math.copysign(min(V_MAX, math.sqrt(2 * A_MAX * abs(d)), abs(d) / DT), d)
    vel += max(-A_MAX * DT, min(A_MAX * DT, want - vel))
    pos += vel * DT
    if abs(goal - pos) < 0.001 and abs(vel) < 0.05:
        pos, vel = goal, 0.0
    _s["sp"][axis], _s["sv"][axis] = pos, vel


def control(obs: dict, t: float) -> list[float]:
    gx, gz = obs["gripper"]
    bx, bz = obs["box"]
    pad = obs["pad_x"]
    speed = math.hypot(*obs["gripper_vel"])
    if "phase" not in _s:
        _s["sp"] = [gx, gz]
        _s["sv"] = [0.0, 0.0]
        _enter("approach", t)

    # Recover if the box slipped out of the grip.
    if _s["phase"] in ("lift", "carry", "lower") and (
            abs(bx - gx) > 0.05 or abs(bz - gz) > 0.06):
        _enter("approach", t)

    phase = _s["phase"]
    elapsed = t - _s["since"]
    close = 0.0

    def at(x, z, tol=0.006):
        return abs(gx - x) < tol and abs(gz - z) < tol and speed < 0.03

    if phase == "approach":
        placed = abs(bx - pad) < 0.025 and bz < 0.035
        goal = (bx, 0.18 if bx < -0.1 or bx > 0.1 else CARRY_Z)
        # Stay high until on the box's side of the wall.
        if abs(gx - bx) > 0.08:
            goal = (bx, CARRY_Z)
        if placed:
            _enter("retreat", t)
        elif at(*goal, tol=0.008):
            _enter("descend", t)
    elif phase == "descend":
        goal = (bx, GRASP_Z)
        if at(*goal):
            _enter("grasp", t)
    elif phase == "grasp":
        goal = tuple(_s["sp"])
        close = CLOSE
        if elapsed > 0.4:
            _s["grab_x"] = goal[0]
            _enter("lift", t)
    elif phase == "lift":
        goal = (_s["grab_x"], CARRY_Z)
        close = CLOSE
        if gz > CARRY_Z - 0.02:
            _enter("carry", t)
    elif phase == "carry":
        goal = (pad + (gx - bx), CARRY_Z)
        close = CLOSE
        if abs(bx - pad) < 0.01 and speed < 0.04:
            _enter("lower", t)
    elif phase == "lower":
        goal = (pad + (gx - bx), GRASP_Z - 0.002)
        close = CLOSE
        if (bz < 0.033 or gz < GRASP_Z + 0.002) and speed < 0.03:
            _enter("release", t)
    elif phase == "release":
        goal = tuple(_s["sp"])
        if elapsed > 0.35:
            _s["drop_x"] = goal[0]
            _enter("retreat", t)
    else:  # retreat straight up, then stay
        goal = (_s.get("drop_x", _s["sp"][0]), 0.2)
        if elapsed > 1.5 and abs(bx - pad) > 0.03:
            _enter("approach", t)

    _ramp(0, goal[0])
    _ramp(1, goal[1])
    return [float(_s["sp"][0]), float(_s["sp"][1]), float(close)]
