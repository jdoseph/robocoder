import math
import numpy as np

# SO-101 (MuJoCo Menagerie robotstudio_so101 / so101_new_calib) kinematic parameters
# Joint order: shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper
_JOINTS = [
    ([0.0388353, -8.97657e-09, 0.0624], [math.pi, 0.0, -math.pi]),
    ([-0.0303992, -0.0182778, -0.0542], [-math.pi / 2.0, -math.pi / 2.0, 0.0]),
    ([-0.11257, -0.028, 0.0], [0.0, 0.0, math.pi / 2.0]),
    ([-0.1349, 0.0052, 0.0], [0.0, 0.0, -math.pi / 2.0]),
    ([0.0, -0.0611, 0.0181], [math.pi / 2.0, 0.0486795, math.pi]),
]
_SITE_POS = np.array([-0.0079, -0.000218121, -0.0981274], dtype=float)
_SHOULDER_XY = np.array([0.0388353, 0.0], dtype=float)
_WRIST_ROLL_ZERO = 0.0486795

# Default MJCF joint limits (radians)
_DEFAULT_LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385, -0.174533], dtype=float)
_DEFAULT_HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121, 1.74533], dtype=float)

# Link lengths for analytical 2-link planar IK seed
_L1 = math.hypot(0.028, 0.11257)
_A1 = math.atan2(0.028, 0.11257)
_L2 = math.hypot(0.1349, 0.0052)
_A2 = math.atan2(0.0052, 0.1349)

# Control constants
_DT_DEFAULT = 0.02
_HOVER_Z = 0.062
_LIFT_Z = 0.062
_RETREAT_Z = 0.068
_GRASP_Z = 0.010
_GRASP_OFFSET_LIST = (0.0185, 0.0155, 0.0215, 0.0135)
_GRIP_OPEN = 58.0
_GRIP_RELEASE = 64.0
_SQUEEZE_DELTA = 11.0
_MAX_ARM_VEL = 2.2  # rad/s (well below 5.0 rad/s safety trip)
_MAX_GRIP_RATE = 100.0  # norm units/s (~1.9 rad/s)
_MAX_STEP_DELTA_NORM = 14.0  # safety limit is 15.0 norm units from measured pos


def _rpy_to_mat(r: float, p: float, y: float) -> np.ndarray:
    cr, sr = math.cos(r), math.sin(r)
    cp, sp = math.cos(p), math.sin(p)
    cy, sy = math.cos(y), math.sin(y)
    return np.array(
        [
            [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
            [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
            [-sp, cp * sr, cp * cr],
        ],
        dtype=float,
    )


def _make_T(xyz, rpy) -> np.ndarray:
    T = np.eye(4, dtype=float)
    T[:3, :3] = _rpy_to_mat(rpy[0], rpy[1], rpy[2])
    T[:3, 3] = xyz
    return T


_T_STATIC = [_make_T(xyz, rpy) for xyz, rpy in _JOINTS]


def _rot_z(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=float)


def _wrap_angle(a: float) -> float:
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def _fk_local(q5: np.ndarray):
    """Forward kinematics in the nominal robot base frame."""
    T = np.eye(4, dtype=float)
    for Ts, qi in zip(_T_STATIC, q5):
        T = T @ Ts
        c, s = math.cos(float(qi)), math.sin(float(qi))
        R = np.array(
            [
                [c, -s, 0.0, 0.0],
                [s, c, 0.0, 0.0],
                [0.0, 0.0, 1.0, 0.0],
                [0.0, 0.0, 0.0, 1.0],
            ],
            dtype=float,
        )
        T = T @ R
    ee = T[:3, :3] @ _SITE_POS + T[:3, 3]
    return ee, T[:3, :3]


def _cube_yaw_from_quat(quat: np.ndarray) -> float:
    """Extract yaw angle of cube local +x axis from quaternion [w, x, y, z]."""
    w, x, y, z = float(quat[0]), float(quat[1]), float(quat[2]), float(quat[3])
    cx_x = 1.0 - 2.0 * (y * y + z * z)
    cx_y = 2.0 * (x * y + w * z)
    return math.atan2(cx_y, cx_x)


def _best_jaw_yaw_for_cube(cube_xy: np.ndarray, cube_quat: np.ndarray, shoulder_xy: np.ndarray) -> float:
    """Choose jaw opening axis x_g aligned with the cube face normal closest to outward radial."""
    phi_rad = math.atan2(float(cube_xy[1] - shoulder_xy[1]), float(cube_xy[0] - shoulder_xy[0]))
    cube_yaw = _cube_yaw_from_quat(cube_quat)
    diff = (cube_yaw - phi_rad + math.pi / 4.0) % (math.pi / 2.0) - math.pi / 4.0
    return _wrap_angle(phi_rad + diff)


def _max_feasible_pitch(r: float, z: float, lo: np.ndarray, hi: np.ndarray) -> float:
    """Smoothly find the largest pitch <= pi/2 reachable within joint limits."""
    q1_lo, q1_hi = float(lo[1]) + 0.04, float(hi[1]) - 0.04
    q2_lo, q2_hi = float(lo[2]) + 0.04, float(hi[2]) - 0.04
    q3_lo, q3_hi = float(lo[3]) + 0.05, float(hi[3]) - 0.05

    def feasible(p: float) -> bool:
        r_w = r - 0.0303992 - (0.1592274 * math.cos(p) - 0.0079 * math.sin(p))
        z_w = z - 0.1166 - (-0.1592274 * math.sin(p) - 0.0079 * math.cos(p))
        d2 = r_w * r_w + z_w * z_w
        d = math.sqrt(d2)
        if d > _L1 + _L2 - 1e-3 or d < abs(_L1 - _L2) + 1e-3:
            return False
        cos_b = max(-1.0, min(1.0, (d2 + _L1 * _L1 - _L2 * _L2) / (2.0 * d * _L1)))
        b = math.acos(cos_b)
        phi = math.atan2(r_w, z_w)
        t1 = phi - b
        q1 = t1 - _A1
        dr2 = r_w - _L1 * math.sin(t1)
        dz2 = z_w - _L1 * math.cos(t1)
        t12 = math.atan2(dr2, dz2)
        q12 = t12 - math.pi / 2.0 + _A2
        q2 = q12 - q1
        q3 = p - q12
        return (q1_lo <= q1 <= q1_hi) and (q2_lo <= q2 <= q2_hi) and (q3_lo <= q3 <= q3_hi)

    p_hi = math.pi / 2.0
    if feasible(p_hi):
        return p_hi
    p_lo = 0.65
    if not feasible(p_lo):
        # Scan down to horizontal pose (used near t=0 start configuration)
        for p_try in np.linspace(p_hi, -0.2, 36):
            if feasible(float(p_try)):
                return float(p_try)
        return p_hi
    for _ in range(20):
        mid = 0.5 * (p_lo + p_hi)
        if feasible(mid):
            p_lo = mid
        else:
            p_hi = mid
    return p_lo


def _ik_analytic_seed(
    target_local: np.ndarray,
    jaw_yaw_local: float,
    lo: np.ndarray,
    hi: np.ndarray,
):
    """Analytical seed in the nominal robot base frame."""
    dx = float(target_local[0]) - 0.0388353
    dy = float(target_local[1])
    q0 = -math.atan2(dy, dx)
    r = math.hypot(dx, dy)
    z = float(target_local[2])
    p = _max_feasible_pitch(r, z, lo, hi)

    r_w = r - 0.0303992 - (0.1592274 * math.cos(p) - 0.0079 * math.sin(p))
    z_w = z - 0.1166 - (-0.1592274 * math.sin(p) - 0.0079 * math.cos(p))
    d2 = r_w * r_w + z_w * z_w
    d = math.sqrt(max(d2, 1e-12))
    d_clamped = max(abs(_L1 - _L2) + 1e-4, min(_L1 + _L2 - 1e-4, d))
    if d > 1e-9:
        r_w *= d_clamped / d
        z_w *= d_clamped / d
        d = d_clamped
        d2 = d * d
    cos_b = max(-1.0, min(1.0, (d2 + _L1 * _L1 - _L2 * _L2) / (2.0 * d * _L1)))
    b = math.acos(cos_b)
    phi = math.atan2(r_w, z_w)
    t1 = phi - b
    q1 = t1 - _A1
    dr2 = r_w - _L1 * math.sin(t1)
    dz2 = z_w - _L1 * math.cos(t1)
    t12 = math.atan2(dr2, dz2)
    q12 = t12 - math.pi / 2.0 + _A2
    q2 = q12 - q1
    q3 = p - q12
    dq4 = _wrap_angle(jaw_yaw_local + q0)
    q4 = _WRIST_ROLL_ZERO + dq4
    q = np.array([q0, q1, q2, q3, q4], dtype=float)
    q = np.clip(q, lo[:5] + 0.02, hi[:5] - 0.02)
    return q, p


def _solve_ik_local(
    target_local: np.ndarray,
    jaw_yaw_local: float,
    lo: np.ndarray,
    hi: np.ndarray,
    q_prev: np.ndarray | None = None,
) -> np.ndarray:
    """Full 3D Levenberg-Marquardt IK matching EE pos, tool pitch, and jaw yaw."""
    q, p_target = _ik_analytic_seed(target_local, jaw_yaw_local, lo, hi)
    lo_s = lo[:5] + 0.02
    hi_s = hi[:5] - 0.02

    xg_des = np.array([math.cos(jaw_yaw_local), math.sin(jaw_yaw_local)], dtype=float)
    pitch_w = 0.04
    yaw_w = 0.04
    eps = 1e-5

    for _ in range(12):
        ee, R = _fk_local(q)
        e_pos = target_local - ee
        e_pitch = p_target - float(q[1] + q[2] + q[3])
        xg_xy = R[:2, 0]
        n = math.hypot(float(xg_xy[0]), float(xg_xy[1]))
        if n > 1e-6:
            xg_xy = xg_xy / n
        e_yaw = math.atan2(
            float(xg_xy[0] * xg_des[1] - xg_xy[1] * xg_des[0]),
            float(xg_xy[0] * xg_des[0] + xg_xy[1] * xg_des[1]),
        )
        if np.linalg.norm(e_pos) < 5e-5 and abs(e_pitch) < 5e-4 and abs(e_yaw) < 5e-4:
            break

        res = np.array([e_pos[0], e_pos[1], e_pos[2], pitch_w * e_pitch, yaw_w * e_yaw], dtype=float)
        J = np.zeros((5, 5), dtype=float)
        for j in range(5):
            qj = q.copy()
            qj[j] += eps
            ee_j, R_j = _fk_local(qj)
            J[:3, j] = (ee_j - ee) / eps
            if j in (1, 2, 3):
                J[3, j] = pitch_w
            xg_j = R_j[:2, 0]
            nj = math.hypot(float(xg_j[0]), float(xg_j[1]))
            if nj > 1e-6:
                xg_j = xg_j / nj
            dyaw = math.atan2(
                float(xg_xy[0] * xg_j[1] - xg_xy[1] * xg_j[0]),
                float(xg_xy[0] * xg_j[0] + xg_xy[1] * xg_j[1]),
            ) / eps
            J[4, j] = yaw_w * dyaw

        A = J.T @ J + 1e-4 * np.eye(5)
        b = J.T @ res
        if q_prev is not None:
            # Tiny regularization toward previous configuration for smoothness
            A += 1e-6 * np.eye(5)
            b += 1e-6 * (q_prev[:5] - q)
        dq = np.linalg.solve(A, b)
        dq = np.clip(dq, -0.3, 0.3)
        q = np.clip(q + dq, lo_s, hi_s)

    return q


def _move_towards_vec(curr: np.ndarray, goal: np.ndarray, max_step: float) -> np.ndarray:
    d = goal - curr
    dist = float(np.linalg.norm(d))
    if dist <= max_step or dist < 1e-9:
        return goal.copy()
    return curr + d * (max_step / dist)


def _move_towards_cylindrical(
    curr: np.ndarray,
    goal: np.ndarray,
    shoulder_xy: np.ndarray,
    max_xy_step: float,
    max_z_step: float,
) -> np.ndarray:
    """Move in cylindrical coordinates around shoulder_xy so arm stays away from base."""
    c_rel = curr[:2] - shoulder_xy
    g_rel = goal[:2] - shoulder_xy
    r_c = math.hypot(float(c_rel[0]), float(c_rel[1]))
    r_g = math.hypot(float(g_rel[0]), float(g_rel[1]))
    a_c = math.atan2(float(c_rel[1]), float(c_rel[0]))
    a_g = math.atan2(float(g_rel[1]), float(g_rel[0]))
    da = _wrap_angle(a_g - a_c)
    dr = r_g - r_c
    r_mid = max(0.15, 0.5 * (r_c + r_g))
    arc_len = math.hypot(dr, r_mid * da)
    if arc_len <= max_xy_step or arc_len < 1e-9:
        next_xy = goal[:2].copy()
    else:
        frac = max_xy_step / arc_len
        r_n = max(0.14, r_c + dr * frac)
        a_n = a_c + da * frac
        next_xy = shoulder_xy + np.array([r_n * math.cos(a_n), r_n * math.sin(a_n)], dtype=float)

    dz = float(goal[2] - curr[2])
    if abs(dz) <= max_z_step:
        next_z = float(goal[2])
    else:
        next_z = float(curr[2]) + math.copysign(max_z_step, dz)
    return np.array([next_xy[0], next_xy[1], next_z], dtype=float)


class _PickPlaceController:
    def __init__(self) -> None:
        self.reset(0)

    def reset(self, seed: int) -> None:
        self.seed = seed
        self.initialized = False
        self.last_t = 0.0

        # Online joint normalization calibration (initialized from MJCF defaults)
        self.lo = _DEFAULT_LO.copy()
        self.hi = _DEFAULT_HI.copy()
        self.slope = np.array(
            [200.0 / (self.hi[i] - self.lo[i]) for i in range(5)]
            + [100.0 / (self.hi[5] - self.lo[5])],
            dtype=float,
        )
        self.intercept = np.array(
            [-100.0 - self.slope[i] * self.lo[i] for i in range(5)]
            + [-self.slope[5] * self.lo[5]],
            dtype=float,
        )
        self.q_init_obs = None
        self.r_init_obs = None
        self.max_dr = np.zeros(6, dtype=float)
        self.q_far_obs = np.zeros(6, dtype=float)
        self.r_far_obs = np.zeros(6, dtype=float)

        # Base frame alignment (auto-verified at t=0)
        self.base_yaw = 0.0
        self.R_base = np.eye(3, dtype=float)
        self.fk_bias = np.zeros(3, dtype=float)
        self.shoulder_xy = _SHOULDER_XY.copy()

        # State machine
        self.phase = "OPEN_PREGRASP"
        self.phase_start_t = 0.0
        self.retry_count = 0
        self.settle_steps = 0
        self.grasp_contact_time = 0.0
        self.open_done_time = 0.0

        # Reference tracking state
        self.ee_ref = np.zeros(3, dtype=float)
        self.jaw_yaw_ref = 0.0
        self.grip_ref = _GRIP_OPEN
        self.q_cmd_rad = np.zeros(5, dtype=float)
        self.ee_int = np.zeros(3, dtype=float)

        # Locked targets / measured grasp offset
        self.pick_xy = np.zeros(2, dtype=float)
        self.pick_jaw_yaw = 0.0
        self.pick_cube_start = np.zeros(3, dtype=float)
        self.grasp_offset_local = np.array([0.015, 0.0, 0.002], dtype=float)
        self.place_ee_xy = np.zeros(2, dtype=float)
        self.place_ee_z = 0.011
        self.place_jaw_yaw = 0.0
        self.release_ee_start = np.zeros(3, dtype=float)

    def _update_norm_calib(self, q_norm: np.ndarray, q_rad: np.ndarray) -> None:
        if self.q_init_obs is None:
            self.q_init_obs = q_norm.copy()
            self.r_init_obs = q_rad.copy()
            return
        for i in range(6):
            dr = abs(float(q_rad[i] - self.r_init_obs[i]))
            if dr > self.max_dr[i]:
                self.max_dr[i] = dr
                self.q_far_obs[i] = float(q_norm[i])
                self.r_far_obs[i] = float(q_rad[i])
                if dr > 0.05 and abs(self.q_far_obs[i] - self.q_init_obs[i]) > 2.0:
                    s = (self.q_far_obs[i] - self.q_init_obs[i]) / (self.r_far_obs[i] - self.r_init_obs[i])
                    b = self.q_init_obs[i] - s * self.r_init_obs[i]
                    if s > 20.0 and s < 200.0:
                        self.slope[i] = s
                        self.intercept[i] = b
                        if i < 5:
                            self.lo[i] = (-100.0 - b) / s
                            self.hi[i] = (100.0 - b) / s
                        else:
                            self.lo[i] = (0.0 - b) / s
                            self.hi[i] = (100.0 - b) / s

    def _rad_to_norm(self, q_rad5: np.ndarray) -> np.ndarray:
        return self.slope[:5] * q_rad5 + self.intercept[:5]

    def _fk_world(self, q_rad5: np.ndarray):
        ee_l, R_l = _fk_local(q_rad5)
        ee_w = self.R_base @ ee_l + self.fk_bias
        R_w = self.R_base @ R_l
        return ee_w, R_w

    def _solve_ik_world(self, target_world: np.ndarray, jaw_yaw_world: float, q_prev: np.ndarray) -> np.ndarray:
        target_local = self.R_base.T @ (target_world - self.fk_bias)
        jaw_yaw_local = _wrap_angle(jaw_yaw_world - self.base_yaw)
        return _solve_ik_local(target_local, jaw_yaw_local, self.lo, self.hi, q_prev=q_prev)

    def _set_phase(self, new_phase: str, t: float) -> None:
        self.phase = new_phase
        self.phase_start_t = t
        self.settle_steps = 0

    def _grasp_offset_for_attempt(self) -> float:
        idx = min(self.retry_count, len(_GRASP_OFFSET_LIST) - 1)
        return _GRASP_OFFSET_LIST[idx]

    def _init_from_obs(self, obs: dict, t: float) -> None:
        q_norm = np.asarray(obs["q"], dtype=float)
        q_rad = np.asarray(obs["q_rad"], dtype=float)
        ee = np.asarray(obs["ee"], dtype=float)

        self._update_norm_calib(q_norm, q_rad)

        # Auto-verify base frame orientation against obs["ee"]
        ee_l, R_l = _fk_local(q_rad[:5])
        best_yaw = 0.0
        best_err = float("inf")
        for cand_yaw in (0.0, math.pi / 2.0, -math.pi / 2.0, math.pi):
            R_c = _rot_z(cand_yaw)
            err = float(np.linalg.norm(R_c @ ee_l - ee))
            if err < best_err:
                best_err = err
                best_yaw = cand_yaw
        self.base_yaw = best_yaw
        self.R_base = _rot_z(best_yaw)
        bias = ee - self.R_base @ ee_l
        # Only absorb a plausible small constant offset
        if float(np.linalg.norm(bias)) < 0.05:
            self.fk_bias = bias
        else:
            self.fk_bias = np.zeros(3, dtype=float)
        sh_w = self.R_base @ np.array([_SHOULDER_XY[0], _SHOULDER_XY[1], 0.0]) + self.fk_bias
        self.shoulder_xy = sh_w[:2].copy()

        _, R_w = self._fk_world(q_rad[:5])
        self.ee_ref = ee.copy()
        self.jaw_yaw_ref = math.atan2(float(R_w[1, 0]), float(R_w[0, 0]))
        self.grip_ref = float(q_norm[5])
        self.q_cmd_rad = q_rad[:5].copy()
        self.last_t = t
        self.phase_start_t = t
        self.initialized = True

    def _compute_pick_xy(self, cube: np.ndarray, cube_quat: np.ndarray):
        jaw_yaw = _best_jaw_yaw_for_cube(cube[:2], cube_quat, self.shoulder_xy)
        off = self._grasp_offset_for_attempt()
        xg = np.array([math.cos(jaw_yaw), math.sin(jaw_yaw)], dtype=float)
        pick_xy = cube[:2] - off * xg
        return pick_xy, jaw_yaw

    def _compute_place_target(self, goal: np.ndarray):
        jaw_yaw = math.atan2(
            float(goal[1] - self.shoulder_xy[1]),
            float(goal[0] - self.shoulder_xy[0]),
        )
        c, s = math.cos(jaw_yaw), math.sin(jaw_yaw)
        R_des = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=float)
        off_w = R_des @ self.grasp_offset_local
        ee_xy = goal[:2] - off_w[:2]
        ee_z = max(0.0085, min(0.024, 0.0125 - float(off_w[2])))
        return ee_xy, ee_z, jaw_yaw

    def step(self, obs: dict, t: float) -> list[float]:
        if not self.initialized:
            self._init_from_obs(obs, t)

        dt = t - self.last_t
        if dt <= 1e-4 or dt > 0.1:
            dt = _DT_DEFAULT
        self.last_t = t

        q_norm = np.asarray(obs["q"], dtype=float)
        q_rad = np.asarray(obs["q_rad"], dtype=float)
        qd = np.asarray(obs["qd"], dtype=float)
        ee = np.asarray(obs["ee"], dtype=float)
        cube = np.asarray(obs["cube"], dtype=float)
        cube_quat = np.asarray(obs["cube_quat"], dtype=float)
        cube_vel = np.asarray(obs["cube_vel"], dtype=float)
        contacts = np.asarray(obs["cube_contacts"], dtype=float)
        goal = np.asarray(obs["goal"], dtype=float)

        self._update_norm_calib(q_norm, q_rad)

        _, R_cur = self._fk_world(q_rad[:5])
        cur_jaw_yaw = math.atan2(float(R_cur[1, 0]), float(R_cur[0, 0]))
        phase_dt = t - self.phase_start_t

        both_jaws = (contacts[0] > 0.5) and (contacts[1] > 0.5)
        any_contact = float(np.sum(contacts)) > 0.5
        cube_goal_xy = float(np.linalg.norm(cube[:2] - goal[:2]))
        cube_speed = float(np.linalg.norm(cube_vel))

        integrate_ee = True
        squeezing = False

        # ---------------- State Machine ----------------
        if self.phase == "OPEN_PREGRASP":
            pick_xy, jaw_yaw = self._compute_pick_xy(cube, cube_quat)
            target_ee = np.array([pick_xy[0], pick_xy[1], _HOVER_Z], dtype=float)

            # If currently low and far horizontally, lift first before moving laterally
            horiz_dist = float(np.linalg.norm(self.ee_ref[:2] - pick_xy))
            if horiz_dist > 0.035 and self.ee_ref[2] < _HOVER_Z - 0.008:
                target_ee = np.array([self.ee_ref[0], self.ee_ref[1], _HOVER_Z], dtype=float)
                self.ee_ref = _move_towards_vec(self.ee_ref, target_ee, 0.22 * dt)
            else:
                self.ee_ref = _move_towards_cylindrical(
                    self.ee_ref, target_ee, self.shoulder_xy, 0.26 * dt, 0.20 * dt
                )

            dy = _wrap_angle(jaw_yaw - self.jaw_yaw_ref)
            self.jaw_yaw_ref = _wrap_angle(self.jaw_yaw_ref + max(-2.0 * dt, min(2.0 * dt, dy)))
            self.grip_ref = min(_GRIP_OPEN, self.grip_ref + _MAX_GRIP_RATE * dt)
            if self.grip_ref > _GRIP_OPEN:
                self.grip_ref = max(_GRIP_OPEN, self.grip_ref - _MAX_GRIP_RATE * dt)

            pos_ok = (
                float(np.linalg.norm(ee[:2] - pick_xy)) < 0.008
                and abs(float(ee[2]) - _HOVER_Z) < 0.010
            )
            yaw_ok = abs(_wrap_angle(jaw_yaw - cur_jaw_yaw)) < 0.14
            grip_ok = float(q_norm[5]) > _GRIP_OPEN - 8.0
            if (pos_ok and yaw_ok and grip_ok) or phase_dt > 3.2:
                self.pick_xy = pick_xy.copy()
                self.pick_jaw_yaw = jaw_yaw
                self.pick_cube_start = cube.copy()
                self._set_phase("DESCEND", t)

        elif self.phase == "DESCEND":
            # Refine XY slightly while still well above cube
            if float(ee[2]) > 0.032:
                pick_xy, jaw_yaw = self._compute_pick_xy(cube, cube_quat)
                self.pick_xy = pick_xy.copy()
                self.pick_jaw_yaw = jaw_yaw
                self.pick_cube_start = cube.copy()
            elif any_contact and float(np.linalg.norm(cube[:2] - self.pick_cube_start[:2])) > 0.015:
                # Accidentally bumped cube on descent; lift and re-align
                self.retry_count += 1
                self._set_phase("OPEN_PREGRASP", t)

            target_ee = np.array([self.pick_xy[0], self.pick_xy[1], _GRASP_Z], dtype=float)
            self.ee_ref = _move_towards_vec(self.ee_ref, target_ee, 0.10 * dt)
            dy = _wrap_angle(self.pick_jaw_yaw - self.jaw_yaw_ref)
            self.jaw_yaw_ref = _wrap_angle(self.jaw_yaw_ref + max(-1.5 * dt, min(1.5 * dt, dy)))
            self.grip_ref = _GRIP_OPEN

            at_grasp = (
                abs(float(ee[2]) - _GRASP_Z) < 0.0045
                and float(np.linalg.norm(ee[:2] - self.pick_xy)) < 0.007
            )
            if at_grasp:
                self.settle_steps += 1
            else:
                self.settle_steps = 0

            if self.settle_steps >= 3 or phase_dt > 1.6:
                self.grasp_contact_time = 0.0
                self._set_phase("CLOSE", t)

        elif self.phase == "CLOSE":
            integrate_ee = False
            squeezing = True
            # Hold EE steady at grasp pose while closing jaw smoothly
            self.ee_ref = np.array([self.pick_xy[0], self.pick_xy[1], _GRASP_Z], dtype=float)

            squeeze_target = max(0.0, float(q_norm[5]) - _SQUEEZE_DELTA)
            close_rate = 85.0 * dt
            if self.grip_ref > squeeze_target:
                self.grip_ref = max(squeeze_target, self.grip_ref - close_rate)
            else:
                self.grip_ref = squeeze_target

            if both_jaws:
                self.grasp_contact_time += dt
            else:
                self.grasp_contact_time = max(0.0, self.grasp_contact_time - 2.0 * dt)

            if self.grasp_contact_time >= 0.22 and self.grip_ref <= squeeze_target + 1.0:
                self._set_phase("LIFT", t)
            elif phase_dt > 1.35:
                if both_jaws or (any_contact and float(q_norm[5]) > 6.0):
                    self._set_phase("LIFT", t)
                else:
                    # Missed cube -> retry with adjusted grasp offset
                    self.retry_count += 1
                    self._set_phase("RETRY_OPEN", t)

        elif self.phase == "RETRY_OPEN":
            integrate_ee = False
            self.grip_ref = min(_GRIP_OPEN, self.grip_ref + _MAX_GRIP_RATE * dt)
            if float(q_norm[5]) > _GRIP_OPEN - 10.0 or phase_dt > 0.7:
                self._set_phase("OPEN_PREGRASP", t)

        elif self.phase == "LIFT":
            squeezing = True
            self.grip_ref = max(0.0, float(q_norm[5]) - _SQUEEZE_DELTA)

            target_ee = np.array([self.pick_xy[0], self.pick_xy[1], _LIFT_Z], dtype=float)
            self.ee_ref = _move_towards_vec(self.ee_ref, target_ee, 0.14 * dt)

            if float(ee[2]) >= _LIFT_Z - 0.006 or phase_dt > 1.0:
                if float(cube[2]) > 0.033:
                    # Measure actual grasped cube offset in gripper frame
                    off_l = R_cur.T @ (cube - ee)
                    if float(np.linalg.norm(off_l)) < 0.045:
                        self.grasp_offset_local = off_l.copy()
                    self.place_ee_xy, self.place_ee_z, self.place_jaw_yaw = self._compute_place_target(goal)
                    self._set_phase("CARRY", t)
                else:
                    # Failed to lift cube; re-open and retry
                    self.retry_count += 1
                    self._set_phase("RETRY_OPEN", t)

        elif self.phase == "CARRY":
            squeezing = True
            self.grip_ref = max(0.0, float(q_norm[5]) - _SQUEEZE_DELTA)

            # Check if cube dropped prematurely
            if float(cube[2]) < 0.022 and not any_contact and phase_dt > 0.2:
                if cube_goal_xy < 0.025:
                    self._set_phase("RETREAT", t)
                else:
                    self.retry_count += 1
                    self._set_phase("OPEN_PREGRASP", t)
            else:
                ee_xy, ee_z, jaw_yaw = self._compute_place_target(goal)
                self.place_ee_xy = ee_xy
                self.place_ee_z = ee_z
                self.place_jaw_yaw = jaw_yaw

                target_ee = np.array([ee_xy[0], ee_xy[1], _LIFT_Z], dtype=float)
                self.ee_ref = _move_towards_cylindrical(
                    self.ee_ref, target_ee, self.shoulder_xy, 0.25 * dt, 0.18 * dt
                )
                dy = _wrap_angle(jaw_yaw - self.jaw_yaw_ref)
                self.jaw_yaw_ref = _wrap_angle(self.jaw_yaw_ref + max(-2.0 * dt, min(2.0 * dt, dy)))

                # When near goal XY, apply live cube-centering trim
                ee_near = float(np.linalg.norm(ee[:2] - ee_xy)) < 0.025
                if ee_near and float(cube[2]) > 0.030:
                    cube_err = goal[:2] - cube[:2]
                    trim = np.clip(cube_err, -0.018, 0.018)
                    refined_xy = ee[:2] + trim
                    self.ee_ref[:2] = _move_towards_vec(self.ee_ref[:2], refined_xy, 0.12 * dt)

                cube_over_goal = cube_goal_xy < 0.012
                yaw_ok = abs(_wrap_angle(jaw_yaw - cur_jaw_yaw)) < 0.16
                if (cube_over_goal and yaw_ok and float(ee[2]) > 0.048) or phase_dt > 3.2:
                    # Lock placement XY using live cube-to-goal correction
                    cube_err = np.clip(goal[:2] - cube[:2], -0.020, 0.020)
                    self.place_ee_xy = ee[:2] + cube_err
                    # Update vertical offset from live reading
                    dz_live = float(cube[2] - ee[2])
                    self.place_ee_z = max(0.0085, min(0.024, 0.0125 - dz_live))
                    self._set_phase("PLACE", t)

        elif self.phase == "PLACE":
            squeezing = True
            self.grip_ref = max(0.0, float(q_norm[5]) - _SQUEEZE_DELTA)

            # Fine XY trim while cube is still above table
            if float(cube[2]) > 0.022 and any_contact:
                cube_err = np.clip(goal[:2] - cube[:2], -0.015, 0.015)
                target_xy = ee[:2] + 0.6 * cube_err
                self.place_ee_xy = _move_towards_vec(self.place_ee_xy, target_xy, 0.06 * dt)

            target_ee = np.array([self.place_ee_xy[0], self.place_ee_xy[1], self.place_ee_z], dtype=float)
            # Stop descending once cube rests softly on the table
            if float(cube[2]) <= 0.0142:
                self.ee_ref[2] = float(ee[2])
                self.settle_steps += 1
            else:
                self.ee_ref = _move_towards_vec(self.ee_ref, target_ee, 0.075 * dt)
                if abs(float(ee[2]) - self.place_ee_z) < 0.0025:
                    self.settle_steps += 1

            if self.settle_steps >= 5 or phase_dt > 1.8:
                self.release_ee_start = ee.copy()
                self.ee_ref = ee.copy()
                self.open_done_time = 0.0
                self._set_phase("RELEASE", t)

        elif self.phase == "RELEASE":
            integrate_ee = False
            # Step 1: smoothly open the moving jaw
            self.grip_ref = min(_GRIP_RELEASE, self.grip_ref + 85.0 * dt)

            # Step 2: once moving jaw is well open, gently back fixed jaw away by 7 mm along -x_g
            # so fixed jaw breaks contact without dragging cube upward
            if float(q_norm[5]) > 46.0:
                xg = np.array([math.cos(self.place_jaw_yaw), math.sin(self.place_jaw_yaw)], dtype=float)
                backoff_ee = self.release_ee_start.copy()
                backoff_ee[:2] -= 0.007 * xg
                self.ee_ref = _move_towards_vec(self.ee_ref, backoff_ee, 0.05 * dt)
                self.open_done_time += dt

            if (not any_contact and float(q_norm[5]) > 52.0 and self.open_done_time >= 0.15) or phase_dt > 1.2:
                self._set_phase("RETREAT", t)

        elif self.phase == "RETREAT":
            integrate_ee = False
            self.grip_ref = _GRIP_RELEASE
            target_ee = np.array([self.ee_ref[0], self.ee_ref[1], _RETREAT_Z], dtype=float)
            self.ee_ref = _move_towards_vec(self.ee_ref, target_ee, 0.16 * dt)

            if float(ee[2]) >= _RETREAT_Z - 0.008 or phase_dt > 1.0:
                self._set_phase("DONE", t)

        elif self.phase == "DONE":
            integrate_ee = False
            self.grip_ref = _GRIP_RELEASE
            # If cube ended up outside goal zone and plenty of time remains, re-attempt
            if (
                phase_dt > 0.6
                and t < 11.0
                and cube_speed < 0.02
                and (cube_goal_xy > 0.027 or abs(float(cube[2]) - 0.0125) > 0.005)
                and self.retry_count < 3
            ):
                self.retry_count += 1
                self._set_phase("OPEN_PREGRASP", t)

        # ---------------- Closed-loop EE Correction + IK ----------------
        ee_err = self.ee_ref - ee
        if integrate_ee:
            if float(np.linalg.norm(ee_err)) < 0.045:
                self.ee_int = np.clip(self.ee_int + 1.8 * dt * ee_err, -0.025, 0.025)
            kp_term = np.clip(0.30 * ee_err, -0.012, 0.012)
            ee_cmd = self.ee_ref + kp_term + self.ee_int
        else:
            ee_cmd = self.ee_ref + self.ee_int

        # Prevent commanding below safe table clearance
        ee_cmd[2] = max(0.006, float(ee_cmd[2]))

        q_ik = self._solve_ik_world(ee_cmd, self.jaw_yaw_ref, q_prev=self.q_cmd_rad)

        # Rate-limit commanded arm joint positions to keep speeds safely < 5.0 rad/s
        max_dq = _MAX_ARM_VEL * dt
        dq = np.clip(q_ik - self.q_cmd_rad, -max_dq, max_dq)
        self.q_cmd_rad = np.clip(self.q_cmd_rad + dq, self.lo[:5] + 0.01, self.hi[:5] - 0.01)

        u = np.zeros(6, dtype=float)
        u[:5] = self._rad_to_norm(self.q_cmd_rad)
        u[5] = float(self.grip_ref)

        # Velocity guard: if any measured joint speed is approaching the 5.0 rad/s trip, damp toward measured pos
        for i in range(6):
            if abs(float(qd[i])) > 3.5:
                blend = min(1.0, (abs(float(qd[i])) - 3.5) / 1.0)
                u[i] = (1.0 - blend) * u[i] + blend * float(q_norm[i])

        # Safety envelope enforcement: within joint limits and within +-14 norm units of measured position
        for i in range(6):
            lo_u = -100.0 if i < 5 else 0.0
            hi_u = 100.0
            # Keep extra safety margin on arm joints; allow up to 14 on gripper
            max_delta = _MAX_STEP_DELTA_NORM if (i == 5 and squeezing) else 12.0
            u[i] = max(float(q_norm[i]) - max_delta, min(float(q_norm[i]) + max_delta, float(u[i])))
            u[i] = max(lo_u, min(hi_u, float(u[i])))

        if not np.all(np.isfinite(u)):
            return [float(x) for x in np.clip(q_norm, [-100, -100, -100, -100, -100, 0], 100)]
        return [float(x) for x in u]


_CTRL = _PickPlaceController()


def reset(seed: int) -> None:
    _CTRL.reset(seed)


def control(obs: dict, t: float) -> list[float]:
    return _CTRL.step(obs, t)
