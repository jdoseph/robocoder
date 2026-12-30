import math

X_MIN, X_MAX = -0.85, 0.85
Z_MIN, Z_MAX = 0.04, 0.60
CLOSE_MIN, CLOSE_MAX = 0.0, 0.04

Z_TRAVEL = 0.26
BOX_REST_Z = 0.03


def _clamp(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else (hi if val > hi else val)


def _step_axis(
    pos: float,
    vel: float,
    goal: float,
    v_max: float,
    a_max: float,
    dt: float,
    meas_pos: float,
    leash: float = 0.04,
) -> tuple[float, float]:
    pos = _clamp(pos, meas_pos - leash, meas_pos + leash)
    err = goal - pos
    dist = abs(err)
    tau = 0.08
    v_mag = min(v_max, dist / tau, math.sqrt(a_max * dist))
    v_des = math.copysign(v_mag, err) if dist > 1e-9 else 0.0
    dv = _clamp(v_des - vel, -a_max * dt, a_max * dt)
    new_vel = vel + dv
    new_pos = pos + 0.5 * (vel + new_vel) * dt
    if (goal - pos) * (goal - new_pos) < 0.0 and abs(new_vel) <= a_max * dt * 2.0:
        new_pos = goal
        new_vel = 0.0
    new_pos = _clamp(new_pos, meas_pos - leash, meas_pos + leash)
    return new_pos, new_vel


def _step_close(cur: float, goal: float, rate: float, dt: float) -> float:
    step = rate * dt
    if goal > cur:
        return min(goal, cur + step)
    return max(goal, cur - step)


class _PickPlaceController:
    def __init__(self) -> None:
        self.reset(0)

    def reset(self, seed: int) -> None:
        self.initialized = False
        self.prev_t = 0.0
        self.phase = "MOVE_ABOVE_BOX"
        self.phase_t = 0.0
        self.ref_x = 0.0
        self.ref_z = 0.30
        self.ref_vx = 0.0
        self.ref_vz = 0.0
        self.ref_close = 0.0
        self.grip_x = 0.0
        self.grip_z = 0.045
        self.hold_x = 0.0
        self.hold_z = 0.045
        self.grasp_dx = 0.0

    def _enter(self, phase: str, t: float) -> None:
        self.phase = phase
        self.phase_t = t

    def _box_on_pad(self, bx: float, bz: float, bvx: float, bvz: float, pad_x: float) -> bool:
        return (
            abs(bx - pad_x) < 0.025
            and bz < 0.035
            and math.hypot(bvx, bvz) < 0.02
        )

    def _box_dropped(self, gx: float, gz: float, bx: float, bz: float, gap: float) -> bool:
        return (
            gap < 0.054
            or abs(bx - gx) > 0.045
            or (gz - bz) > 0.055
        )

    def step(self, obs: dict, t: float) -> list[float]:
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

        if not self.initialized or t < self.prev_t - 1e-6:
            self.reset(0)
            self.initialized = True
            self.prev_t = t
            self.phase_t = t
            self.ref_x = gx
            self.ref_z = gz
            self.ref_vx = gvx
            self.ref_vz = gvz
            self.ref_close = finger_close
            dt = 0.02
        else:
            dt = t - self.prev_t
            if dt <= 1e-6 or dt > 0.1:
                dt = 0.02
            self.prev_t = t

        elapsed = t - self.phase_t

        # Default motion parameters
        x_goal = self.ref_x
        z_goal = self.ref_z
        close_goal = self.ref_close
        v_max_x, a_max_x = 0.50, 1.2
        v_max_z, a_max_z = 0.30, 1.0
        close_rate = 0.20

        if self.phase == "LIFT_SAFE":
            close_goal = CLOSE_MIN
            close_rate = 0.25
            if gap > 0.09 and self._box_on_pad(bx, bz, bvx, bvz, pad_x):
                self.hold_x = _clamp(gx, X_MIN, X_MAX)
                self.hold_z = _clamp(gz, Z_MIN, Z_MAX)
                self._enter("HOLD_AND_VERIFY", t)
            else:
                x_goal = self.ref_x
                z_goal = Z_TRAVEL
                v_max_z, a_max_z = 0.35, 1.2
                if (gz >= Z_TRAVEL - 0.02 and gap >= 0.11) or elapsed > 3.0:
                    self._enter("MOVE_ABOVE_BOX", t)

        elif self.phase == "MOVE_ABOVE_BOX":
            close_goal = CLOSE_MIN
            close_rate = 0.30
            z_goal = Z_TRAVEL
            v_max_z, a_max_z = 0.35, 1.2
            if gz < 0.22 or gap < 0.11:
                x_goal = self.ref_x
            else:
                x_goal = _clamp(bx, X_MIN, X_MAX)
                v_max_x, a_max_x = 0.65, 1.8
                aligned = abs(gx - bx) < 0.007 and abs(gvx) < 0.03 and gap > 0.115
                fallback = elapsed > 4.5 and abs(gx - bx) < 0.015 and gap > 0.11
                if aligned or fallback:
                    self._enter("DESCEND_TO_BOX", t)

        elif self.phase == "DESCEND_TO_BOX":
            close_goal = CLOSE_MIN
            close_rate = 0.30
            x_goal = _clamp(bx, X_MIN, X_MAX)
            v_max_x, a_max_x = 0.25, 1.0
            target_z = _clamp(max(0.044, bz + 0.015), Z_MIN, Z_TRAVEL)
            if abs(gx - bx) > 0.022 and gz > 0.11:
                z_goal = self.ref_z
            elif abs(gx - bx) > 0.028 and gz <= 0.11:
                self._enter("LIFT_SAFE", t)
                z_goal = Z_TRAVEL
            else:
                z_goal = target_z
                v_max_z, a_max_z = 0.35, 1.2
                ready = (
                    abs(gz - target_z) < 0.004
                    and abs(gvz) < 0.02
                    and abs(gx - bx) < 0.008
                    and abs(gvx) < 0.02
                )
                fallback = (
                    elapsed > 3.0
                    and abs(gz - target_z) < 0.008
                    and abs(gx - bx) < 0.015
                )
                if ready or fallback:
                    self.grip_x = _clamp(bx, X_MIN, X_MAX)
                    self.grip_z = target_z
                    self._enter("CLOSE_GRIP", t)

        elif self.phase == "CLOSE_GRIP":
            x_goal = self.grip_x
            z_goal = self.grip_z
            v_max_x, a_max_x = 0.10, 0.5
            v_max_z, a_max_z = 0.10, 0.5
            close_goal = CLOSE_MAX
            close_rate = 0.20 if self.ref_close < 0.030 else 0.08
            if self.ref_close >= CLOSE_MAX - 1e-5 and elapsed >= 0.42:
                if gap >= 0.055 and abs(bx - gx) < 0.025:
                    self.grasp_dx = _clamp(bx - gx, -0.025, 0.025)
                    self._enter("LIFT_BOX", t)
                else:
                    self._enter("LIFT_SAFE", t)

        elif self.phase == "LIFT_BOX":
            close_goal = CLOSE_MAX
            close_rate = 0.10
            x_goal = self.grip_x
            z_goal = Z_TRAVEL
            v_max_x, a_max_x = 0.15, 0.6
            v_max_z, a_max_z = 0.30, 0.8
            if elapsed > 0.25 and self._box_dropped(gx, gz, bx, bz, gap):
                self._enter("LIFT_SAFE", t)
            elif (gz >= Z_TRAVEL - 0.015 and bz >= 0.16) or (elapsed > 3.0 and gz >= 0.21):
                self.grasp_dx = _clamp(bx - gx, -0.025, 0.025)
                self._enter("CARRY_TO_PAD", t)

        elif self.phase == "CARRY_TO_PAD":
            close_goal = CLOSE_MAX
            close_rate = 0.10
            if self._box_dropped(gx, gz, bx, bz, gap):
                self._enter("LIFT_SAFE", t)
            else:
                self.grasp_dx = 0.9 * self.grasp_dx + 0.1 * _clamp(bx - gx, -0.025, 0.025)
                x_goal = _clamp(pad_x - self.grasp_dx, X_MIN, X_MAX)
                z_goal = Z_TRAVEL
                v_max_x, a_max_x = 0.50, 1.0
                v_max_z, a_max_z = 0.20, 0.6
                arrived = (
                    abs(bx - pad_x) < 0.008
                    and abs(gvx) < 0.03
                    and abs(bvx) < 0.03
                )
                fallback = elapsed > 5.0 and abs(bx - pad_x) < 0.018 and abs(bvx) < 0.05
                if arrived or fallback:
                    self._enter("LOWER_TO_PAD", t)

        elif self.phase == "LOWER_TO_PAD":
            close_goal = CLOSE_MAX
            close_rate = 0.10
            if self._box_dropped(gx, gz, bx, bz, gap):
                self._enter("LIFT_SAFE", t)
            else:
                self.grasp_dx = 0.9 * self.grasp_dx + 0.1 * _clamp(bx - gx, -0.025, 0.025)
                x_goal = _clamp(pad_x - self.grasp_dx, X_MIN, X_MAX)
                v_max_x, a_max_x = 0.15, 0.5
                dz = _clamp(gz - bz, 0.005, 0.045)
                z_goal = _clamp(BOX_REST_Z + 0.0005 + dz, Z_MIN, Z_TRAVEL)
                v_max_z, a_max_z = 0.25, 0.6
                touched = (
                    bz <= 0.0325
                    and abs(gvz) < 0.02
                    and abs(bvz) < 0.02
                    and abs(gvx) < 0.02
                    and abs(bvx) < 0.02
                )
                bottomed = gz <= 0.042 and abs(gvz) < 0.02 and elapsed > 0.5
                if touched or bottomed:
                    self.hold_x = _clamp(gx, X_MIN, X_MAX)
                    self.hold_z = _clamp(gz, Z_MIN, Z_MAX)
                    self.ref_vx = 0.0
                    self.ref_vz = 0.0
                    self._enter("RELEASE", t)

        elif self.phase == "RELEASE":
            x_goal = self.hold_x
            z_goal = self.hold_z
            v_max_x, a_max_x = 0.05, 0.3
            v_max_z, a_max_z = 0.05, 0.3
            close_goal = CLOSE_MIN
            close_rate = 0.18
            if gap >= 0.09 or elapsed > 0.6:
                self._enter("HOLD_AND_VERIFY", t)

        elif self.phase == "HOLD_AND_VERIFY":
            x_goal = self.hold_x
            z_goal = self.hold_z
            v_max_x, a_max_x = 0.05, 0.3
            v_max_z, a_max_z = 0.05, 0.3
            close_goal = CLOSE_MIN
            close_rate = 0.20
            if elapsed > 1.2 and t < 16.5:
                if abs(bx - pad_x) >= 0.027 or bz >= 0.035:
                    self._enter("LIFT_SAFE", t)

        # Advance smooth reference targets
        self.ref_x, self.ref_vx = _step_axis(
            self.ref_x, self.ref_vx, x_goal, v_max_x, a_max_x, dt, gx
        )
        self.ref_z, self.ref_vz = _step_axis(
            self.ref_z, self.ref_vz, z_goal, v_max_z, a_max_z, dt, gz
        )
        self.ref_x = _clamp(self.ref_x, X_MIN, X_MAX)
        self.ref_z = _clamp(self.ref_z, Z_MIN, Z_MAX)
        self.ref_close = _clamp(
            _step_close(self.ref_close, close_goal, close_rate, dt),
            CLOSE_MIN,
            CLOSE_MAX,
        )

        return [float(self.ref_x), float(self.ref_z), float(self.ref_close)]


_CONTROLLER = _PickPlaceController()


def reset(seed: int) -> None:
    _CONTROLLER.reset(seed)


def control(obs: dict, t: float) -> list[float]:
    return _CONTROLLER.step(obs, t)
