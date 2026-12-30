import math
import numpy as np

# MuJoCo Menagerie robotstudio_so101 (so101_new_calib) joint limits (rad)
# Order: shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper
Q_LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385, -0.174533], dtype=float)
Q_HI = np.array([ 1.91986,  1.74533,  1.69,  1.65806,  2.84121,  1.74533], dtype=float)
Q_SPAN = Q_HI - Q_LO

ROLL_OFFSET = 0.0486795
SH_X = 0.0388353
L1 = math.hypot(0.028, 0.11257)
L2 = math.hypot(0.1349, 0.0052)
A1 = math.atan2(0.028, 0.11257)
A2 = math.pi / 2.0 - math.atan2(0.0052, 0.1349)

# Gripper geometry (moving_jaw_so101_v1 opens in +X_gripper)
L_JAW = 0.0747
L_JAW_EFF = 0.065  # effective lever arm near upper-middle of peg
Q5_CLOSED = -0.174533
D_FIXED = 0.0200  # fixed jaw inner face distance in -X_gripper from gripperframe site


def _rot_x(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]])


def _rot_y(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]])


def _rot_z(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def _rpy_mat(r: float, p: float, y: float) -> np.ndarray:
    return _rot_z(y) @ _rot_y(p) @ _rot_x(r)


R_SH = _rpy_mat(math.pi, 0.0, -math.pi)
R_UA = _rpy_mat(-math.pi / 2.0, -math.pi / 2.0, 0.0)
R_LA = _rpy_mat(0.0, 0.0, math.pi / 2.0)
R_WR = _rpy_mat(0.0, 0.0, -math.pi / 2.0)
R_GR = _rpy_mat(math.pi / 2.0, ROLL_OFFSET, math.pi)

P_SH = np.array([0.0388353, -8.97657e-09, 0.0624])
P_UA = np.array([-0.0303992, -0.0182778, -0.0542])
P_LA = np.array([-0.11257, -0.028, 1.73763e-05])
P_WR = np.array([-0.1349, 0.0052, 3.62355e-05])
P_GR = np.array([0.0, -0.0611, 0.0181])
P_EE = np.array([0.01204, -0.000218121, -0.0981274])


def rad_to_norm(q_rad: np.ndarray) -> np.ndarray:
    out = np.empty(6, dtype=float)
    out[:5] = -100.0 + 200.0 * (q_rad[:5] - Q_LO[:5]) / Q_SPAN[:5]
    out[5] = 100.0 * (q_rad[5] - Q_LO[5]) / Q_SPAN[5]
    return out


def norm_to_rad(q_norm: np.ndarray) -> np.ndarray:
    out = np.empty(6, dtype=float)
    out[:5] = Q_LO[:5] + (q_norm[:5] + 100.0) * (Q_SPAN[:5] / 200.0)
    out[5] = Q_LO[5] + q_norm[5] * (Q_SPAN[5] / 100.0)
    return out


def q5_norm_to_rad(q5_norm: float) -> float:
    return float(Q_LO[5] + q5_norm * (Q_SPAN[5] / 100.0))


def q5_rad_to_norm(q5_rad: float) -> float:
    return float(100.0 * (q5_rad - Q_LO[5]) / Q_SPAN[5])


def fk(q5: np.ndarray):
    """Exact forward kinematics for robotstudio_so101 gripperframe site."""
    p = P_SH.copy()
    R = R_SH @ _rot_z(float(q5[0]))
    p = p + R @ P_UA
    R = R @ R_UA @ _rot_z(float(q5[1]))
    p = p + R @ P_LA
    R = R @ R_LA @ _rot_z(float(q5[2]))
    p = p + R @ P_WR
    R = R @ R_WR @ _rot_z(float(q5[3]))
    p = p + R @ P_GR
    R = R @ R_GR @ _rot_z(float(q5[4]))
    ee = p + R @ P_EE
    return ee, R


def _solve_planar(r_sh: float, z: float, pitch: float):
    rw = (r_sh - 0.0303992) - 0.1592274 * math.cos(pitch)
    zw = (z - 0.1166) + 0.1592274 * math.sin(pitch)
    d = math.hypot(rw, zw)
    if d > L1 + L2 - 1e-5 or d < abs(L1 - L2) + 1e-5:
        return None
    cos_g = max(-1.0, min(1.0, (d * d - L1 * L1 - L2 * L2) / (2.0 * L1 * L2)))
    delta = math.acos(cos_g)
    q2 = delta - (A2 - A1)
    beta = math.atan2(rw, zw)
    psi = math.atan2(L2 * math.sin(delta), L1 + L2 * math.cos(delta))
    q1 = (beta - psi) - A1
    q3 = pitch - q1 - q2
    if (Q_LO[1] + 0.015 <= q1 <= Q_HI[1] - 0.015
            and Q_LO[2] + 0.015 <= q2 <= Q_HI[2] - 0.015
            and Q_LO[3] + 0.015 <= q3 <= Q_HI[3] - 0.015):
        return (q1, q2, q3)
    return None


def ik(p_des: np.ndarray, yaw_g_des: float, pitch_des: float = math.pi / 2.0, q_seed=None) -> np.ndarray:
    """Exact 5-DOF IK: hits p_des, wrist pitch (relaxed smoothly if q3 saturates), and gripper yaw."""
    c, s = math.cos(yaw_g_des), math.sin(yaw_g_des)
    off_x = c * P_EE[0] - s * P_EE[1]
    off_y = s * P_EE[0] + c * P_EE[1]
    wx = float(p_des[0]) - off_x
    wy = float(p_des[1]) - off_y
    q0 = -math.atan2(wy, wx - SH_X)
    r_sh = math.hypot(wx - SH_X, wy)
    q4 = yaw_g_des + q0 + ROLL_OFFSET

    pitch_use = float(pitch_des)
    sol = _solve_planar(r_sh, float(p_des[2]), pitch_use)
    if sol is None:
        for step in range(1, 50):
            dp = step * 0.02
            sol = _solve_planar(r_sh, float(p_des[2]), pitch_des - dp)
            if sol is not None:
                pitch_use = pitch_des - dp
                break
        if sol is None:
            for step in range(1, 35):
                dp = step * 0.02
                sol = _solve_planar(r_sh, float(p_des[2]), pitch_des + dp)
                if sol is not None:
                    pitch_use = pitch_des + dp
                    break

    if sol is not None:
        q = np.array([q0, sol[0], sol[1], sol[2], q4], dtype=float)
    elif q_seed is not None:
        q = np.array(q_seed[:5], dtype=float)
    else:
        q = np.array([q0, 0.0, 0.3, 1.2, q4], dtype=float)

    q = np.clip(q, Q_LO[:5] + 0.008, Q_HI[:5] - 0.008)

    # Exact 5D Gauss-Newton / damped least squares refinement
    eps = 1e-6
    for _ in range(5):
        ee, _ = fk(q)
        res = np.array([
            ee[0] - p_des[0],
            ee[1] - p_des[1],
            ee[2] - p_des[2],
            (q[1] + q[2] + q[3]) - pitch_use,
            (q[4] - ROLL_OFFSET - q[0]) - yaw_g_des,
        ], dtype=float)
        if (res[0] * res[0] + res[1] * res[1] + res[2] * res[2] < 1e-12
                and abs(res[3]) < 1e-5 and abs(res[4]) < 1e-5):
            break
        J = np.zeros((5, 5), dtype=float)
        for j in range(5):
            qp = q.copy()
            qp[j] += eps
            eep, _ = fk(qp)
            J[:3, j] = (eep - ee) / eps
        J[3, 1] = 1.0
        J[3, 2] = 1.0
        J[3, 3] = 1.0
        J[4, 0] = -1.0
        J[4, 4] = 1.0
        # Weight position highest so it always hits exact XYZ
        W = np.diag([100.0, 100.0, 100.0, 1.0, 4.0])
        A = J.T @ W @ J + 1e-7 * np.eye(5)
        b = -(J.T @ W @ res)
        try:
            dq = np.linalg.solve(A, b)
        except np.linalg.LinAlgError:
            break
        q = np.clip(q + dq, Q_LO[:5] + 0.005, Q_HI[:5] - 0.005)
    return q


def quat_yaw(quat) -> float:
    w, x, y, z = float(quat[0]), float(quat[1]), float(quat[2]), float(quat[3])
    return math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))


def quat_z_axis(quat) -> np.ndarray:
    w, x, y, z = float(quat[0]), float(quat[1]), float(quat[2]), float(quat[3])
    return np.array([
        2.0 * (x * z + w * y),
        2.0 * (y * z - w * x),
        1.0 - 2.0 * (x * x + y * y),
    ], dtype=float)


def wrap_90(angle: float) -> float:
    return ((angle + math.pi / 4.0) % (math.pi / 2.0)) - math.pi / 4.0


def wrap_pi(angle: float) -> float:
    return ((angle + math.pi) % (2.0 * math.pi)) - math.pi


def jaw_gap(q5_rad: float) -> float:
    return max(0.0, L_JAW * (math.sin(q5_rad) - math.sin(Q5_CLOSED)))


def ee_offset_for_peg_center(q5_rad: float) -> float:
    """Signed offset along +X_gripper from obs['ee'] to midpoint between jaws at peg height."""
    gap_eff = max(0.0, L_JAW_EFF * (math.sin(q5_rad) - math.sin(Q5_CLOSED)))
    return 0.5 * gap_eff - D_FIXED


class SO101InsertController:
    def __init__(self):
        self.reset(0)

    def reset(self, seed: int = 0):
        self.initialized = False
        self.state = "APPROACH_PEG"
        self.state_t = 0.0
        self.last_t = 0.0

        # Filtered joint estimates
        self.q_filt = np.zeros(6, dtype=float)
        self.q_rad_filt = np.zeros(6, dtype=float)
        self.qd_filt = np.zeros(6, dtype=float)
        self.cmd_rad = np.zeros(6, dtype=float)

        # Task-space PI integrators
        self.p_int = np.zeros(3, dtype=float)
        self.pitch_int = 0.0
        self.yaw_int = 0.0
        self.d_ee_peg_filt = np.array([0.0, 0.0, 0.011], dtype=float)

        # Plan variables
        self.yaw_g_grasp = 0.0
        self.yaw_g_insert = 0.0
        self.u_jaw_grasp = np.array([1.0, 0.0, 0.0], dtype=float)
        self.q5_open_norm = 54.0
        self.z_grasp = 0.034
        self.extra_jaw_off = 0.0

        # State-specific memories
        self.descend_z = 0.076
        self.grasp_ee_xy = np.zeros(2, dtype=float)
        self.grasp_q5_rad = 0.86
        self.grasp_peg_xy_start = np.zeros(2, dtype=float)
        self.grasp_prev_c0 = 0
        self.q5_contact_norm = 14.0
        self.squeeze_level = 0.0

        self.lift_z_des = 0.025
        self.lift_xy = np.zeros(2, dtype=float)
        self.lift_hold_steps = 0
        self.lift_achieved = False
        self.drop_timer = 0.0

        self.carry_r_start = 0.20
        self.carry_a_start = 0.0
        self.carry_yaw_start = 0.0
        self.carry_s = 0.0

        self.align_ok_steps = 0
        self.insert_z_des = 0.049
        self.insert_best_z = 0.060
        self.insert_stall_t = 0.0
        self.insert_retry = 0
        self.insert_nudge = np.zeros(2, dtype=float)
        self.seated_steps = 0

        self.release_ee = np.zeros(3, dtype=float)
        self.release_yaw_g = 0.0
        self.release_q5_start = 15.0
        self.release_q5_des = 15.0
        self.release_peel = 0.0
        self.retract_z_des = 0.040
        self.hold_cmd_rad = np.zeros(6, dtype=float)

        self.recover_z_des = 0.092
        self.recover_xy = np.zeros(2, dtype=float)
        self.total_retries = 0

    def _transition(self, new_state: str):
        self.state = new_state
        self.state_t = 0.0

    def _plan_grasp_yaw(self, peg: np.ndarray, socket: np.ndarray, peg_quat, socket_quat):
        yaw_peg = quat_yaw(peg_quat)
        yaw_sock = quat_yaw(socket_quat)
        q0_peg = -math.atan2(float(peg[1]), float(peg[0]) - SH_X)
        q0_sock = -math.atan2(float(socket[1]), float(socket[0]) - SH_X)
        dyaw = wrap_90(yaw_sock - yaw_peg)
        off_open = ee_offset_for_peg_center(q5_norm_to_rad(self.q5_open_norm))

        best = None
        for k in range(-4, 5):
            yg = yaw_peg + k * (math.pi / 2.0)
            q4_g = yg + q0_peg + ROLL_OFFSET
            q4_i = (yg + dyaw) + q0_sock + ROLL_OFFSET
            margin = min(q4_g - Q_LO[4], Q_HI[4] - q4_g, q4_i - Q_LO[4], Q_HI[4] - q4_i)
            if margin < 0.30:
                continue
            uj = np.array([math.cos(yg), math.sin(yg)], dtype=float)
            ee_xy = peg[:2] - off_open * uj
            # Wrist axis during open approach is at ee_xy - P_EE[0] * uj
            wx_open = ee_xy[0] - P_EE[0] * uj[0]
            wy_open = ee_xy[1] - P_EE[0] * uj[1]
            r_wrist = math.hypot(float(wx_open) - SH_X, float(wy_open))
            # Avoid pointing the open moving jaw directly at the socket if nearby
            to_sock = socket[:2] - peg[:2]
            dist_ps = float(np.linalg.norm(to_sock))
            sock_pen = 0.0
            if dist_ps < 0.115 and dist_ps > 1e-4:
                align_sock = float(np.dot(uj, to_sock / dist_ps))
                if align_sock > 0.5:
                    sock_pen = 2.0 * (align_sock - 0.5)
            # Prefer well-centered wrist radius (0.12..0.215) and generous wrist_roll margin
            score = (
                max(0.0, r_wrist - 0.210) * 100.0
                + max(0.0, 0.125 - r_wrist) * 100.0
                + r_wrist * 4.0
                + sock_pen
                - min(margin, 1.0)
            )
            if best is None or score < best[0]:
                best = (score, yg, yg + dyaw, uj)

        if best is None:
            yg = yaw_peg
            self.yaw_g_grasp = yg
            self.yaw_g_insert = yg + dyaw
            self.u_jaw_grasp = np.array([math.cos(yg), math.sin(yg), 0.0], dtype=float)
        else:
            _, yg, yi, uj = best
            self.yaw_g_grasp = yg
            self.yaw_g_insert = yi
            self.u_jaw_grasp = np.array([uj[0], uj[1], 0.0], dtype=float)

    def _update_lift_flag(self, peg: np.ndarray, socket: np.ndarray, c0: int, c1: int):
        if not self.lift_achieved:
            dist_sock = math.hypot(float(peg[0] - socket[0]), float(peg[1] - socket[1]))
            if c0 > 0 and c1 > 0 and peg[2] > 0.049 and dist_sock > 0.044:
                self.lift_hold_steps += 1
                if self.lift_hold_steps >= 3:
                    self.lift_achieved = True
            else:
                self.lift_hold_steps = 0

    def step(self, obs: dict, t: float) -> list:
        q_raw = np.asarray(obs["q"], dtype=float)
        q_rad_raw = np.asarray(obs["q_rad"], dtype=float)
        qd_raw = np.asarray(obs["qd"], dtype=float)
        ee = np.asarray(obs["ee"], dtype=float)
        peg = np.asarray(obs["peg"], dtype=float)
        socket = np.asarray(obs["socket"], dtype=float)
        peg_quat = obs["peg_quat"]
        socket_quat = obs["socket_quat"]
        peg_vel = np.asarray(obs["peg_vel"], dtype=float)
        peg_contacts = obs["peg_contacts"]
        socket_contacts = obs["socket_contacts"]

        c0 = int(peg_contacts[0])
        c1 = int(peg_contacts[1])
        c2 = int(peg_contacts[2])
        peg_any_contact = (c0 + c1 + c2) > 0
        sock_any_contact = (int(socket_contacts[0]) + int(socket_contacts[1]) + int(socket_contacts[2])) > 0

        if not self.initialized:
            self.initialized = True
            self.q_filt = q_raw.copy()
            self.q_rad_filt = q_rad_raw.copy()
            self.qd_filt = qd_raw.copy()
            self.cmd_rad = q_rad_raw.copy()
            self.last_t = t
            self._plan_grasp_yaw(peg, socket, peg_quat, socket_quat)
            dt = 0.02
        else:
            dt = max(0.005, min(0.05, t - self.last_t))
            self.last_t = t
            self.q_filt = 0.55 * self.q_filt + 0.45 * q_raw
            self.q_rad_filt = 0.55 * self.q_rad_filt + 0.45 * q_rad_raw
            self.qd_filt = 0.50 * self.qd_filt + 0.50 * qd_raw

        self.state_t += dt
        self._update_lift_flag(peg, socket, c0, c1)

        # Live orientations
        yaw_peg = quat_yaw(peg_quat)
        yaw_sock = quat_yaw(socket_quat)
        z_peg = quat_z_axis(peg_quat)
        tilt_cos = float(z_peg[2])
        yaw_g_meas = float(self.q_rad_filt[4] - ROLL_OFFSET - self.q_rad_filt[0])
        pitch_meas = float(self.q_rad_filt[1] + self.q_rad_filt[2] + self.q_rad_filt[3])

        # Default control mode variables
        use_peg_servo = False
        p_des = ee.copy()
        yaw_g_des = self.yaw_g_grasp
        pitch_des = math.pi / 2.0
        q5_target_norm = self.q5_open_norm
        precision_mode = False
        freeze_xy_int = False
        use_peg_pitch_servo = False
        use_peg_yaw_servo = False
        direct_hold_rad = None

        # ---------------- STATE MACHINE ----------------

        if self.state == "APPROACH_PEG":
            q5_target_norm = self.q5_open_norm
            off = ee_offset_for_peg_center(q5_norm_to_rad(self.q5_open_norm)) + self.extra_jaw_off
            p_des = np.array([
                peg[0] - off * self.u_jaw_grasp[0],
                peg[1] - off * self.u_jaw_grasp[1],
                0.076,
            ], dtype=float)
            yaw_g_des = self.yaw_g_grasp
            xy_err = math.hypot(ee[0] - p_des[0], ee[1] - p_des[1])
            z_err = abs(ee[2] - p_des[2])
            yaw_err = abs(wrap_pi(yaw_g_meas - yaw_g_des))
            if ((xy_err < 0.004 and z_err < 0.006 and yaw_err < 0.045 and abs(self.q_filt[5] - self.q5_open_norm) < 5.0)
                    or (self.state_t > 2.2 and xy_err < 0.008 and z_err < 0.010 and abs(self.q_filt[5] - self.q5_open_norm) < 8.0)):
                self.descend_z = max(ee[2], 0.072)
                self._transition("DESCEND_PEG")

        elif self.state == "DESCEND_PEG":
            precision_mode = True
            q5_target_norm = self.q5_open_norm
            self.descend_z = max(self.z_grasp, self.descend_z - 0.068 * dt)

            # Guard against grazing peg while still descending from above
            if self.descend_z > 0.044:
                if c0 > 0 and c1 == 0:
                    self.extra_jaw_off = min(0.012, self.extra_jaw_off + 0.020 * dt)
                elif c1 > 0 and c0 == 0:
                    self.q5_open_norm = min(72.0, self.q5_open_norm + 24.0 * dt)
                    self.extra_jaw_off = max(-0.012, self.extra_jaw_off - 0.020 * dt)

            off = ee_offset_for_peg_center(q5_norm_to_rad(self.q5_open_norm)) + self.extra_jaw_off
            p_des = np.array([
                peg[0] - off * self.u_jaw_grasp[0],
                peg[1] - off * self.u_jaw_grasp[1],
                self.descend_z,
            ], dtype=float)
            yaw_g_des = self.yaw_g_grasp

            xy_err = math.hypot(ee[0] - p_des[0], ee[1] - p_des[1])
            if (ee[2] <= self.z_grasp + 0.003 and self.descend_z <= self.z_grasp + 1e-4 and xy_err < 0.005) or self.state_t > 2.0:
                self.grasp_ee_xy = ee[:2].copy()
                self.grasp_q5_rad = q5_norm_to_rad(float(self.q_filt[5]))
                self.grasp_peg_xy_start = peg[:2].copy()
                self.grasp_prev_c0 = 0
                self._transition("GRASP_CLOSE")

        elif self.state == "GRASP_CLOSE":
            precision_mode = True
            yaw_g_des = self.yaw_g_grasp

            if c0 > 0 and c1 > 0:
                self.q5_contact_norm = float(self.q_filt[5])
                self.squeeze_level = 0.0
                self._transition("GRASP_SQUEEZE")
            else:
                v_gap = 0.036 if (c0 == 0 and c1 == 0) else 0.026
                dgap = v_gap * dt
                cos_q5 = max(0.35, math.cos(self.grasp_q5_rad))
                dq5_rad = dgap / (L_JAW * cos_q5)

                if c0 == 0 and c1 == 0:
                    # Symmetric live-centered approach onto peg[:2]
                    self.grasp_q5_rad = max(Q5_CLOSED, self.grasp_q5_rad - dq5_rad)
                    off_cur = ee_offset_for_peg_center(self.grasp_q5_rad)
                    target_xy = peg[:2] - off_cur * self.u_jaw_grasp[:2]
                    diff_xy = target_xy - self.grasp_ee_xy
                    dist_xy = float(np.linalg.norm(diff_xy))
                    max_xy_step = 0.045 * dt
                    if dist_xy > max_xy_step and dist_xy > 1e-9:
                        self.grasp_ee_xy = self.grasp_ee_xy + diff_xy * (max_xy_step / dist_xy)
                    else:
                        self.grasp_ee_xy = target_xy
                elif c0 > 0 and c1 == 0:
                    # Fixed jaw touching: immediately stop fixed jaw from pushing, close moving jaw
                    if self.grasp_prev_c0 == 0:
                        self.grasp_ee_xy = ee[:2].copy()
                    self.grasp_q5_rad = max(Q5_CLOSED, self.grasp_q5_rad - dq5_rad)
                elif c1 > 0 and c0 == 0:
                    # Moving jaw touching: shift fixed jaw inward while closing moving jaw
                    # so moving jaw stays stationary in world space
                    self.grasp_q5_rad = max(Q5_CLOSED, self.grasp_q5_rad - dq5_rad)
                    self.grasp_ee_xy = self.grasp_ee_xy + (0.90 * dgap) * self.u_jaw_grasp[:2]

                self.grasp_prev_c0 = c0

                # Miss or timeout recovery
                if self.grasp_q5_rad <= Q5_CLOSED + 0.015 or self.state_t > 2.6:
                    if c0 > 0 and c1 > 0:
                        self.q5_contact_norm = float(self.q_filt[5])
                        self.squeeze_level = 0.0
                        self._transition("GRASP_SQUEEZE")
                    else:
                        self.total_retries += 1
                        self.recover_z_des = max(ee[2], 0.045)
                        self.recover_xy = ee[:2].copy()
                        self._transition("RECOVER_UP")

            p_des = np.array([self.grasp_ee_xy[0], self.grasp_ee_xy[1], self.z_grasp], dtype=float)
            q5_target_norm = max(0.0, q5_rad_to_norm(self.grasp_q5_rad))

        elif self.state == "GRASP_SQUEEZE":
            precision_mode = True
            self.squeeze_level = min(12.5, self.squeeze_level + 50.0 * dt)
            q5_target_norm = max(0.0, float(self.q_filt[5]) - self.squeeze_level)
            p_des = np.array([self.grasp_ee_xy[0], self.grasp_ee_xy[1], self.z_grasp], dtype=float)
            yaw_g_des = self.yaw_g_grasp

            if self.state_t >= 0.28:
                if c0 > 0 and c1 > 0:
                    self.d_ee_peg_filt = (ee - peg).copy()
                    self.lift_z_des = float(peg[2])
                    self.lift_xy = peg[:2].copy()
                    self.drop_timer = 0.0
                    self._transition("LIFT_PEG")
                else:
                    self.total_retries += 1
                    self.recover_z_des = max(ee[2], 0.045)
                    self.recover_xy = ee[:2].copy()
                    self._transition("RECOVER_UP")

        elif self.state == "LIFT_PEG":
            use_peg_servo = True
            use_peg_pitch_servo = True
            q5_target_norm = max(0.0, float(self.q_filt[5]) - 12.5)
            z_cap = 0.064 if (not self.lift_achieved and self.state_t > 1.3) else 0.059
            self.lift_z_des = min(z_cap, self.lift_z_des + 0.070 * dt)
            p_des = np.array([self.lift_xy[0], self.lift_xy[1], self.lift_z_des], dtype=float)
            yaw_g_des = self.yaw_g_grasp

            # Drop detection
            if not (c0 > 0 and c1 > 0):
                self.drop_timer += dt
                if self.drop_timer > 0.25 and peg[2] < 0.036:
                    self.total_retries += 1
                    self.recover_z_des = max(ee[2], 0.060)
                    self.recover_xy = ee[:2].copy()
                    self._transition("RECOVER_UP")
            else:
                self.drop_timer = 0.0

            if self.lift_achieved and peg[2] >= 0.054:
                self.carry_r_start = math.hypot(float(peg[0]) - SH_X, float(peg[1]))
                self.carry_a_start = math.atan2(float(peg[1]), float(peg[0]) - SH_X)
                self.carry_yaw_start = self.yaw_g_grasp
                self.carry_s = 0.0
                self.yaw_int = 0.0
                self._transition("CARRY_TO_SOCKET")
            elif self.state_t > 2.6:
                if not self.lift_achieved or peg[2] < 0.044:
                    self.total_retries += 1
                    self.recover_z_des = max(ee[2], 0.070)
                    self.recover_xy = ee[:2].copy()
                    self._transition("RECOVER_UP")
                else:
                    self.carry_r_start = math.hypot(float(peg[0]) - SH_X, float(peg[1]))
                    self.carry_a_start = math.atan2(float(peg[1]), float(peg[0]) - SH_X)
                    self.carry_yaw_start = self.yaw_g_grasp
                    self.carry_s = 0.0
                    self.yaw_int = 0.0
                    self._transition("CARRY_TO_SOCKET")

        elif self.state == "CARRY_TO_SOCKET":
            use_peg_servo = True
            use_peg_pitch_servo = True
            q5_target_norm = max(0.0, float(self.q_filt[5]) - 12.5)

            r_sock = math.hypot(float(socket[0]) - SH_X, float(socket[1]))
            a_sock = math.atan2(float(socket[1]), float(socket[0]) - SH_X)
            arc_len = max(0.04, abs(a_sock - self.carry_a_start) * 0.5 * (self.carry_r_start + r_sock)
                          + abs(r_sock - self.carry_r_start))
            v_carry = 0.14  # m/s smooth polar transit
            self.carry_s = min(1.0, self.carry_s + (v_carry / arc_len) * dt)

            r_cur = (1.0 - self.carry_s) * self.carry_r_start + self.carry_s * r_sock
            a_cur = (1.0 - self.carry_s) * self.carry_a_start + self.carry_s * a_sock
            p_des = np.array([
                SH_X + r_cur * math.cos(a_cur),
                r_cur * math.sin(a_cur),
                0.059,
            ], dtype=float)
            yaw_g_des = (1.0 - self.carry_s) * self.carry_yaw_start + self.carry_s * self.yaw_g_insert
            if self.carry_s > 0.65:
                use_peg_yaw_servo = True

            # Drop detection
            if not (c0 > 0 and c1 > 0) and peg[2] < 0.036:
                self.drop_timer += dt
                if self.drop_timer > 0.25:
                    self.total_retries += 1
                    self.recover_z_des = max(ee[2], 0.070)
                    self.recover_xy = ee[:2].copy()
                    self._transition("RECOVER_UP")
            else:
                self.drop_timer = 0.0

            xy_err = math.hypot(peg[0] - socket[0], peg[1] - socket[1])
            if (self.carry_s >= 1.0 and xy_err < 0.014 and abs(peg[2] - 0.059) < 0.014) or (self.carry_s >= 1.0 and self.state_t > 3.5):
                self.align_ok_steps = 0
                self.insert_nudge = np.zeros(2, dtype=float)
                self._transition("ALIGN_OVER_SOCKET")

        elif self.state == "ALIGN_OVER_SOCKET":
            use_peg_servo = True
            use_peg_pitch_servo = True
            use_peg_yaw_servo = True
            precision_mode = True
            q5_target_norm = max(0.0, float(self.q_filt[5]) - 12.5)

            # Compensate tiny peg tilt so the bottom face enters the hole dead-center
            tilt_comp_xy = np.clip(0.025 * z_peg[:2], -0.004, 0.004)
            p_des = np.array([
                socket[0] + tilt_comp_xy[0] + self.insert_nudge[0],
                socket[1] + tilt_comp_xy[1] + self.insert_nudge[1],
                0.049,
            ], dtype=float)
            yaw_g_des = self.yaw_g_insert

            xy_err = math.hypot(peg[0] - p_des[0], peg[1] - p_des[1])
            z_err = abs(peg[2] - p_des[2])
            yaw_err = abs(wrap_90(yaw_sock - yaw_peg))
            speed = float(np.linalg.norm(peg_vel))

            # Tighten first; slightly relax after 1.5 s so sensor noise never deadlocks
            xy_tol = 0.0008 if self.state_t < 1.5 else 0.0014
            yaw_tol = 0.022 if self.state_t < 1.5 else 0.040
            spd_tol = 0.015 if self.state_t < 1.5 else 0.030

            if xy_err < xy_tol and z_err < 0.0035 and yaw_err < yaw_tol and speed < spd_tol:
                self.align_ok_steps += 1
            else:
                self.align_ok_steps = 0

            if self.align_ok_steps >= 4 or self.state_t > 2.3:
                self.insert_z_des = float(peg[2])
                self.insert_best_z = float(peg[2])
                self.insert_stall_t = 0.0
                self.seated_steps = 0
                self._transition("INSERT_PEG")

        elif self.state == "INSERT_PEG":
            use_peg_servo = True
            use_peg_pitch_servo = True
            use_peg_yaw_servo = True
            precision_mode = True
            q5_target_norm = max(0.0, float(self.q_filt[5]) - 12.5)

            in_hole = (peg[2] < 0.041)
            if in_hole:
                # Inside smooth socket hole: avoid XY integrator windup against walls
                freeze_xy_int = True
                # Slowly bleed nudge back to zero once inside hole
                self.insert_nudge *= 0.92

            # Smooth compliant vertical descent
            self.insert_z_des = max(0.0245, self.insert_z_des - 0.028 * dt)
            self.insert_z_des = max(self.insert_z_des, float(peg[2]) - 0.0055)

            alpha_comp = float(np.clip((peg[2] - 0.032) / 0.011, 0.0, 1.0))
            tilt_comp_xy = alpha_comp * np.clip(0.025 * z_peg[:2], -0.004, 0.004)
            p_des = np.array([
                socket[0] + tilt_comp_xy[0] + self.insert_nudge[0],
                socket[1] + tilt_comp_xy[1] + self.insert_nudge[1],
                self.insert_z_des,
            ], dtype=float)
            yaw_g_des = self.yaw_g_insert

            # Progress tracking for rim-hangup detection
            if peg[2] < self.insert_best_z - 0.0008:
                self.insert_best_z = float(peg[2])
                self.insert_stall_t = 0.0
            else:
                self.insert_stall_t += dt

            xy_sock_err = math.hypot(peg[0] - socket[0], peg[1] - socket[1])

            # Check if seated cleanly on the table inside the hole
            if peg[2] <= 0.0265 and xy_sock_err < 0.0028 and tilt_cos > 0.985:
                self.seated_steps += 1
            else:
                self.seated_steps = 0

            # Also release if almost seated and jaws touch socket rim (gravity finishes last 2-3 mm)
            almost_seated_contact = (sock_any_contact and peg[2] <= 0.0295 and xy_sock_err < 0.0028 and tilt_cos > 0.985)
            settled_low = (peg[2] <= 0.0272 and xy_sock_err < 0.0028 and tilt_cos > 0.985 and self.insert_stall_t > 0.35)
            dropped_seated = ((c0 == 0 or c1 == 0) and peg[2] <= 0.0275 and xy_sock_err < 0.0028 and tilt_cos > 0.985)

            if self.seated_steps >= 3 or almost_seated_contact or settled_low or dropped_seated:
                self.release_ee = ee.copy()
                self.release_yaw_g = yaw_g_meas
                self.release_q5_start = float(self.q_filt[5])
                self.release_q5_des = float(self.q_filt[5])
                self.release_peel = 0.0
                self._transition("RELEASE_OPEN")
            elif (not in_hole) and self.insert_stall_t > 0.48 and self.insert_retry < 8 and t < 16.5:
                # Caught on top rim of socket! Lift slightly and re-align with tiny spiral nudge
                self.insert_retry += 1
                ang = (self.insert_retry - 1) * (math.pi / 3.0)
                if self.insert_retry <= 3:
                    rad = 0.0006
                elif self.insert_retry <= 6:
                    rad = 0.0010
                else:
                    rad = 0.0014
                self.insert_nudge = np.array([rad * math.cos(ang), rad * math.sin(ang)], dtype=float)
                self.align_ok_steps = 0
                self._transition("ALIGN_OVER_SOCKET")
            elif in_hole and self.insert_stall_t > 0.75 and peg[2] <= 0.032 and xy_sock_err < 0.003:
                # Partially inside hole and stuck on friction; release gently so gravity seats it
                self.release_ee = ee.copy()
                self.release_yaw_g = yaw_g_meas
                self.release_q5_start = float(self.q_filt[5])
                self.release_q5_des = float(self.q_filt[5])
                self.release_peel = 0.0
                self._transition("RELEASE_OPEN")

        elif self.state == "RELEASE_OPEN":
            precision_mode = True
            self.release_q5_des = min(54.0, self.release_q5_des + 42.0 * dt)
            q5_target_norm = self.release_q5_des
            yaw_g_des = self.release_yaw_g

            # Peel fixed jaw gently in -u_jaw ONLY after moving jaw has released (c1 == 0)
            u_jaw_rel = np.array([math.cos(self.release_yaw_g), math.sin(self.release_yaw_g), 0.0], dtype=float)
            if c0 > 0 and c1 == 0 and self.release_peel < 0.0045:
                self.release_peel = min(0.0045, self.release_peel + 0.014 * dt)
            p_des = self.release_ee - self.release_peel * u_jaw_rel

            if ((not peg_any_contact) and (not sock_any_contact) and self.q_filt[5] >= self.release_q5_start + 14.0) or self.state_t > 0.90:
                self.retract_z_des = float(ee[2])
                self.release_ee = ee.copy()
                self._transition("RETRACT_UP")

        elif self.state == "RETRACT_UP":
            q5_target_norm = 54.0
            self.retract_z_des = min(0.095, self.retract_z_des + 0.075 * dt)
            p_des = np.array([self.release_ee[0], self.release_ee[1], self.retract_z_des], dtype=float)
            yaw_g_des = self.release_yaw_g

            if (ee[2] >= 0.088 and (not peg_any_contact) and (not sock_any_contact)) or self.state_t > 1.5:
                self.hold_cmd_rad = self.cmd_rad.copy()
                self._transition("DONE_HOLD")

        elif self.state == "DONE_HOLD":
            direct_hold_rad = self.hold_cmd_rad.copy()
            # Check after settling if the peg somehow failed to seat and we still have time to fix it
            xy_sock_err = math.hypot(peg[0] - socket[0], peg[1] - socket[1])
            seated_ok = (abs(peg[2] - 0.025) < 0.003 and xy_sock_err < 0.003 and tilt_cos > 0.98)
            if (not seated_ok) and self.state_t > 0.85 and tilt_cos > 0.92 and t < 13.5 and self.total_retries < 2:
                self.total_retries += 1
                self.extra_jaw_off = 0.0
                self.q5_open_norm = 54.0
                self.p_int[:] = 0.0
                self.pitch_int = 0.0
                self.yaw_int = 0.0
                self._plan_grasp_yaw(peg, socket, peg_quat, socket_quat)
                self._transition("APPROACH_PEG")

        elif self.state == "RECOVER_UP":
            q5_target_norm = 54.0
            self.recover_z_des = min(0.084, self.recover_z_des + 0.075 * dt)
            p_des = np.array([self.recover_xy[0], self.recover_xy[1], self.recover_z_des], dtype=float)
            yaw_g_des = self.yaw_g_grasp
            if ee[2] >= 0.078 or self.state_t > 1.2:
                self.extra_jaw_off = 0.0
                self.q5_open_norm = 56.0
                self.p_int[:] = 0.0
                self.pitch_int = 0.0
                self.yaw_int = 0.0
                self._plan_grasp_yaw(peg, socket, peg_quat, socket_quat)
                self._transition("APPROACH_PEG")

        # ---------------- TASK-SPACE CLOSED-LOOP CONTROL -> IK ----------------

        if direct_hold_rad is not None:
            target_rad = direct_hold_rad
        else:
            # Update peg-to-ee rigid offset estimate while holding the peg
            if use_peg_servo and (c0 > 0 and c1 > 0):
                self.d_ee_peg_filt = 0.70 * self.d_ee_peg_filt + 0.30 * (ee - peg)

            # Position error (in peg frame while holding, in ee frame otherwise)
            if use_peg_servo:
                e_pos = p_des - peg
                base_ee_target = p_des + self.d_ee_peg_filt
            else:
                e_pos = p_des - ee
                base_ee_target = p_des

            # Position PI feedback (eliminates gravity droop & actuator gain error)
            kp_pos = 0.35 if precision_mode else 0.25
            ki_xy = 1.0 if freeze_xy_int else (3.8 if precision_mode else 2.5)
            ki_z = 3.8 if precision_mode else 2.8

            # Anti-windup: only integrate when close enough to avoid saturation during long transits
            if np.linalg.norm(e_pos) < 0.035:
                self.p_int[0] = float(np.clip(self.p_int[0] + ki_xy * e_pos[0] * dt, -0.028, 0.028))
                self.p_int[1] = float(np.clip(self.p_int[1] + ki_xy * e_pos[1] * dt, -0.028, 0.028))
                self.p_int[2] = float(np.clip(self.p_int[2] + ki_z * e_pos[2] * dt, -0.032, 0.032))
            else:
                self.p_int *= 0.98

            p_ee_ik = base_ee_target + kp_pos * e_pos + self.p_int

            # Pitch verticality PI feedback
            if use_peg_pitch_servo and (c0 > 0 and c1 > 0):
                q0_cur = float(self.q_rad_filt[0])
                u_fwd = np.array([math.cos(q0_cur), -math.sin(q0_cur), 0.0], dtype=float)
                pitch_err = -math.atan2(float(np.dot(z_peg, u_fwd)), max(0.15, float(z_peg[2])))
            else:
                pitch_err = (math.pi / 2.0) - pitch_meas

            self.pitch_int = float(np.clip(self.pitch_int + 2.5 * pitch_err * dt, -0.22, 0.22))
            pitch_ik = (math.pi / 2.0) + 0.35 * pitch_err + self.pitch_int

            # Yaw PI feedback (live peg_quat -> socket_quat mod 90 deg)
            if use_peg_yaw_servo and (c0 > 0 and c1 > 0):
                err_yaw = wrap_90(yaw_sock - yaw_peg)
                self.yaw_int = float(np.clip(self.yaw_int + 3.5 * err_yaw * dt, -0.55, 0.55))
                yaw_ik = yaw_g_des + 0.50 * err_yaw + self.yaw_int
            else:
                yaw_ik = yaw_g_des

            q5_arm_rad = ik(p_ee_ik, yaw_ik, pitch_ik, q_seed=self.cmd_rad[:5])
            target_rad = np.empty(6, dtype=float)
            target_rad[:5] = q5_arm_rad
            target_rad[5] = q5_norm_to_rad(float(np.clip(q5_target_norm, 0.0, 100.0)))

        # ---------------- SAFETY SLEW-RATE & ENVELOPE GUARD ----------------

        if precision_mode:
            max_vel = np.array([1.4, 1.4, 1.4, 1.6, 1.8, 1.8], dtype=float)
        else:
            max_vel = np.array([2.3, 2.1, 2.1, 2.3, 2.5, 2.2], dtype=float)

        max_step = max_vel * dt
        delta = np.clip(target_rad - self.cmd_rad, -max_step, max_step)
        next_cmd_rad = self.cmd_rad + delta

        # Dynamic velocity brake if any measured joint speed approaches 5.0 rad/s safety limit
        for i in range(6):
            spd = max(abs(float(qd_raw[i])), abs(float(self.qd_filt[i])))
            if spd > 3.2:
                # Brake strongly toward current measured position
                alpha = min(0.85, (spd - 3.2) / 1.5)
                next_cmd_rad[i] = (1.0 - alpha) * next_cmd_rad[i] + alpha * float(self.q_rad_filt[i])

        next_cmd_rad = np.clip(next_cmd_rad, Q_LO, Q_HI)
        cmd_norm = rad_to_norm(next_cmd_rad)

        # Enforce safety.toml 15-unit proximity to measured obs['q'] with safety margin
        cmd_norm = np.clip(cmd_norm, q_raw - 13.5, q_raw + 13.5)
        cmd_norm[:5] = np.clip(cmd_norm[:5], -100.0, 100.0)
        cmd_norm[5] = float(np.clip(cmd_norm[5], 0.0, 100.0))

        self.cmd_rad = norm_to_rad(cmd_norm)
        return [float(x) for x in cmd_norm]


_CONTROLLER = SO101InsertController()


def reset(seed: int) -> None:
    _CONTROLLER.reset(seed)


def control(obs: dict, t: float) -> list[float]:
    return _CONTROLLER.step(obs, t)
