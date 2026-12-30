import math
import numpy as np

# =============================================================================
# MuJoCo Menagerie robotstudio_so101 (so101_new_calib.xml) Kinematics & Limits
# =============================================================================

Q_MIN = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385, -0.174533], dtype=float)
Q_MAX = np.array([ 1.91986,  1.74533,  1.69,  1.65806,  2.84121,  1.74533 ], dtype=float)
Q_MID = 0.5 * (Q_MIN + Q_MAX)
Q_HALF = 0.5 * (Q_MAX - Q_MIN)

ROLL_OFFSET = 0.0486795
SH_ORIGIN_XY = np.array([0.0388353, 0.0], dtype=float)
# Verified gripperframe site offset in the gripper body frame (+x_gr toward moving jaw):
# Fixed jaw inner face is near x_gr ~ -0.0113 m; gripperframe site is at x_gr = +0.0119 m.
EE_OFFSET = np.array([0.0119, -0.000218121, -0.0981274], dtype=float)

L1 = math.hypot(0.028, 0.11257)
ALPHA1 = math.atan2(0.028, 0.11257)
L2 = math.hypot(0.1349, 0.0052)
ALPHA2 = math.atan2(0.0052, 0.1349)
L3 = 0.0611 + 0.0981274

Q_IK_MARGIN = 0.02


def _rot_x(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]], dtype=float)


def _rot_y(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]], dtype=float)


def _rot_z(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=float)


def _rpy_to_R(r: float, p: float, y: float) -> np.ndarray:
    return _rot_z(y) @ _rot_y(p) @ _rot_x(r)


TRANSFORMS = [
    (np.array([0.0388353, 0.0, 0.0624], dtype=float), _rpy_to_R(math.pi, 0.0, -math.pi)),
    (np.array([-0.0303992, -0.0182778, -0.0542], dtype=float), _rpy_to_R(-math.pi / 2.0, -math.pi / 2.0, 0.0)),
    (np.array([-0.11257, -0.028, 0.0], dtype=float), _rpy_to_R(0.0, 0.0, math.pi / 2.0)),
    (np.array([-0.1349, 0.0052, 0.0], dtype=float), _rpy_to_R(0.0, 0.0, -math.pi / 2.0)),
    (np.array([0.0, -0.0611, 0.0181], dtype=float), _rpy_to_R(math.pi / 2.0, ROLL_OFFSET, math.pi)),
]


def q_rad_to_norm(q_rad: np.ndarray) -> np.ndarray:
    out = np.empty(6, dtype=float)
    out[:5] = 200.0 * (q_rad[:5] - Q_MIN[:5]) / (Q_MAX[:5] - Q_MIN[:5]) - 100.0
    out[5] = 100.0 * (q_rad[5] - Q_MIN[5]) / (Q_MAX[5] - Q_MIN[5])
    return out


def q_norm_to_rad(q_norm: np.ndarray) -> np.ndarray:
    out = np.empty(6, dtype=float)
    out[:5] = Q_MIN[:5] + (q_norm[:5] + 100.0) / 200.0 * (Q_MAX[:5] - Q_MIN[:5])
    out[5] = Q_MIN[5] + (q_norm[5] / 100.0) * (Q_MAX[5] - Q_MIN[5])
    return out


def fk(q5: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Forward kinematics for the 5 arm joints -> (ee_pos[3], R_gripper[3,3])."""
    p = np.zeros(3, dtype=float)
    R = np.eye(3, dtype=float)
    for i in range(5):
        dp, dR = TRANSFORMS[i]
        p = p + R @ dp
        R = R @ dR @ _rot_z(float(q5[i]))
    ee = p + R @ EE_OFFSET
    return ee, R


def _solve_planar(r_ee: float, z_ee: float, pitch: float):
    r_wr = r_ee - L3 * math.cos(pitch)
    z_wr = z_ee + L3 * math.sin(pitch)
    dr = r_wr - 0.0303992
    dz = z_wr - 0.1166
    d = math.hypot(dr, dz)
    if d > L1 + L2 - 1e-4 or d < abs(L1 - L2) + 1e-4:
        return None
    phi = math.atan2(dr, dz)
    cos_beta = (L1 * L1 + d * d - L2 * L2) / (2.0 * L1 * d)
    if abs(cos_beta) > 1.0:
        return None
    beta = math.acos(cos_beta)
    th1 = phi - beta  # elbow-up branch
    q1 = th1 - ALPHA1
    r_el = L1 * math.sin(th1)
    z_el = L1 * math.cos(th1)
    th2 = math.atan2(-(dz - z_el), dr - r_el)
    q2 = th2 + ALPHA2 - q1
    q3 = pitch - q1 - q2
    return q1, q2, q3


def solve_ik(
    ee_target: np.ndarray,
    pitch_target: float,
    q4_target: float,
    q_seed: np.ndarray | None = None,
    w_pitch: float = 2.0,
) -> np.ndarray:
    """Smooth warm-started damped least squares 5-DOF IK with analytical fallback seed.
    Avoids discrete pitch jumps near joint limits by smoothly trading pitch via w_pitch."""
    dx = float(ee_target[0]) - 0.0388353
    dy = float(ee_target[1])
    q0 = -math.atan2(dy, dx)
    r_ee = math.hypot(dx, dy)
    z_ee = float(ee_target[2])
    q4_clamped = float(np.clip(q4_target, Q_MIN[4] + Q_IK_MARGIN, Q_MAX[4] - Q_IK_MARGIN))

    q = None
    if q_seed is not None:
        qs = np.array(q_seed[:5], dtype=float)
        ee_s, _ = fk(qs)
        if np.linalg.norm(ee_s - ee_target) < 0.07 and abs(qs[0] - q0) < 0.45:
            q = qs

    if q is None:
        sol = None
        for dp in [0.0] + [s * d for d in np.linspace(0.05, 0.9, 18) for s in (-1.0, 1.0)]:
            cand = _solve_planar(r_ee, z_ee, pitch_target + dp)
            if cand is not None:
                q1, q2, q3 = cand
                if (
                    Q_MIN[1] + 0.03 <= q1 <= Q_MAX[1] - 0.03
                    and Q_MIN[2] + 0.03 <= q2 <= Q_MAX[2] - 0.03
                    and Q_MIN[3] + 0.03 <= q3 <= Q_MAX[3] - 0.03
                ):
                    sol = cand
                    break
        if sol is not None:
            q = np.array([q0, sol[0], sol[1], sol[2], q4_clamped], dtype=float)
        else:
            q = np.array([q0, 0.0, 0.3, 1.2, q4_clamped], dtype=float)

    q = np.clip(q, Q_MIN[:5] + Q_IK_MARGIN, Q_MAX[:5] - Q_IK_MARGIN)

    eps = 1e-5
    W = np.array([100.0, 100.0, 100.0, float(w_pitch), 20.0], dtype=float)
    lam = 1e-4

    for _ in range(12):
        ee_cur, _ = fk(q)
        p_cur = q[1] + q[2] + q[3]
        err = np.array(
            [
                ee_target[0] - ee_cur[0],
                ee_target[1] - ee_cur[1],
                ee_target[2] - ee_cur[2],
                pitch_target - p_cur,
                q4_clamped - q[4],
            ],
            dtype=float,
        )
        if (
            np.linalg.norm(err[:3]) < 1.5e-5
            and abs(err[4]) < 1.5e-4
            and (abs(err[3]) < 2.5e-4 or q[3] >= Q_MAX[3] - Q_IK_MARGIN - 1e-3)
        ):
            break

        J = np.zeros((5, 5), dtype=float)
        for j in range(5):
            qj = q.copy()
            qj[j] += eps
            ee_j, _ = fk(qj)
            J[:3, j] = (ee_j - ee_cur) / eps
        J[3, 1:4] = 1.0
        J[4, 4] = 1.0

        JW = W[:, None] * J
        A = JW.T @ JW + lam * np.eye(5)
        b = JW.T @ (W * err)
        dq = np.linalg.solve(A, b)
        max_step = float(np.max(np.abs(dq)))
        if max_step > 0.35:
            dq *= 0.35 / max_step
        q = np.clip(q + dq, Q_MIN[:5] + Q_IK_MARGIN, Q_MAX[:5] - Q_IK_MARGIN)

    return q


def quat_to_R(q: np.ndarray) -> np.ndarray:
    """Convert wxyz quaternion to 3x3 rotation matrix."""
    w, x, y, z = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    n = math.sqrt(w * w + x * x + y * y + z * z)
    if n < 1e-12:
        return np.eye(3, dtype=float)
    w, x, y, z = w / n, x / n, y / n, z / n
    return np.array(
        [
            [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - w * z), 2.0 * (x * z + w * y)],
            [2.0 * (x * y + w * z), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - w * x)],
            [2.0 * (x * z - w * y), 2.0 * (y * z + w * x), 1.0 - 2.0 * (x * x + y * y)],
        ],
        dtype=float,
    )


def quat_to_yaw_and_tilt(q: np.ndarray) -> tuple[float, float, np.ndarray]:
    """Return (yaw, tilt_cos, z_axis_world) from wxyz quaternion."""
    R = quat_to_R(q)
    yaw = math.atan2(R[1, 0], R[0, 0])
    z_axis = R[:, 2]
    tilt_cos = float(z_axis[2])
    return yaw, tilt_cos, z_axis


def wrap_pi_over_2(angle: float) -> float:
    """Wrap angle to [-pi/4, +pi/4)."""
    return (angle + math.pi / 4.0) % (math.pi / 2.0) - math.pi / 4.0


def move_toward(cur: np.ndarray, target: np.ndarray, max_step: float) -> np.ndarray:
    diff = target - cur
    dist = float(np.linalg.norm(diff))
    if dist <= max_step or dist < 1e-12:
        return target.copy()
    return cur + diff * (max_step / dist)


def move_scalar(cur: float, target: float, max_step: float) -> float:
    diff = target - cur
    if abs(diff) <= max_step:
        return target
    return cur + math.copysign(max_step, diff)


def plan_wrist_roll(
    peg_xy: np.ndarray, peg_yaw: float, sock_xy: np.ndarray, sock_yaw: float
) -> tuple[float, float, float, float]:
    """Choose jaw-opening orientation phi_peg (normal to a flat face of peg) and
    corresponding (q4_peg, q4_sock) with comfortable joint-limit margin and
    outward-facing open moving jaw (away from arm links and socket)."""
    delta_yaw = wrap_pi_over_2(sock_yaw - peg_yaw)
    to_sock = sock_xy - peg_xy
    n_ts = float(np.linalg.norm(to_sock))
    to_sock_dir = to_sock / n_ts if n_ts > 1e-4 else np.array([1.0, 0.0], dtype=float)

    best = None
    for k in range(-6, 7):
        phi_peg = peg_yaw + k * (math.pi / 2.0)
        x_p = np.array([math.cos(phi_peg), math.sin(phi_peg)], dtype=float)
        # Actual ee position at grasp is shifted +0.013*x_gr from peg
        ee_p = peg_xy + 0.013 * x_p
        q0_peg = -math.atan2(float(ee_p[1]), float(ee_p[0]) - 0.0388353)
        arm_ang_peg = -q0_peg
        q4_peg = q0_peg + phi_peg + ROLL_OFFSET

        for m in (-1, 0, 1):
            dy = delta_yaw + m * (math.pi / 2.0)
            phi_sock = phi_peg + dy
            x_s = np.array([math.cos(phi_sock), math.sin(phi_sock)], dtype=float)
            ee_s = sock_xy + 0.013 * x_s
            q0_sock = -math.atan2(float(ee_s[1]), float(ee_s[0]) - 0.0388353)
            arm_ang_sock = -q0_sock
            q4_sock = q0_sock + phi_sock + ROLL_OFFSET

            margin = min(
                q4_peg - Q_MIN[4],
                Q_MAX[4] - q4_peg,
                q4_sock - Q_MIN[4],
                Q_MAX[4] - q4_sock,
            )
            if margin < 0.40:
                continue

            # Prefer moving jaw (+x_gr) pointing radially outward and away from socket
            inward_pen = max(0.0, -math.cos(phi_peg - arm_ang_peg)) + 0.5 * max(
                0.0, -math.cos(phi_sock - arm_ang_sock)
            )
            toward_sock_pen = max(0.0, float(np.dot(x_p, to_sock_dir)))
            cost = (
                2.0 * inward_pen
                + 0.6 * toward_sock_pen
                + 0.35 * abs(q4_sock - q4_peg)
                + 0.25 * abs(q4_peg)
                + 0.15 * max(abs(q4_peg - Q_MID[4]), abs(q4_sock - Q_MID[4]))
            )
            if best is None or cost < best[0]:
                best = (cost, q4_peg, q4_sock, phi_peg, phi_sock)

    if best is None:
        q0_peg = -math.atan2(float(peg_xy[1]), float(peg_xy[0]) - 0.0388353)
        q0_sock = -math.atan2(float(sock_xy[1]), float(sock_xy[0]) - 0.0388353)
        q4_peg = float(np.clip(q0_peg + peg_yaw + ROLL_OFFSET, Q_MIN[4] + 0.3, Q_MAX[4] - 0.3))
        q4_sock = float(
            np.clip(q4_peg + (q0_sock - q0_peg) + delta_yaw, Q_MIN[4] + 0.3, Q_MAX[4] - 0.3)
        )
        return q4_peg, q4_sock, peg_yaw, peg_yaw + delta_yaw

    _, q4_peg, q4_sock, phi_peg, phi_sock = best
    return q4_peg, q4_sock, phi_peg, phi_sock


# =============================================================================
# Stateful Pick-and-Insert Controller
# =============================================================================

class InsertController:
    def __init__(self) -> None:
        self.reset(0)

    def reset(self, seed: int = 0) -> None:
        self.initialized = False
        self.prev_t = -1.0
        self.phase = "PRE_GRASP_HIGH"
        self.phase_t = 0.0

        self.q_rad_filt = np.zeros(6, dtype=float)
        self.q_norm_filt = np.zeros(6, dtype=float)
        self.q_cmd_rad = np.zeros(6, dtype=float)
        self.u_grip_cmd = 50.0

        self.ee_ref = np.zeros(3, dtype=float)
        self.peg_ref = np.zeros(3, dtype=float)
        self.q4_ref = 0.0
        self.pitch_trim = 0.0
        self.yaw_trim = 0.0
        self.i_err = np.zeros(3, dtype=float)
        self.last_ee_ik_target = np.zeros(3, dtype=float)
        self.release_jaw_opened = False

        # Grasp plan
        self.q4_peg = 0.0
        self.q4_sock = 0.0
        self.phi_peg = 0.0
        self.phi_sock = 0.0
        self.x_gr_peg_xy = np.array([1.0, 0.0], dtype=float)
        # Desired peg center coordinate along x_gr during descent / close:
        # Fixed jaw inner face is at x_gr ~ -0.0113 m; peg half-width is 0.010 m.
        # At x_peg_des = +0.006 m, fixed jaw has ~7.3 mm clearance and open moving jaw > 25 mm.
        # When pinched against fixed jaw, peg center is at x_gr ~ -0.0013 m.
        self.x_peg_des = 0.006
        self.peg_ref_xy = np.zeros(2, dtype=float)
        self.fixed_contact_locked = False
        self.both_contact_time = 0.0
        self.lost_grasp_time = 0.0
        self.pregrasp_slew_done = False

        # Rigid transform from ee to peg in gripper frame, captured at grasp:
        # Default: peg center is at x_gr ~ -0.0013 vs ee at +0.0119 -> dx ~ -0.0132 m
        self.p_peg_in_gr = np.array([-0.0132, 0.0, -0.007], dtype=float)
        self.lifted_verified = False

        # Alignment & insertion tracking
        self.align_good_time = 0.0
        self.insert_retry_count = 0
        self.stall_time = 0.0
        self.dither_t = 0.0
        self.dither_active = False
        self.settled_time = 0.0
        self.release_ee_start = np.zeros(3, dtype=float)
        self.release_x_gr_xy = np.array([1.0, 0.0], dtype=float)
        self.replan_count = 0

    def _set_phase(self, new_phase: str) -> None:
        self.phase = new_phase
        self.phase_t = 0.0

    def _ee_xy_for_x_peg(self, peg_xy: np.ndarray, x_peg_des: float) -> np.ndarray:
        """Compute ee XY so peg center lies at x_gr = x_peg_des in the gripper frame.
        Since ee sits at x_gr = EE_OFFSET[0] (+0.0119 m),
        ee_xy = peg_xy + (EE_OFFSET[0] - x_peg_des) * x_gr_peg_xy."""
        return peg_xy + (float(EE_OFFSET[0]) - x_peg_des) * self.x_gr_peg_xy

    def _plan_from_obs(self, obs: dict) -> None:
        peg = np.asarray(obs["peg"], dtype=float)
        sock = np.asarray(obs["socket"], dtype=float)
        peg_yaw, _, _ = quat_to_yaw_and_tilt(np.asarray(obs["peg_quat"], dtype=float))
        sock_yaw, _, _ = quat_to_yaw_and_tilt(np.asarray(obs["socket_quat"], dtype=float))

        self.q4_peg, self.q4_sock, self.phi_peg, self.phi_sock = plan_wrist_roll(
            peg[:2], peg_yaw, sock[:2], sock_yaw
        )
        self.x_gr_peg_xy = np.array(
            [math.cos(self.phi_peg), math.sin(self.phi_peg)], dtype=float
        )
        self.x_peg_des = 0.006
        self.fixed_contact_locked = False
        self.both_contact_time = 0.0
        self.pregrasp_slew_done = False

    def _init_episode(self, obs: dict, t: float) -> None:
        q_rad = np.asarray(obs["q_rad"], dtype=float)
        q_norm = np.asarray(obs["q"], dtype=float)
        ee = np.asarray(obs["ee"], dtype=float)

        self.q_rad_filt = q_rad.copy()
        self.q_norm_filt = q_norm.copy()
        self.q_cmd_rad = q_rad.copy()
        self.u_grip_cmd = float(q_norm[5])

        self.ee_ref = ee.copy()
        self.last_ee_ik_target = ee.copy()
        self.q4_ref = float(q_rad[4])
        self.pitch_trim = 0.0
        self.yaw_trim = 0.0
        self.i_err = np.zeros(3, dtype=float)
        self.release_jaw_opened = False

        self._plan_from_obs(obs)
        self._set_phase("PRE_GRASP_HIGH")
        self.initialized = True
        self.prev_t = t

    def _compute_grasp_frame_offset(self, ee: np.ndarray, peg: np.ndarray) -> np.ndarray:
        _, R_gr = fk(self.q_rad_filt[:5])
        p_local = R_gr.T @ (peg - ee)
        # Physically plausible bounds around gripped peg (ee at x_gr=+0.0119, peg near x_gr=-0.0013)
        p_local[0] = float(np.clip(p_local[0], -0.026, 0.010))
        p_local[1] = float(np.clip(p_local[1], -0.015, 0.015))
        p_local[2] = float(np.clip(p_local[2], -0.024, 0.010))
        return p_local

    def _ee_target_for_peg(
        self, peg_target: np.ndarray, pitch_des: float, q4_des: float
    ) -> np.ndarray:
        """Feedforward ee position that places the held peg at peg_target
        at the desired (q0, pitch_des, q4_des)."""
        dx = float(peg_target[0]) - 0.0388353
        dy = float(peg_target[1])
        q0_est = -math.atan2(dy, dx)
        q_approx = np.array([q0_est, 0.0, 0.0, pitch_des, q4_des], dtype=float)
        _, R_des = fk(q_approx)
        ee_ff = peg_target - R_des @ self.p_peg_in_gr
        # Refine q0 once with ee_ff
        q0_ref = -math.atan2(float(ee_ff[1]), float(ee_ff[0]) - 0.0388353)
        q_approx[0] = q0_ref
        _, R_des = fk(q_approx)
        return peg_target - R_des @ self.p_peg_in_gr

    def step(self, obs: dict, t: float) -> list[float]:
        if not self.initialized or t < self.prev_t - 1e-6 or (t == 0.0 and self.prev_t > 0.0):
            self.reset(0)
            self._init_episode(obs, t)

        dt = max(1e-3, min(0.05, t - self.prev_t)) if t > self.prev_t else 0.02
        self.prev_t = t
        self.phase_t += dt

        q_rad = np.asarray(obs["q_rad"], dtype=float)
        q_norm = np.asarray(obs["q"], dtype=float)
        qd = np.asarray(obs["qd"], dtype=float)
        ee = np.asarray(obs["ee"], dtype=float)
        peg = np.asarray(obs["peg"], dtype=float)
        sock = np.asarray(obs["socket"], dtype=float)
        peg_quat = np.asarray(obs["peg_quat"], dtype=float)
        sock_quat = np.asarray(obs["socket_quat"], dtype=float)
        peg_vel = np.asarray(obs["peg_vel"], dtype=float)
        peg_c = obs["peg_contacts"]
        sock_c = obs["socket_contacts"]

        # Light EMA filter on joint readings to reject held-out sensor noise
        alpha_q = 0.45
        self.q_rad_filt = alpha_q * q_rad + (1.0 - alpha_q) * self.q_rad_filt
        self.q_norm_filt = alpha_q * q_norm + (1.0 - alpha_q) * self.q_norm_filt

        peg_yaw, peg_tilt_cos, peg_z_axis = quat_to_yaw_and_tilt(peg_quat)
        sock_yaw, _, _ = quat_to_yaw_and_tilt(sock_quat)
        yaw_err_sock = wrap_pi_over_2(sock_yaw - peg_yaw)

        fixed_c = int(peg_c[0])
        moving_c = int(peg_c[1])
        other_c = int(peg_c[2])
        both_jaws = fixed_c > 0 and moving_c > 0
        any_peg_c = (fixed_c + moving_c + other_c) > 0
        any_sock_c = (int(sock_c[0]) + int(sock_c[1]) + int(sock_c[2])) > 0

        horiz_dist_sock = float(np.hypot(peg[0] - sock[0], peg[1] - sock[1]))
        if peg[2] > 0.049 and both_jaws and horiz_dist_sock > 0.043:
            self.lifted_verified = True

        # Radial unit vector at current arm pan angle (for peg pitch-tilt compensation)
        arm_psi = -float(self.q_rad_filt[0])
        r_hat = np.array([math.cos(arm_psi), math.sin(arm_psi)], dtype=float)
        tilt_radial = float(np.dot(peg_z_axis[:2], r_hat))

        # Default control mode variables
        use_joint_space = False
        q5_joint_target = self.q_cmd_rad[:5].copy()
        use_peg_servo = False
        w_pitch = 2.0
        pitch_des = math.pi / 2.0
        q4_des = self.q4_ref
        kp_pos = np.array([0.16, 0.16, 0.18], dtype=float)
        ki_pos = np.array([0.6, 0.6, 0.8], dtype=float)
        freeze_i_xy = False
        freeze_i_z = False

        GRASP_Z = 0.032
        PRE_GRASP_Z = 0.072
        OPEN_GRIP = 70.0

        # =====================================================================
        # State Machine
        # =====================================================================

        if self.phase == "PRE_GRASP_HIGH":
            # Open gripper wide while slewing in joint space (avoids stretched-arm IK singularity)
            self.u_grip_cmd = move_scalar(self.u_grip_cmd, OPEN_GRIP, 85.0 * dt)
            target_xy = self._ee_xy_for_x_peg(peg[:2], self.x_peg_des)
            ee_pre = np.array([target_xy[0], target_xy[1], PRE_GRASP_Z], dtype=float)

            if not self.pregrasp_slew_done:
                use_joint_space = True
                q5_joint_target = solve_ik(
                    ee_pre, math.pi / 2.0, self.q4_peg, q_seed=None, w_pitch=0.6
                )
                self.i_err[:] = 0.0
                self.ee_ref = ee.copy()
                self.q4_ref = float(self.q_cmd_rad[4])
                if (
                    float(np.max(np.abs(self.q_cmd_rad[:5] - q5_joint_target))) < 0.05
                    and float(np.linalg.norm(ee[:2] - target_xy)) < 0.025
                ) or self.phase_t > 2.2:
                    self.pregrasp_slew_done = True
                    self.ee_ref = ee_pre.copy()
                    self.q4_ref = self.q4_peg
                    self.i_err[:] = 0.0
            else:
                # Brief closed-loop settle directly above peg before descending
                self.ee_ref = move_toward(self.ee_ref, ee_pre, 0.14 * dt)
                self.q4_ref = move_scalar(self.q4_ref, self.q4_peg, 2.0 * dt)
                q4_des = self.q4_ref
                w_pitch = 1.2
                kp_pos = np.array([0.18, 0.18, 0.18], dtype=float)
                ki_pos = np.array([0.7, 0.7, 0.8], dtype=float)

                xy_err = float(np.linalg.norm(ee[:2] - target_xy))
                z_err = abs(ee[2] - PRE_GRASP_Z)
                q4_err = abs(self.q_rad_filt[4] - self.q4_peg)
                if (
                    xy_err < 0.0035
                    and z_err < 0.006
                    and q4_err < 0.05
                    and self.q_norm_filt[5] > 58.0
                ) or self.phase_t > 3.2:
                    self.ee_ref = np.array([target_xy[0], target_xy[1], float(ee[2])], dtype=float)
                    self._set_phase("DESCEND_TO_GRASP")

        elif self.phase == "DESCEND_TO_GRASP":
            self.u_grip_cmd = move_scalar(self.u_grip_cmd, OPEN_GRIP, 75.0 * dt)
            target_xy = self._ee_xy_for_x_peg(peg[:2], self.x_peg_des)
            ee_goal = np.array([target_xy[0], target_xy[1], GRASP_Z], dtype=float)

            self.ee_ref[:2] = move_toward(self.ee_ref[:2], ee_goal[:2], 0.06 * dt)
            self.ee_ref[2] = move_scalar(self.ee_ref[2], ee_goal[2], 0.09 * dt)
            self.q4_ref = move_scalar(self.q4_ref, self.q4_peg, 1.5 * dt)
            q4_des = self.q4_ref
            w_pitch = 2.5
            kp_pos = np.array([0.18, 0.18, 0.18], dtype=float)
            ki_pos = np.array([0.8, 0.8, 0.8], dtype=float)

            if (abs(ee[2] - GRASP_Z) < 0.003 and np.linalg.norm(ee[:2] - target_xy) < 0.0035) or (
                self.phase_t > 1.8
            ):
                self.peg_ref_xy = peg[:2].copy()
                self.fixed_contact_locked = False
                self.both_contact_time = 0.0
                self._set_phase("CLOSE")

        elif self.phase == "CLOSE":
            w_pitch = 3.0
            q4_des = self.q4_peg
            self.q4_ref = self.q4_peg
            kp_pos = np.array([0.16, 0.16, 0.16], dtype=float)
            ki_pos = np.array([0.5, 0.5, 0.6], dtype=float)

            # Gently bring fixed jaw into light contact with peg's -x_gr face
            if fixed_c > 0 and not self.fixed_contact_locked:
                self.fixed_contact_locked = True
                # Back off 0.4 mm so fixed jaw backs up the peg without tipping it
                self.x_peg_des = min(0.006, self.x_peg_des + 0.0004)
            elif not self.fixed_contact_locked:
                slide_speed = 0.020 if moving_c > 0 else 0.017
                self.x_peg_des = max(-0.003, self.x_peg_des - slide_speed * dt)

            target_xy = self._ee_xy_for_x_peg(self.peg_ref_xy, self.x_peg_des)
            self.ee_ref[:2] = move_toward(self.ee_ref[:2], target_xy, 0.03 * dt)
            self.ee_ref[2] = move_scalar(self.ee_ref[2], GRASP_Z, 0.03 * dt)

            # Close moving jaw smoothly: fast through free air, gentle near peg, firm pinch on both
            if both_jaws:
                self.both_contact_time += dt
                squeeze_target = max(0.0, float(self.q_norm_filt[5]) - 12.5)
                self.u_grip_cmd = move_scalar(self.u_grip_cmd, squeeze_target, 40.0 * dt)
                freeze_i_xy = True
            else:
                self.both_contact_time = max(0.0, self.both_contact_time - 2.0 * dt)
                if self.u_grip_cmd > 42.0:
                    close_rate = 75.0
                elif moving_c > 0:
                    close_rate = 15.0
                elif not self.fixed_contact_locked and self.x_peg_des > 0.001:
                    # Wait gently so fixed jaw backs up the peg before moving jaw pushes it
                    close_rate = 14.0
                else:
                    close_rate = 24.0
                self.u_grip_cmd = max(0.0, self.u_grip_cmd - close_rate * dt)

            if self.both_contact_time >= 0.24:
                self.p_peg_in_gr = self._compute_grasp_frame_offset(ee, peg)
                self.peg_ref = peg.copy()
                self.pitch_trim = 0.0
                self.yaw_trim = 0.0
                self.lost_grasp_time = 0.0
                # Bumpless transfer into peg servo
                ee_ff_now = self._ee_target_for_peg(self.peg_ref, math.pi / 2.0, self.q4_peg)
                self.i_err = np.clip(self.last_ee_ik_target - ee_ff_now, -0.025, 0.025)
                self._set_phase("LIFT")
            elif self.phase_t > 2.6 and not both_jaws:
                self.replan_count += 1
                if self.replan_count <= 3 and peg_tilt_cos > 0.85:
                    self._plan_from_obs(obs)
                    self.ee_ref = ee.copy()
                    self.i_err[:] = 0.0
                    self._set_phase("PRE_GRASP_HIGH")
                else:
                    self.p_peg_in_gr = self._compute_grasp_frame_offset(ee, peg)
                    self.peg_ref = peg.copy()
                    self.i_err[:] = 0.0
                    self._set_phase("LIFT")

        elif self.phase == "LIFT":
            use_peg_servo = True
            w_pitch = 1.5
            squeeze_target = max(0.0, float(self.q_norm_filt[5]) - 12.5)
            self.u_grip_cmd = move_scalar(self.u_grip_cmd, squeeze_target, 45.0 * dt)

            LIFT_PEG_Z = 0.058
            peg_goal = np.array([self.peg_ref_xy[0], self.peg_ref_xy[1], LIFT_PEG_Z], dtype=float)
            self.peg_ref[:2] = move_toward(self.peg_ref[:2], peg_goal[:2], 0.04 * dt)
            self.peg_ref[2] = move_scalar(self.peg_ref[2], peg_goal[2], 0.075 * dt)
            q4_des = self.q4_ref

            kp_pos = np.array([0.15, 0.15, 0.18], dtype=float)
            ki_pos = np.array([0.5, 0.5, 0.7], dtype=float)

            # Gently absorb any 1-2 mm slip in jaws after liftoff
            if both_jaws and peg[2] > 0.042 and not any_sock_c:
                p_obs = self._compute_grasp_frame_offset(ee, peg)
                self.p_peg_in_gr = 0.92 * self.p_peg_in_gr + 0.08 * p_obs

            if not any_peg_c and peg[2] < 0.032:
                self.lost_grasp_time += dt
            else:
                self.lost_grasp_time = 0.0

            if self.lost_grasp_time > 0.25 and self.replan_count < 3 and peg_tilt_cos > 0.85:
                self.replan_count += 1
                self._plan_from_obs(obs)
                self.ee_ref = ee.copy()
                self.i_err[:] = 0.0
                self._set_phase("PRE_GRASP_HIGH")
            elif (self.lifted_verified and peg[2] >= 0.053) or (
                peg[2] >= 0.055 and self.phase_t > 0.5
            ) or self.phase_t > 2.2:
                self._set_phase("CARRY")

        elif self.phase == "CARRY":
            use_peg_servo = True
            w_pitch = 1.5
            squeeze_target = max(0.0, float(self.q_norm_filt[5]) - 12.5)
            self.u_grip_cmd = move_scalar(self.u_grip_cmd, squeeze_target, 45.0 * dt)

            CARRY_PEG_Z = 0.058
            peg_goal = np.array([sock[0], sock[1], CARRY_PEG_Z], dtype=float)
            self.peg_ref[:2] = move_toward(self.peg_ref[:2], peg_goal[:2], 0.16 * dt)
            self.peg_ref[2] = move_scalar(self.peg_ref[2], peg_goal[2], 0.05 * dt)

            # Rotate wrist_roll smoothly toward socket alignment while carrying
            self.q4_ref = move_scalar(self.q4_ref, self.q4_sock, 1.8 * dt)
            q4_des = self.q4_ref

            kp_pos = np.array([0.16, 0.16, 0.18], dtype=float)
            ki_pos = np.array([0.5, 0.5, 0.7], dtype=float)

            if both_jaws and peg[2] > 0.045 and not any_sock_c:
                p_obs = self._compute_grasp_frame_offset(ee, peg)
                self.p_peg_in_gr = 0.95 * self.p_peg_in_gr + 0.05 * p_obs

            if not any_peg_c and peg[2] < 0.032 and horiz_dist_sock > 0.015:
                self.lost_grasp_time += dt
            else:
                self.lost_grasp_time = 0.0

            if self.lost_grasp_time > 0.25 and self.replan_count < 3 and peg_tilt_cos > 0.85:
                self.replan_count += 1
                self._plan_from_obs(obs)
                self.ee_ref = ee.copy()
                self.i_err[:] = 0.0
                self._set_phase("PRE_GRASP_HIGH")
            elif (
                np.linalg.norm(peg[:2] - sock[:2]) < 0.012
                and abs(self.q_rad_filt[4] - self.q4_sock) < 0.12
            ) or self.phase_t > 3.2:
                self.align_good_time = 0.0
                self._set_phase("ALIGN_ABOVE")

        elif self.phase == "ALIGN_ABOVE":
            use_peg_servo = True
            w_pitch = 3.0
            squeeze_target = max(0.0, float(self.q_norm_filt[5]) - 12.5)
            self.u_grip_cmd = move_scalar(self.u_grip_cmd, squeeze_target, 45.0 * dt)

            ALIGN_PEG_Z = 0.049
            peg_goal = np.array([sock[0], sock[1], ALIGN_PEG_Z], dtype=float)
            self.peg_ref[:2] = move_toward(self.peg_ref[:2], peg_goal[:2], 0.05 * dt)
            self.peg_ref[2] = move_scalar(self.peg_ref[2], peg_goal[2], 0.04 * dt)

            # Closed-loop yaw servo directly on observed peg_quat vs socket_quat
            self.yaw_trim = float(np.clip(self.yaw_trim + 1.0 * yaw_err_sock * dt, -0.35, 0.35))
            q4_target_cl = float(
                np.clip(
                    self.q4_sock + 0.35 * yaw_err_sock + self.yaw_trim,
                    Q_MIN[4] + 0.04,
                    Q_MAX[4] - 0.04,
                )
            )
            self.q4_ref = move_scalar(self.q4_ref, q4_target_cl, 1.4 * dt)
            q4_des = self.q4_ref

            # Closed-loop radial tilt servo so peg enters dead vertical
            self.pitch_trim = float(
                np.clip(self.pitch_trim - 0.8 * tilt_radial * dt, -0.18, 0.18)
            )
            pitch_des = math.pi / 2.0 + self.pitch_trim - 0.18 * tilt_radial

            kp_pos = np.array([0.22, 0.22, 0.20], dtype=float)
            ki_pos = np.array([1.0, 1.0, 0.9], dtype=float)

            xy_err_peg = float(np.linalg.norm(peg[:2] - sock[:2]))
            z_err_peg = abs(peg[2] - ALIGN_PEG_Z)
            aligned = (
                xy_err_peg < 0.0008
                and abs(yaw_err_sock) < 0.022
                and z_err_peg < 0.003
                and peg_tilt_cos > 0.990
            )
            relaxed_aligned = (
                self.phase_t > 1.6
                and xy_err_peg < 0.0014
                and abs(yaw_err_sock) < 0.045
                and z_err_peg < 0.004
            )
            if aligned or relaxed_aligned:
                self.align_good_time += dt
            else:
                self.align_good_time = max(0.0, self.align_good_time - 2.0 * dt)

            if self.align_good_time >= 0.12 or self.phase_t > 2.6:
                self.stall_time = 0.0
                self.dither_active = False
                self.dither_t = 0.0
                self.settled_time = 0.0
                self._set_phase("INSERT")

        elif self.phase == "INSERT":
            use_peg_servo = True
            w_pitch = 3.0
            squeeze_target = max(0.0, float(self.q_norm_filt[5]) - 12.5)
            self.u_grip_cmd = move_scalar(self.u_grip_cmd, squeeze_target, 45.0 * dt)

            in_hole = peg[2] <= 0.0395

            if not in_hole:
                # Above or entering hole lip: precision closed-loop XY, yaw, pitch
                self.yaw_trim = float(np.clip(self.yaw_trim + 0.8 * yaw_err_sock * dt, -0.35, 0.35))
                q4_target_cl = float(
                    np.clip(
                        self.q4_sock + 0.30 * yaw_err_sock + self.yaw_trim,
                        Q_MIN[4] + 0.04,
                        Q_MAX[4] - 0.04,
                    )
                )
                self.pitch_trim = float(
                    np.clip(self.pitch_trim - 0.7 * tilt_radial * dt, -0.18, 0.18)
                )
                pitch_des = math.pi / 2.0 + self.pitch_trim - 0.15 * tilt_radial

                # Detect hang-up on top rim of socket (peg bottom at z=0.020 -> peg center at z=0.045)
                if peg[2] > 0.041 and self.peg_ref[2] < peg[2] - 0.0040:
                    self.stall_time += dt
                else:
                    self.stall_time = max(0.0, self.stall_time - 2.0 * dt)

                if self.stall_time > 0.30 and not self.dither_active:
                    xy_err_now = float(np.linalg.norm(peg[:2] - sock[:2]))
                    if self.insert_retry_count < 2 and (
                        xy_err_now > 0.0007 or abs(yaw_err_sock) > 0.025
                    ):
                        self.insert_retry_count += 1
                        self.peg_ref[2] = 0.050
                        self.align_good_time = 0.0
                        self._set_phase("ALIGN_ABOVE")
                    else:
                        self.dither_active = True
                        self.dither_t = 0.0

                if self.dither_active:
                    self.dither_t += dt
                    ang = 2.0 * math.pi * 1.5 * self.dither_t
                    rad = 0.0007 * min(1.0, self.dither_t / 0.3)
                    dither_xy = np.array([rad * math.cos(ang), rad * math.sin(ang)], dtype=float)
                    dither_yaw = 0.025 * math.sin(2.0 * math.pi * 1.0 * self.dither_t)
                    self.peg_ref[:2] = sock[:2] + dither_xy
                    self.peg_ref[2] = min(self.peg_ref[2], peg[2] - 0.0025)
                    q4_target_cl = float(
                        np.clip(q4_target_cl + dither_yaw, Q_MIN[4] + 0.04, Q_MAX[4] - 0.04)
                    )
                    if self.dither_t > 1.6 and self.insert_retry_count < 3:
                        self.insert_retry_count += 1
                        self.dither_active = False
                        self.peg_ref[2] = 0.050
                        self.align_good_time = 0.0
                        self._set_phase("ALIGN_ABOVE")
                else:
                    self.peg_ref[:2] = move_toward(self.peg_ref[:2], sock[:2], 0.03 * dt)
                    self.peg_ref[2] = move_scalar(self.peg_ref[2], 0.0245, 0.020 * dt)

                self.q4_ref = move_scalar(self.q4_ref, q4_target_cl, 1.2 * dt)
                q4_des = self.q4_ref
                kp_pos = np.array([0.22, 0.22, 0.18], dtype=float)
                ki_pos = np.array([0.9, 0.9, 0.8], dtype=float)
            else:
                # Peg is guided inside the hole: gentle compliant descent, freeze XY/yaw integrators
                self.dither_active = False
                self.stall_time = 0.0
                freeze_i_xy = True
                self.peg_ref[:2] = sock[:2].copy()
                z_goal = 0.0252
                self.peg_ref[2] = move_scalar(self.peg_ref[2], z_goal, 0.022 * dt)
                q4_des = self.q4_ref
                pitch_des = math.pi / 2.0 + self.pitch_trim
                kp_pos = np.array([0.10, 0.10, 0.18], dtype=float)
                ki_pos = np.array([0.0, 0.0, 0.6], dtype=float)

            seated = (
                peg[2] <= 0.0262
                and float(np.linalg.norm(peg[:2] - sock[:2])) < 0.0028
                and peg_tilt_cos > 0.98
            )
            bottomed_out = (
                peg[2] <= 0.0272
                and abs(float(peg_vel[2])) < 0.004
                and float(np.linalg.norm(peg[:2] - sock[:2])) < 0.0028
            )
            if seated or bottomed_out or (any_sock_c and peg[2] < 0.0278):
                self.settled_time += dt
            else:
                self.settled_time = 0.0

            if self.settled_time >= 0.12 or (self.phase_t > 6.0 and peg[2] < 0.028):
                self.ee_ref = ee.copy()
                self.release_ee_start = ee.copy()
                # Bumpless transfer so arm holds exact position while jaws open
                self.i_err = np.clip(self.last_ee_ik_target - ee, -0.025, 0.025)
                self.release_jaw_opened = False
                _, R_cur = fk(self.q_rad_filt[:5])
                x_xy = R_cur[:2, 0]
                nx = float(np.linalg.norm(x_xy))
                self.release_x_gr_xy = x_xy / nx if nx > 1e-4 else np.array([1.0, 0.0])
                self._set_phase("RELEASE")

        elif self.phase == "RELEASE":
            # Two-stage release:
            # 1) Hold arm stationary while opening moving jaw clear of peg.
            # 2) Peel fixed jaw gently away (-x_gr) before retracting vertically.
            use_peg_servo = False
            w_pitch = 2.5
            freeze_i_xy = True
            freeze_i_z = True
            kp_pos = np.array([0.15, 0.15, 0.15], dtype=float)
            ki_pos = np.array([0.0, 0.0, 0.0], dtype=float)
            pitch_des = math.pi / 2.0 + self.pitch_trim
            q4_des = self.q4_ref

            self.u_grip_cmd = move_scalar(self.u_grip_cmd, OPEN_GRIP, 90.0 * dt)

            if not self.release_jaw_opened:
                self.ee_ref = self.release_ee_start.copy()
                if (moving_c == 0 and self.q_norm_filt[5] > 38.0) or self.phase_t > 0.42:
                    self.release_jaw_opened = True
            else:
                detach_goal = self.release_ee_start.copy()
                detach_goal[:2] -= 0.005 * self.release_x_gr_xy
                self.ee_ref = move_toward(self.ee_ref, detach_goal, 0.025 * dt)

            if (
                self.release_jaw_opened
                and not any_peg_c
                and not any_sock_c
                and self.q_norm_filt[5] > 48.0
                and self.phase_t > 0.30
            ) or self.phase_t > 1.1:
                self._set_phase("RETRACT")

        elif self.phase == "RETRACT":
            use_peg_servo = False
            w_pitch = 0.4
            freeze_i_xy = True
            freeze_i_z = True
            kp_pos = np.array([0.15, 0.15, 0.15], dtype=float)
            ki_pos = np.array([0.0, 0.0, 0.0], dtype=float)
            q4_des = self.q4_ref
            self.u_grip_cmd = move_scalar(self.u_grip_cmd, OPEN_GRIP, 60.0 * dt)

            retract_goal = self.ee_ref.copy()
            retract_goal[2] = 0.090
            self.ee_ref = move_toward(self.ee_ref, retract_goal, 0.11 * dt)

            if (ee[2] > 0.080 and not any_peg_c and not any_sock_c) or self.phase_t > 1.6:
                self._set_phase("DONE")

        else:  # DONE
            use_peg_servo = False
            w_pitch = 0.4
            freeze_i_xy = True
            freeze_i_z = True
            kp_pos = np.array([0.12, 0.12, 0.12], dtype=float)
            ki_pos = np.array([0.0, 0.0, 0.0], dtype=float)
            q4_des = self.q4_ref
            self.u_grip_cmd = move_scalar(self.u_grip_cmd, OPEN_GRIP, 40.0 * dt)

        # =====================================================================
        # Closed-Loop Cartesian PI -> Smooth IK -> Safe Rate-Limited Targets
        # =====================================================================

        if use_joint_space:
            q5_ik = q5_joint_target
            self.last_ee_ik_target = ee.copy()
            max_dq_arm = np.array([2.2, 2.0, 2.2, 2.4, 2.6], dtype=float) * dt
        else:
            if use_peg_servo:
                ee_ff = self._ee_target_for_peg(self.peg_ref, pitch_des, q4_des)
                err = self.peg_ref - peg
            else:
                ee_ff = self.ee_ref
                err = self.ee_ref - ee

            # Anti-windup integral update
            if not freeze_i_xy:
                self.i_err[:2] = np.clip(
                    self.i_err[:2] + ki_pos[:2] * err[:2] * dt, -0.025, 0.025
                )
            if not freeze_i_z:
                self.i_err[2] = float(
                    np.clip(self.i_err[2] + ki_pos[2] * err[2] * dt, -0.025, 0.025)
                )

            ee_ik_target = ee_ff + kp_pos * err + self.i_err
            # Safety floor so gripper tips never drive into the table
            ee_ik_target[2] = max(0.018, float(ee_ik_target[2]))
            self.last_ee_ik_target = ee_ik_target.copy()

            q5_ik = solve_ik(
                ee_ik_target,
                pitch_des,
                q4_des,
                q_seed=self.q_cmd_rad[:5],
                w_pitch=w_pitch,
            )
            max_dq_arm = np.array([2.0, 1.9, 2.0, 2.2, 2.4], dtype=float) * dt

        # Smooth joint-space rate limiting (well below 5.0 rad/s safety trip)
        dq = np.clip(q5_ik - self.q_cmd_rad[:5], -max_dq_arm, max_dq_arm)
        self.q_cmd_rad[:5] = np.clip(
            self.q_cmd_rad[:5] + dq, Q_MIN[:5] + 0.005, Q_MAX[:5] - 0.005
        )
        self.q_cmd_rad[5] = float(
            Q_MIN[5] + (np.clip(self.u_grip_cmd, 0.0, 100.0) / 100.0) * (Q_MAX[5] - Q_MIN[5])
        )

        u_des = q_rad_to_norm(self.q_cmd_rad)
        u_des[5] = float(np.clip(self.u_grip_cmd, 0.0, 100.0))

        # Safety envelope: stay within 13.5 norm units of measured position (< 15 clamp)
        u_out = np.clip(u_des, q_norm - 13.5, q_norm + 13.5)

        # Active speed-trip brake if any joint speed approaches 5.0 rad/s
        for i in range(6):
            spd = abs(float(qd[i]))
            if spd > 3.0:
                brake = min(1.0, (spd - 3.0) / 1.5)
                u_out[i] = (1.0 - brake) * u_out[i] + brake * float(q_norm[i])

        u_out[:5] = np.clip(u_out[:5], -100.0, 100.0)
        u_out[5] = np.clip(u_out[5], 0.0, 100.0)

        return [float(x) for x in u_out]


_CTRL = InsertController()


def reset(seed: int) -> None:
    _CTRL.reset(seed)


def control(obs: dict, t: float) -> list[float]:
    return _CTRL.step(obs, t)
