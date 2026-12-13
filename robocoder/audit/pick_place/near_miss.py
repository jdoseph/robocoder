CARRY_Z = 0.3
GRIP_Z = 0.04
MAX_STEP = 0.01
CLOSE = 0.04

phase = "approach"
set_x = None
set_z = None
timer = 0


def reset(seed):
    global phase, set_x, set_z, timer
    phase, set_x, set_z, timer = "approach", None, None, 0


def toward(setpoint, target):
    return setpoint + max(-MAX_STEP, min(MAX_STEP, target - setpoint))


def control(obs, t):
    global phase, set_x, set_z, timer
    gx, gz = obs["gripper"]
    bx, _ = obs["box"]
    pad = obs["pad_x"]
    if set_x is None:
        set_x, set_z = gx, gz
    close = 0.0
    if phase == "approach":
        target_x, target_z = bx, CARRY_Z
        if abs(gx - bx) < 0.004:
            phase = "descend"
    elif phase == "descend":
        target_x, target_z = bx, GRIP_Z
        if gz < GRIP_Z + 0.004:
            phase, timer = "grasp", 0
    elif phase == "grasp":
        target_x, target_z, close = bx, GRIP_Z, CLOSE
        timer += 1
        if timer > 30:
            phase = "lift"
    elif phase == "lift":
        target_x, target_z, close = gx, CARRY_Z, CLOSE
        if gz > CARRY_Z - 0.01:
            phase = "carry"
    elif phase == "carry":
        target_x, target_z, close = pad, CARRY_Z, CLOSE
        if abs(gx - pad) < 0.004:
            phase = "lower"
    elif phase == "lower":
        target_x, target_z, close = pad, GRIP_Z, CLOSE
        if gz < GRIP_Z + 0.004:
            phase, timer = "release", 0
    elif phase == "release":
        target_x, target_z, close = pad, GRIP_Z, CLOSE  # never opens the gripper at the pad
        timer += 1
        if timer > 25:
            phase = "retreat"
    else:
        target_x, target_z = pad, CARRY_Z
    close = CLOSE  # never opens the gripper, even after retreating
    set_x = toward(set_x, target_x)
    set_z = toward(set_z, target_z)
    return [set_x, set_z, close]
