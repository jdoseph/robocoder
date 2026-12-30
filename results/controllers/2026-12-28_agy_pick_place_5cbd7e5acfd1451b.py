import math

X_MIN, X_MAX = -0.85, 0.85
Z_MIN, Z_MAX = 0.04, 0.60
CLOSE_MIN, CLOSE_MAX = 0.0, 0.04

Z_SAFE = 0.30
GRASP_Z_OFFSET = 0.015
GRASP_Z_MIN = 0.044


def _clamp(val: float, lo: float, hi: float) -> float:
    if val < lo:
        return lo
    if val > hi:
        return hi
    return val


def _step_axis(
    pos: float,
    vel: float,
    goal: float,
    actual: float,
    v_max: float,
    a_max: float,
    dt: float,
    max_lead: float = 0.04,
) -> tuple[float, float]:
    err = goal - pos
    dist = abs(err)
    if dist < 1e-5 and abs(vel) < 1e-4:
        return goal, 0.0

    # Smooth braking curve whose required deceleration never exceeds a_max:
    # linear zone (k_v * dist) for small dist, sqrt(a_max * dist) for larger dist.
    k_v = 8.0
    v_brake = min(v_max, k_v * dist, math.sqrt(a_max * dist))
    v_des = v_brake if err >= 0.0 else -v_brake

    dv = _clamp(v_des - vel, -a_max * dt, a_max * dt)
    new_vel = vel + dv
    new_pos = pos + new_vel * dt

    if (err > 0.0 and new_pos > goal) or (err < 0.0 and new_pos < goal):
        new_pos = goal
        new_vel = 0.0

    if new_pos > actual + max_lead:
        new_pos = actual + max_lead
        if new_vel > 0.0:
            new_vel = 0.0
    elif new_pos < actual - max_lead:
        new_pos = actual - max_lead
        if new_vel < 0.0:
            new_vel = 0.0

    return new_pos, new_vel


def _step_scalar(val: float, target: float, rate: float, dt: float) -> float:
    diff = target - val
    step = rate * dt
    if abs(diff) <= step:
        return target
    return val + (step if diff > 0.0 else -step)


_state: dict | None = None


def reset(seed: int = 0) -> None:
    global _state
    _state = None


def _init_state(obs: dict, t: float) -> dict:
    gx, gz = float(obs["gripper"][0]), float(obs["gripper"][1])
    fc = float(obs["finger_close"])
    return {
        "phase": "APPROACH_BOX",
        "phase_t": 0.0,
        "prev_t": t,
        "cmd_x": _clamp(gx, X_MIN, X_MAX),
        "cmd_z": _clamp(gz, Z_MIN, Z_MAX),
        "cmd_vx": 0.0,
        "cmd_vz": 0.0,
        "cmd_close": _clamp(fc, CLOSE_MIN, CLOSE_MAX),
        "hold_x": _clamp(gx, X_MIN, X_MAX),
        "hold_z": _clamp(gz, Z_MIN, Z_MAX),
        "grasp_hold_t": 0.0,
    }


def _enter_phase(s: dict, phase: str, hold_x: float | None = None, hold_z: float | None = None) -> None:
    s["phase"] = phase
    s["phase_t"] = 0.0
    if hold_x is not None:
        s["hold_x"] = _clamp(hold_x, X_MIN, X_MAX)
    if hold_z is not None:
        s["hold_z"] = _clamp(hold_z, Z_MIN, Z_MAX)
    if phase == "GRASP":
        s["grasp_hold_t"] = 0.0


def control(obs: dict, t: float) -> list[float]:
    global _state

    t = float(t)
    if _state is None or t < _state["prev_t"] or (t == 0.0 and _state["prev_t"] > 0.0):
        _state = _init_state(obs, t)

    s = _state
    raw_dt = t - s["prev_t"]
    dt = raw_dt if 0.001 <= raw_dt <= 0.1 else 0.02
    s["prev_t"] = t
    s["phase_t"] += dt

    gx, gz = float(obs["gripper"][0]), float(obs["gripper"][1])
    gvx, gvz = float(obs["gripper_vel"][0]), float(obs["gripper_vel"][1])
    gap = float(obs["gap"])
    bx, bz = float(obs["box"][0]), float(obs["box"][1])
    bvx, bvz = float(obs["box_vel"][0]), float(obs["box_vel"][1])
    pad_x = float(obs["pad_x"])

    phase = s["phase"]

    goal_x = s["hold_x"]
    goal_z = s["hold_z"]
    v_max_x, a_max_x = 0.40, 1.0
    v_max_z, a_max_z = 0.30, 1.0
    close_target = s["cmd_close"]
    close_rate = 0.20

    if phase == "APPROACH_BOX":
        close_target = 0.0
        close_rate = 0.25
        goal_x = _clamp(bx, X_MIN, X_MAX)
        goal_z = Z_SAFE
        v_max_x, a_max_x = 0.75, 2.0
        v_max_z, a_max_z = 0.40, 1.5

        if (
            abs(gx - bx) < 0.008
            and abs(gvx) < 0.025
            and abs(bvx) < 0.025
            and gz > 0.22
            and gap > 0.11
        ):
            _enter_phase(s, "DESCEND_BOX", hold_x=bx, hold_z=Z_SAFE)

    elif phase == "DESCEND_BOX":
        close_target = 0.0
        close_rate = 0.25
        z_grasp = _clamp(bz + GRASP_Z_OFFSET, GRASP_Z_MIN, 0.50)
        goal_x = _clamp(bx, X_MIN, X_MAX)
        goal_z = z_grasp
        v_max_x, a_max_x = 0.35, 1.2
        v_max_z, a_max_z = (0.35, 1.2) if gz > 0.10 else (0.15, 1.0)

        if gz < 0.12 and abs(gx - bx) > 0.028:
            _enter_phase(s, "RECOVER", hold_x=gx, hold_z=gz)
        elif (
            abs(gz - z_grasp) < 0.004
            and abs(gx - bx) < 0.008
            and abs(gvz) < 0.02
            and abs(gvx) < 0.02
        ):
            _enter_phase(s, "GRASP", hold_x=bx, hold_z=z_grasp)

    elif phase == "GRASP":
        if gap > 0.068:
            s["hold_x"] = _clamp(bx, X_MIN, X_MAX)
        goal_x = s["hold_x"]
        goal_z = s["hold_z"]
        v_max_x, a_max_x = 0.20, 0.8
        v_max_z, a_max_z = 0.20, 0.8

        close_target = CLOSE_MAX
        close_rate = 0.18 if s["cmd_close"] < 0.032 else 0.045

        if s["cmd_close"] >= CLOSE_MAX - 1e-4:
            s["grasp_hold_t"] += dt

        if s["grasp_hold_t"] >= 0.14:
            if gap > 0.053 and abs(bx - gx) < 0.025:
                _enter_phase(s, "LIFT", hold_x=gx, hold_z=Z_SAFE)
            else:
                _enter_phase(s, "RECOVER", hold_x=gx, hold_z=gz)

    elif phase == "LIFT":
        close_target = CLOSE_MAX
        close_rate = 0.20
        goal_x = s["hold_x"]
        goal_z = Z_SAFE
        v_max_x, a_max_x = 0.20, 0.8
        v_max_z, a_max_z = 0.32, 1.0

        if gz > 0.11 and (bz < 0.055 or gap < 0.053 or abs(bx - gx) > 0.055):
            _enter_phase(s, "RECOVER", hold_x=gx, hold_z=gz)
        elif gz >= 0.28 and bz >= 0.21:
            _enter_phase(s, "CARRY", hold_x=gx, hold_z=Z_SAFE)

    elif phase == "CARRY":
        close_target = CLOSE_MAX
        close_rate = 0.20
        box_offset_x = _clamp(bx - gx, -0.025, 0.025)
        goal_x = _clamp(pad_x - box_offset_x, X_MIN, X_MAX)
        goal_z = _clamp(Z_SAFE + max(0.0, 0.25 - bz), Z_SAFE, 0.42)
        v_max_x, a_max_x = 0.48, 1.1
        v_max_z, a_max_z = 0.25, 0.8

        if gap < 0.053 or abs(bx - gx) > 0.06 or (gz - bz) > 0.08:
            _enter_phase(s, "RECOVER", hold_x=gx, hold_z=gz)
        elif abs(bx - pad_x) < 0.008 and abs(gvx) < 0.025 and abs(bvx) < 0.025:
            _enter_phase(s, "LOWER", hold_x=goal_x, hold_z=gz)

    elif phase == "LOWER":
        close_target = CLOSE_MAX
        close_rate = 0.20
        if bz > 0.036:
            box_offset_x = _clamp(bx - gx, -0.025, 0.025)
            s["hold_x"] = _clamp(pad_x - box_offset_x, X_MIN, X_MAX)
        goal_x = s["hold_x"]

        dz_est = _clamp(gz - bz, 0.010, 0.040)
        goal_z = _clamp(0.030 + dz_est - 0.002, Z_MIN, Z_MAX)

        v_max_x, a_max_x = 0.20, 0.6
        if bz > 0.09:
            v_max_z, a_max_z = 0.28, 0.9
        elif bz > 0.05:
            v_max_z, a_max_z = 0.14, 0.6
        else:
            v_max_z, a_max_z = 0.06, 0.5

        if bz > 0.045 and (gap < 0.053 or abs(bx - gx) > 0.06 or (gz - bz) > 0.08):
            _enter_phase(s, "RECOVER", hold_x=gx, hold_z=gz)
        elif bz <= 0.035 and gap < 0.053:
            _enter_phase(s, "RELEASE", hold_x=gx, hold_z=max(Z_MIN, gz))
        elif (
            bz <= 0.0315
            or (gz <= 0.042 and bz <= 0.034 and abs(gvz) < 0.015)
            or (bz <= 0.0335 and abs(bvz) < 0.005 and abs(gvz) < 0.008 and s["phase_t"] > 0.6)
        ):
            _enter_phase(s, "SETTLE_PLACE", hold_x=gx, hold_z=max(Z_MIN, gz))

    elif phase == "SETTLE_PLACE":
        close_target = CLOSE_MAX
        close_rate = 0.20
        goal_x = s["hold_x"]
        goal_z = s["hold_z"]
        v_max_x, a_max_x = 0.15, 0.8
        v_max_z, a_max_z = 0.15, 0.8

        if gap < 0.053:
            _enter_phase(s, "RELEASE", hold_x=s["hold_x"], hold_z=s["hold_z"])
        elif (
            s["phase_t"] >= 0.12
            and abs(bvx) < 0.01
            and abs(bvz) < 0.01
            and abs(gvx) < 0.01
            and abs(gvz) < 0.01
        ) or s["phase_t"] >= 0.6:
            _enter_phase(s, "RELEASE", hold_x=s["hold_x"], hold_z=s["hold_z"])

    elif phase == "RELEASE":
        close_target = 0.0
        close_rate = 0.16
        goal_x = s["hold_x"]
        goal_z = s["hold_z"]
        v_max_x, a_max_x = 0.15, 0.8
        v_max_z, a_max_z = 0.15, 0.8

        if gap >= 0.10 and s["cmd_close"] <= 0.001:
            _enter_phase(s, "HOLD_DONE", hold_x=s["hold_x"], hold_z=s["hold_z"])

    elif phase == "HOLD_DONE":
        close_target = 0.0
        close_rate = 0.25
        goal_x = s["hold_x"]
        goal_z = s["hold_z"]
        v_max_x, a_max_x = 0.15, 0.8
        v_max_z, a_max_z = 0.15, 0.8

        box_speed = math.hypot(bvx, bvz)
        if s["phase_t"] > 0.7 and t < 15.0 and bz < 0.035 and box_speed < 0.02 and abs(bx - pad_x) >= 0.028:
            _enter_phase(s, "RECOVER", hold_x=gx, hold_z=gz)

    elif phase == "RECOVER":
        close_target = 0.0
        close_rate = 0.25
        goal_x = s["hold_x"]
        if gap >= 0.09 or abs(bx - gx) > 0.05 or bz < gz - 0.05:
            goal_z = Z_SAFE
        else:
            goal_z = s["hold_z"]
        v_max_x, a_max_x = 0.20, 0.8
        v_max_z, a_max_z = 0.40, 1.5

        if gz >= 0.27 and gap >= 0.11:
            _enter_phase(s, "APPROACH_BOX", hold_x=gx, hold_z=Z_SAFE)

    s["cmd_x"], s["cmd_vx"] = _step_axis(
        s["cmd_x"], s["cmd_vx"], goal_x, gx, v_max_x, a_max_x, dt
    )
    s["cmd_z"], s["cmd_vz"] = _step_axis(
        s["cmd_z"], s["cmd_vz"], goal_z, gz, v_max_z, a_max_z, dt
    )
    s["cmd_close"] = _step_scalar(s["cmd_close"], close_target, close_rate, dt)

    x_out = _clamp(s["cmd_x"], X_MIN, X_MAX)
    z_out = _clamp(s["cmd_z"], Z_MIN, Z_MAX)
    c_out = _clamp(s["cmd_close"], CLOSE_MIN, CLOSE_MAX)
    return [float(x_out), float(z_out), float(c_out)]
