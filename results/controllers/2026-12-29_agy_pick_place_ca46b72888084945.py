import math

# Actuator bounds (meters)
X_MIN, X_MAX = -0.85, 0.85
Z_MIN, Z_MAX = 0.04, 0.60
CLOSE_MIN, CLOSE_MAX = 0.0, 0.04

# Nominal heights (meters)
Z_SAFE = 0.25
Z_CARRY = 0.25

# Module-level episode state
_initialized = False
_state = "APPROACH_ABOVE"
_state_t = 0.0
_last_t = 0.0

_x_cmd = 0.0
_z_cmd = 0.30
_vx_cmd = 0.0
_vz_cmd = 0.0
_close_cmd = 0.0

_rest_box_z = 0.03
_grasp_x = 0.0
_grasp_z = 0.045
_dx_offset = 0.0
_place_x = 0.0
_place_z = 0.045


def reset(seed: int) -> None:
    """Reset module-level state at the start of each episode."""
    global _initialized, _state, _state_t, _last_t
    global _x_cmd, _z_cmd, _vx_cmd, _vz_cmd, _close_cmd
    global _rest_box_z, _grasp_x, _grasp_z, _dx_offset, _place_x, _place_z

    _initialized = False
    _state = "APPROACH_ABOVE"
    _state_t = 0.0
    _last_t = 0.0

    _x_cmd = 0.0
    _z_cmd = 0.30
    _vx_cmd = 0.0
    _vz_cmd = 0.0
    _close_cmd = 0.0

    _rest_box_z = 0.03
    _grasp_x = 0.0
    _grasp_z = 0.045
    _dx_offset = 0.0
    _place_x = 0.0
    _place_z = 0.045


def _clamp(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else (hi if val > hi else val)


def _step_axis(
    pos: float,
    vel: float,
    target: float,
    v_max: float,
    a_max: float,
    dt: float,
) -> tuple[float, float]:
    """Advance a 1D command setpoint smoothly toward target with bounded velocity and acceleration."""
    err = target - pos
    dist = abs(err)
    a_dt = a_max * dt

    if dist <= 1e-6 and abs(vel) <= a_dt:
        return target, 0.0

    # Conservative discrete-time braking speed for pos_next = pos + vel_next * dt
    v_brake = -a_dt + math.sqrt(a_dt * a_dt + 2.0 * a_max * dist)
    v_des_mag = min(v_max, v_brake, dist / dt)
    v_des = math.copysign(v_des_mag, err) if dist > 1e-9 else 0.0

    dv = v_des - vel
    if abs(dv) <= a_dt:
        vel_next = v_des
    else:
        vel_next = vel + math.copysign(a_dt, dv)

    pos_next = pos + vel_next * dt
    if (target - pos) * (target - pos_next) <= 0.0 and abs(vel) <= a_dt:
        return target, 0.0

    return pos_next, vel_next


def _step_linear(val: float, target: float, rate: float, dt: float) -> float:
    """Move a scalar linearly toward target at at most `rate` units per second."""
    step = rate * dt
    diff = target - val
    if abs(diff) <= step:
        return target
    return val + math.copysign(step, diff)


def _enter(new_state: str, t: float) -> None:
    global _state, _state_t
    _state = new_state
    _state_t = t


def _box_dropped(gx: float, gz: float, box_x: float, box_z: float, gap: float) -> bool:
    """Detect whether the box has slipped out of the gripper."""
    if gap < 0.054:
        return True
    if abs(box_x - gx) > 0.04:
        return True
    if (gz - box_z) > 0.06:
        return True
    return False


def control(obs: dict, t: float) -> list[float]:
    global _initialized, _state_t, _last_t
    global _x_cmd, _z_cmd, _vx_cmd, _vz_cmd, _close_cmd
    global _rest_box_z, _grasp_x, _grasp_z, _dx_offset, _place_x, _place_z

    gx = float(obs["gripper"][0])
    gz = float(obs["gripper"][1])
    gvx = float(obs["gripper_vel"][0])
    gvz = float(obs["gripper_vel"][1])
    finger_close = float(obs["finger_close"])
    gap = float(obs["gap"])
    box_x = float(obs["box"][0])
    box_z = float(obs["box"][1])
    box_vx = float(obs["box_vel"][0])
    box_vz = float(obs["box_vel"][1])
    pad_x = float(obs["pad_x"])
    t = float(t)

    box_speed = math.hypot(box_vx, box_vz)

    # Initialize on first step of an episode (or if reset wasn't called)
    if (not _initialized) or (t < _last_t - 1e-9):
        reset(0)
        _initialized = True
        _last_t = t
        _state_t = t
        _x_cmd = _clamp(gx, X_MIN, X_MAX)
        _z_cmd = _clamp(gz, Z_MIN, Z_MAX)
        _vx_cmd = 0.0
        _vz_cmd = 0.0
        _close_cmd = _clamp(finger_close, CLOSE_MIN, CLOSE_MAX)
        if box_z < 0.04:
            _rest_box_z = box_z

    dt = t - _last_t
    if dt <= 1e-6 or dt > 0.1:
        dt = 0.02
    _last_t = t

    if _state == "APPROACH_ABOVE":
        # Open fingers first
        _close_cmd = _step_linear(_close_cmd, 0.0, 0.12, dt)

        # If low and horizontally away from the box, lift to safe clearance first
        if gz < 0.22 and abs(gx - box_x) > 0.04:
            x_goal = _x_cmd
        else:
            x_goal = _clamp(box_x, X_MIN, X_MAX)

        _x_cmd, _vx_cmd = _step_axis(_x_cmd, _vx_cmd, x_goal, v_max=0.65, a_max=1.8, dt=dt)
        _z_cmd, _vz_cmd = _step_axis(_z_cmd, _vz_cmd, Z_SAFE, v_max=0.45, a_max=1.5, dt=dt)

        if box_z < 0.036 and box_speed < 0.02:
            _rest_box_z = box_z

        if (
            abs(gx - box_x) < 0.005
            and abs(gvx) < 0.02
            and gap > 0.115
            and gz > box_z + 0.12
        ):
            _enter("DESCEND", t)

    elif _state == "DESCEND":
        _close_cmd = _step_linear(_close_cmd, 0.0, 0.12, dt)

        if box_z < 0.036 and box_speed < 0.02:
            _rest_box_z = box_z

        z_grasp = _clamp(max(0.044, _rest_box_z + 0.015), Z_MIN, Z_MAX)
        x_goal = _clamp(box_x, X_MIN, X_MAX)

        # Gentle vertical speed near the box
        v_z_max = 0.30 if gz > 0.11 else 0.12
        _x_cmd, _vx_cmd = _step_axis(_x_cmd, _vx_cmd, x_goal, v_max=0.25, a_max=1.0, dt=dt)
        _z_cmd, _vz_cmd = _step_axis(_z_cmd, _vz_cmd, z_grasp, v_max=v_z_max, a_max=1.0, dt=dt)

        if abs(gx - box_x) > 0.025:
            _enter("APPROACH_ABOVE", t)
        elif (
            abs(gz - z_grasp) < 0.004
            and abs(gvz) < 0.015
            and abs(gx - box_x) < 0.006
            and abs(gvx) < 0.015
        ):
            _grasp_x = _clamp(box_x, X_MIN, X_MAX)
            _grasp_z = z_grasp
            _enter("CLOSE", t)

    elif _state == "CLOSE":
        _x_cmd, _vx_cmd = _step_axis(_x_cmd, _vx_cmd, _grasp_x, v_max=0.10, a_max=0.5, dt=dt)
        _z_cmd, _vz_cmd = _step_axis(_z_cmd, _vz_cmd, _grasp_z, v_max=0.10, a_max=0.5, dt=dt)
        _close_cmd = _step_linear(_close_cmd, CLOSE_MAX, 0.08, dt)

        elapsed = t - _state_t
        if _close_cmd >= CLOSE_MAX - 1e-5 and elapsed >= 0.65:
            if 0.054 <= gap <= 0.066 and abs(box_x - gx) < 0.025:
                _enter("LIFT", t)
            elif elapsed >= 0.85:
                _enter("RECOVER", t)

    elif _state == "LIFT":
        _close_cmd = CLOSE_MAX
        _x_cmd, _vx_cmd = _step_axis(_x_cmd, _vx_cmd, _grasp_x, v_max=0.15, a_max=0.5, dt=dt)
        _z_cmd, _vz_cmd = _step_axis(_z_cmd, _vz_cmd, Z_CARRY, v_max=0.28, a_max=0.7, dt=dt)

        if gz > 0.07 and _box_dropped(gx, gz, box_x, box_z, gap):
            _enter("RECOVER", t)
        elif gz >= Z_CARRY - 0.015 and box_z >= 0.18 and abs(gvz) < 0.03:
            _dx_offset = _clamp(box_x - gx, -0.02, 0.02)
            _enter("CARRY", t)

    elif _state == "CARRY":
        _close_cmd = CLOSE_MAX

        if _box_dropped(gx, gz, box_x, box_z, gap):
            _enter("RECOVER", t)
        else:
            # Smoothly track any tiny box offset in gripper
            measured_dx = _clamp(box_x - gx, -0.02, 0.02)
            _dx_offset = 0.9 * _dx_offset + 0.1 * measured_dx

            x_goal = _clamp(pad_x - _dx_offset, X_MIN, X_MAX)
            _x_cmd, _vx_cmd = _step_axis(_x_cmd, _vx_cmd, x_goal, v_max=0.40, a_max=0.80, dt=dt)
            _z_cmd, _vz_cmd = _step_axis(_z_cmd, _vz_cmd, Z_CARRY, v_max=0.25, a_max=0.7, dt=dt)

            if (
                abs(box_x - pad_x) < 0.005
                and abs(gx - x_goal) < 0.005
                and abs(gvx) < 0.015
                and abs(box_vx) < 0.015
            ):
                _place_x = _clamp(pad_x - _clamp(box_x - gx, -0.02, 0.02), X_MIN, X_MAX)
                _enter("LOWER", t)

    elif _state == "LOWER":
        _close_cmd = CLOSE_MAX

        if box_z > 0.05 and _box_dropped(gx, gz, box_x, box_z, gap):
            _enter("RECOVER", t)
        else:
            # Tiny horizontal correction only while safely above the table
            if box_z > 0.06:
                _place_x = _clamp(pad_x - _clamp(box_x - gx, -0.02, 0.02), X_MIN, X_MAX)

            # Smoothly taper descent speed as box nears the table
            clearance = max(0.0, box_z - _rest_box_z)
            v_z_max = _clamp(clearance * 4.0, 0.035, 0.25)

            _x_cmd, _vx_cmd = _step_axis(_x_cmd, _vx_cmd, _place_x, v_max=0.12, a_max=0.5, dt=dt)
            _z_cmd, _vz_cmd = _step_axis(_z_cmd, _vz_cmd, Z_MIN, v_max=v_z_max, a_max=0.7, dt=dt)

            # Stop descending as soon as the box reaches ~1 mm above resting height
            if box_z <= _rest_box_z + 0.0012 or gz <= Z_MIN + 0.002:
                _place_x = _clamp(gx, X_MIN, X_MAX)
                _place_z = _clamp(gz, Z_MIN, Z_MAX)
                _x_cmd = _place_x
                _z_cmd = _place_z
                _vx_cmd = 0.0
                _vz_cmd = 0.0
                _enter("SETTLE_BEFORE_RELEASE", t)

    elif _state == "SETTLE_BEFORE_RELEASE":
        _x_cmd = _place_x
        _z_cmd = _place_z
        _vx_cmd = 0.0
        _vz_cmd = 0.0
        _close_cmd = CLOSE_MAX

        elapsed = t - _state_t
        if (elapsed >= 0.12 and box_speed < 0.015 and abs(gvx) < 0.015 and abs(gvz) < 0.015) or elapsed >= 0.35:
            _enter("OPEN", t)

    elif _state == "OPEN":
        _x_cmd = _place_x
        _z_cmd = _place_z
        _vx_cmd = 0.0
        _vz_cmd = 0.0
        _close_cmd = _step_linear(_close_cmd, 0.0, 0.12, dt)

        if _close_cmd <= 1e-5 and gap > 0.11:
            _enter("HOLD", t)

    elif _state == "HOLD":
        _x_cmd = _place_x
        _z_cmd = _place_z
        _vx_cmd = 0.0
        _vz_cmd = 0.0
        _close_cmd = 0.0

        # If box somehow settled outside safe target margin, retry while time remains
        if (
            (t - _state_t) > 0.7
            and box_z < 0.035
            and box_speed < 0.02
            and abs(box_x - pad_x) > 0.025
            and t < 15.0
        ):
            _enter("RECOVER", t)

    elif _state == "RECOVER":
        _close_cmd = _step_linear(_close_cmd, 0.0, 0.15, dt)

        # Smoothly brake horizontal motion, and lift once fingers are clear
        _x_cmd, _vx_cmd = _step_axis(_x_cmd, _vx_cmd, _x_cmd, v_max=0.2, a_max=1.5, dt=dt)
        if gap > 0.10:
            _z_cmd, _vz_cmd = _step_axis(_z_cmd, _vz_cmd, Z_SAFE, v_max=0.45, a_max=1.5, dt=dt)
        else:
            _z_cmd, _vz_cmd = _step_axis(_z_cmd, _vz_cmd, _z_cmd, v_max=0.2, a_max=1.5, dt=dt)

        if gap > 0.11 and gz > 0.22:
            if abs(box_x - pad_x) < 0.025 and box_z < 0.035 and box_speed < 0.02:
                _place_x = _clamp(gx, X_MIN, X_MAX)
                _place_z = _clamp(gz, Z_MIN, Z_MAX)
                _enter("HOLD", t)
            else:
                _enter("APPROACH_ABOVE", t)

    return [
        float(_clamp(_x_cmd, X_MIN, X_MAX)),
        float(_clamp(_z_cmd, Z_MIN, Z_MAX)),
        float(_clamp(_close_cmd, CLOSE_MIN, CLOSE_MAX)),
    ]
