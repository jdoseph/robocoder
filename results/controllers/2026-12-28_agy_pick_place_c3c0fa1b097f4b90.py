import math

# Actuator limits from TASK.md
X_MIN, X_MAX = -0.85, 0.85
Z_MIN, Z_MAX = 0.04, 0.60
CLOSE_MIN, CLOSE_MAX = 0.0, 0.04

# Geometric constants
BOX_REST_Z = 0.030
GRASP_Z_OFFSET = 0.018  # finger centre z above box centre (fingertips ~8 mm above table)
SAFE_CLEAR_Z = 0.26     # well above the 0.10 m wall even with box + fingertips below


def _clamp(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else (hi if val > hi else val)


def _step_axis(
    pos: float,
    vel: float,
    goal: float,
    v_max: float,
    a_max: float,
    dt: float,
) -> tuple[float, float]:
    """Advance a 1D smooth acceleration- and velocity-limited reference."""
    err = goal - pos
    dist = abs(err)
    if dist < 1e-6 and abs(vel) < 1e-4:
        return goal, 0.0

    sign = 1.0 if err >= 0.0 else -1.0
    v_brake = math.sqrt(2.0 * 0.8 * a_max * dist)
    v_lin = dist / (2.0 * dt)
    v_des = sign * min(v_max, v_brake, v_lin)

    dv = _clamp(v_des - vel, -a_max * dt, a_max * dt)
    new_vel = vel + dv
    new_pos = pos + 0.5 * (vel + new_vel) * dt

    if (err > 0.0 and new_pos > goal and vel >= 0.0) or (
        err < 0.0 and new_pos < goal and vel <= 0.0
    ):
        if abs(new_vel) <= a_max * dt * 1.5:
            new_pos = goal
            new_vel = 0.0

    return new_pos, new_vel


def _step_linear(val: float, goal: float, rate: float, dt: float) -> float:
    step = rate * dt
    if val < goal:
        return min(goal, val + step)
    return max(goal, val - step)


class _PickPlaceController:
    def __init__(self) -> None:
        self.reset(0)

    def reset(self, seed: int) -> None:
        self.initialized = False
        self.state = "MOVE_ABOVE_BOX"
        self.state_enter_t = 0.0
        self.last_t: float | None = None
        self.ref_x = 0.0
        self.ref_z = 0.30
        self.ref_vx = 0.0
        self.ref_vz = 0.0
        self.ref_close = 0.0
        self.hold_x = 0.0
        self.hold_z = 0.30
        self.carry_dz = GRASP_Z_OFFSET

    def _enter(self, new_state: str, t: float) -> None:
        self.state = new_state
        self.state_enter_t = t

    def _box_dropped(
        self,
        gx: float,
        gz: float,
        bx: float,
        bz: float,
        gap: float,
    ) -> bool:
        if gap < 0.055:
            return True
        if abs(bx - gx) > 0.045:
            return True
        if (gz - bz) > 0.075:
            return True
        return False

    def control(self, obs: dict, t: float) -> list[float]:
        gx = float(obs["gripper"][0])
        gz = float(obs["gripper"][1])
        gvx = float(obs["gripper_vel"][0])
        gvz = float(obs["gripper_vel"][1])
        finger_close = float(obs["finger_close"])
        gap = float(obs["gap"])
        bx = float(obs["box"][0])
        bz = float(obs["box"][1])
        bvx = float(obs["box_vel"][0])
        bvz = float(obs["box_vel"][1])
        pad_x = float(obs["pad_x"])

        # Initialize or detect new episode even if reset() was not called
        if not self.initialized or (self.last_t is not None and t < self.last_t):
            self.initialized = True
            self.ref_x = gx
            self.ref_z = gz
            self.ref_vx = 0.0
            self.ref_vz = 0.0
            self.ref_close = _clamp(finger_close, CLOSE_MIN, CLOSE_MAX)
            self.hold_x = gx
            self.hold_z = gz
            self.carry_dz = GRASP_Z_OFFSET
            if gz < 0.22:
                self._enter("LIFT_CLEAR", t)
            else:
                self._enter("MOVE_ABOVE_BOX", t)
            dt = 0.02
        else:
            dt = _clamp(t - self.last_t, 0.005, 0.05) if self.last_t is not None else 0.02
        self.last_t = t

        elapsed = t - self.state_enter_t
        box_speed = math.hypot(bvx, bvz)

        # Default motion parameters
        goal_x = self.ref_x
        goal_z = self.ref_z
        vx_max, ax_max = 0.40, 1.0
        vz_max, az_max = 0.35, 1.0
        close_goal = self.ref_close
        close_rate = 0.20
        freeze_ref = False

        if self.state == "LIFT_CLEAR":
            goal_x = self.hold_x
            goal_z = SAFE_CLEAR_Z
            vx_max, ax_max = 0.40, 1.2
            vz_max, az_max = 0.50, 1.5
            close_goal = 0.0
            close_rate = 0.25
            if gz >= 0.23 and gap >= 0.11:
                self._enter("MOVE_ABOVE_BOX", t)

        elif self.state == "MOVE_ABOVE_BOX":
            goal_x = _clamp(bx, X_MIN, X_MAX)
            goal_z = SAFE_CLEAR_Z
            vx_max, ax_max = 0.70, 2.0
            vz_max, az_max = 0.50, 1.5
            close_goal = 0.0
            close_rate = 0.25
            if abs(gx - bx) < 0.006 and abs(gvx) < 0.03 and gap > 0.12 and gz >= 0.20:
                self._enter("DESCEND_TO_BOX", t)

        elif self.state == "DESCEND_TO_BOX":
            goal_x = _clamp(bx, X_MIN, X_MAX)
            goal_z = _clamp(bz + GRASP_Z_OFFSET, 0.045, 0.055)
            vx_max, ax_max = 0.30, 1.0
            vz_max, az_max = 0.35, 1.2
            close_goal = 0.0
            close_rate = 0.25
            aligned = (
                abs(gz - goal_z) < 0.004
                and abs(gx - bx) < 0.006
                and abs(gvx) < 0.02
                and abs(gvz) < 0.02
            )
            timed_ready = (
                elapsed > 2.5
                and abs(gz - goal_z) < 0.010
                and abs(gx - bx) < 0.015
            )
            if aligned or timed_ready:
                self.hold_x = _clamp(bx, X_MIN, X_MAX)
                self.hold_z = _clamp(gz, 0.045, 0.055)
                self._enter("CLOSE_GRIPPER", t)

        elif self.state == "CLOSE_GRIPPER":
            # Track box_x right up until just before fingers contact the box, then hold steady
            if finger_close < 0.025:
                self.hold_x = _clamp(bx, X_MIN, X_MAX)
            goal_x = self.hold_x
            goal_z = self.hold_z
            vx_max, ax_max = 0.15, 0.6
            vz_max, az_max = 0.15, 0.6
            close_goal = CLOSE_MAX
            # Close faster across free air, then gently at contact (finger_close ~ 0.035)
            close_rate = 0.16 if self.ref_close < 0.030 else 0.05
            if self.ref_close >= CLOSE_MAX - 1e-4 and elapsed >= 0.45:
                if gap < 0.055 or abs(bx - gx) > 0.035:
                    # Missed the box; lift and retry
                    self.hold_x = gx
                    self._enter("LIFT_CLEAR", t)
                else:
                    self.hold_x = gx
                    self.carry_dz = _clamp(gz - bz, 0.010, 0.055)
                    self._enter("LIFT_BOX", t)

        elif self.state == "LIFT_BOX":
            goal_x = self.hold_x
            desired_z = _clamp(0.22 + _clamp(gz - bz, 0.015, 0.060), SAFE_CLEAR_Z, 0.35)
            goal_z = desired_z
            vx_max, ax_max = 0.20, 0.6
            vz_max, az_max = 0.35, 0.8
            close_goal = CLOSE_MAX
            close_rate = 0.10
            if elapsed > 0.15 and self._box_dropped(gx, gz, bx, bz, gap):
                self.hold_x = gx
                self._enter("LIFT_CLEAR", t)
            elif gz >= desired_z - 0.015 and bz >= 0.18:
                self._enter("CARRY_OVER_WALL", t)

        elif self.state == "CARRY_OVER_WALL":
            offset_x = _clamp(bx - gx, -0.02, 0.02)
            goal_x = _clamp(pad_x - offset_x, X_MIN, X_MAX)
            goal_z = _clamp(0.22 + _clamp(gz - bz, 0.015, 0.060), SAFE_CLEAR_Z, 0.35)
            vx_max, ax_max = 0.45, 0.8
            vz_max, az_max = 0.25, 0.8
            close_goal = CLOSE_MAX
            close_rate = 0.10
            if self._box_dropped(gx, gz, bx, bz, gap):
                self.hold_x = gx
                self._enter("LIFT_CLEAR", t)
            elif abs(bx - pad_x) < 0.006 and abs(gvx) < 0.025 and abs(bvx) < 0.025:
                self.carry_dz = _clamp(gz - bz, 0.010, 0.060)
                self._enter("LOWER_TO_PAD", t)

        elif self.state == "LOWER_TO_PAD":
            offset_x = _clamp(bx - gx, -0.02, 0.02)
            goal_x = _clamp(pad_x - offset_x, X_MIN, X_MAX)
            if bz > 0.045:
                self.carry_dz = _clamp(gz - bz, 0.008, 0.065)
                goal_z = _clamp(BOX_REST_Z + 0.0005 + self.carry_dz, 0.041, 0.35)
                vz_max = 0.30 if bz > 0.08 else 0.12
            else:
                # Closed-loop gentle touchdown directly on box_z
                goal_z = _clamp(gz - max(0.0, bz - (BOX_REST_Z + 0.0005)), 0.041, 0.35)
                vz_max = 0.06
            vx_max, ax_max = 0.20, 0.6
            az_max = 0.8
            close_goal = CLOSE_MAX
            close_rate = 0.10

            if bz > 0.045 and self._box_dropped(gx, gz, bx, bz, gap):
                self.hold_x = gx
                self._enter("LIFT_CLEAR", t)
            elif bz <= 0.0312 or (gz <= 0.0415 and abs(gvz) < 0.015):
                self.hold_x = gx
                self.hold_z = gz
                self.ref_x = gx
                self.ref_z = gz
                self.ref_vx = 0.0
                self.ref_vz = 0.0
                self._enter("SETTLE_BEFORE_RELEASE", t)
                freeze_ref = True

        elif self.state == "SETTLE_BEFORE_RELEASE":
            # Gently lower slightly more if box is still > 1.5 mm above table
            if bz > 0.0315 and self.hold_z > 0.0415:
                self.hold_z = max(0.0415, self.hold_z - 0.02 * dt)
            goal_x = self.hold_x
            goal_z = self.hold_z
            vx_max, ax_max = 0.10, 0.5
            vz_max, az_max = 0.05, 0.5
            close_goal = CLOSE_MAX
            close_rate = 0.10
            settled = (
                (bz <= 0.0315 or gz <= 0.0418)
                and abs(gvx) < 0.015
                and abs(gvz) < 0.015
                and box_speed < 0.015
                and elapsed >= 0.08
            )
            if settled or elapsed >= 0.8:
                self.hold_x = gx
                self.hold_z = gz
                self.ref_x = gx
                self.ref_z = gz
                self.ref_vx = 0.0
                self.ref_vz = 0.0
                self._enter("OPEN_GRIPPER", t)
                freeze_ref = True

        elif self.state == "OPEN_GRIPPER":
            freeze_ref = True
            self.ref_x = self.hold_x
            self.ref_z = self.hold_z
            self.ref_vx = 0.0
            self.ref_vz = 0.0
            close_goal = 0.0
            # Release contact gently first, then open fully
            close_rate = 0.08 if self.ref_close > 0.030 else 0.25
            if gap >= 0.10 and self.ref_close <= 0.005:
                self._enter("DONE_HOLD", t)

        elif self.state == "DONE_HOLD":
            freeze_ref = True
            self.ref_x = self.hold_x
            self.ref_z = self.hold_z
            self.ref_vx = 0.0
            self.ref_vz = 0.0
            close_goal = 0.0
            close_rate = 0.25
            # If the box settled outside the pad tolerance, recover and retry
            on_pad = abs(bx - pad_x) <= 0.026 and bz < 0.0345
            if elapsed > 0.9 and box_speed < 0.02 and not on_pad:
                self.hold_x = gx
                self._enter("LIFT_CLEAR", t)

        # Update smooth references
        if not freeze_ref:
            self.ref_x, self.ref_vx = _step_axis(
                self.ref_x, self.ref_vx, goal_x, vx_max, ax_max, dt
            )
            self.ref_z, self.ref_vz = _step_axis(
                self.ref_z, self.ref_vz, goal_z, vz_max, az_max, dt
            )
            # Prevent servo windup / excessive force if physical gripper lags
            max_lead = 0.035
            if self.ref_x - gx > max_lead:
                self.ref_x = gx + max_lead
                self.ref_vx = min(self.ref_vx, max(0.0, gvx))
            elif gx - self.ref_x > max_lead:
                self.ref_x = gx - max_lead
                self.ref_vx = max(self.ref_vx, min(0.0, gvx))
            if self.ref_z - gz > max_lead:
                self.ref_z = gz + max_lead
                self.ref_vz = min(self.ref_vz, max(0.0, gvz))
            elif gz - self.ref_z > max_lead:
                self.ref_z = gz - max_lead
                self.ref_vz = max(self.ref_vz, min(0.0, gvz))

        self.ref_close = _step_linear(self.ref_close, close_goal, close_rate, dt)

        x_out = _clamp(self.ref_x, X_MIN, X_MAX)
        z_out = _clamp(self.ref_z, Z_MIN, Z_MAX)
        c_out = _clamp(self.ref_close, CLOSE_MIN, CLOSE_MAX)
        return [float(x_out), float(z_out), float(c_out)]


_CONTROLLER = _PickPlaceController()


def reset(seed: int) -> None:
    _CONTROLLER.reset(seed)


def control(obs: dict, t: float) -> list[float]:
    return _CONTROLLER.control(obs, t)
