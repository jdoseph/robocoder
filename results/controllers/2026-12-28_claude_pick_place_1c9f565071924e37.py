"""Pick-and-place state machine with rate-limited position targets."""

DT = 0.02
APPROACH_Z = 0.20   # fingertips clear both the box and the wall
CARRY_Z = 0.28      # high enough to clear the 0.10 m wall with the box held
GRASP_Z = 0.045

s = {}


def reset(seed: int) -> None:
    s.clear()


def _go(phase, t):
    s["phase"] = phase
    s["t0"] = t


def _step(cur, goal, speed):
    d = speed * DT
    return cur + max(-d, min(d, goal - cur))


def control(obs: dict, t: float) -> list[float]:
    gx, gz = obs["gripper"]
    vx, vz = obs["gripper_vel"]
    bx, bz = obs["box"]
    pad = obs["pad_x"]

    if "phase" not in s:
        s.update(phase="approach", t0=t, x=gx, z=gz, close=0.0)

    phase = s["phase"]
    elapsed = t - s["t0"]
    still = abs(vx) < 0.02 and abs(vz) < 0.02

    def at(x, z, tol=0.006):
        return abs(gx - x) < tol and abs(gz - z) < tol and still

    def move(x, z, speed_x, speed_z):
        s["x"] = _step(s["x"], x, speed_x)
        s["z"] = _step(s["z"], z, speed_z)

    # Lost the box while carrying it: start over.
    if phase in ("lift", "carry", "lower"):
        if abs(bx - gx) > 0.05 or abs(bz - gz) > 0.06:
            _go("approach", t)
            phase, elapsed = "approach", 0.0

    if phase == "approach":
        s["close"] = 0.0
        # Rise first if low, so the open fingers do not clip the box.
        if abs(s["x"] - bx) > 0.01 and s["z"] < APPROACH_Z - 0.01:
            move(s["x"], APPROACH_Z, 0.0, 0.5)
        else:
            move(bx, APPROACH_Z, 0.6, 0.5)
        if at(bx, APPROACH_Z, 0.01):
            _go("descend", t)

    elif phase == "descend":
        move(bx, GRASP_Z, 0.2, 0.25)
        if at(bx, GRASP_Z):
            _go("grasp", t)

    elif phase == "grasp":
        s["close"] = 0.04
        if elapsed > 0.5:
            _go("lift", t)

    elif phase == "lift":
        move(s["x"], CARRY_Z, 0.0, 0.3)
        if gz > CARRY_Z - 0.01:
            _go("carry", t)

    elif phase == "carry":
        goal = pad + (gx - bx)   # compensate for an off-centre grasp
        move(goal, CARRY_Z, 0.4, 0.3)
        if abs(bx - pad) < 0.012 and still:
            _go("lower", t)

    elif phase == "lower":
        goal = pad + (gx - bx)
        move(goal, GRASP_Z, 0.05, 0.2)
        if (bz < 0.033 and gz < GRASP_Z + 0.008) or (at(s["x"], GRASP_Z) and elapsed > 2.0):
            _go("release", t)

    elif phase == "release":
        s["close"] = _step(s["close"], 0.0, 0.15)
        if elapsed > 0.5:
            _go("retreat", t)

    elif phase == "retreat":
        s["close"] = 0.0
        move(s["x"], 0.25, 0.0, 0.2)
        # Retry if the box did not end up on the pad.
        if gz > 0.2 and elapsed > 1.5 and (abs(bx - pad) > 0.028 or bz > 0.035):
            _go("approach", t)

    return [float(s["x"]), float(s["z"]), float(s["close"])]
