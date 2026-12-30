"""Pick-and-place controller for the simulated SO-101 arm (so101_pick_place)."""

import math
import numpy as np


def _rx(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]], dtype=float)


def _ry(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]], dtype=float)


def _rz(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=float)


def _rpy(r: float, p: float, y: float) -> np.ndarray:
    return _rz(y) @ _ry(p) @ _rx(r)


def _wrap_pi(a: float) -> float:
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def _quat_yaw(quat: np.ndarray) -> float:
    """Extract yaw angle around world +Z from quaternion [w, x, y, z]."""
    w, x, y, z = float(quat[0]), float(quat[1]), float(quat[2]), float(quat[3])
    return math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))


# Nominal kinematic constants from MuJoCo Menagerie robotstudio_so101 (so101_new_calib.xml)
_SHOULDER_XY = np.array([0.0388353, 0.0], dtype=float)
_JOINTS = (
    (np.array([0.0388353, 0.0, 0.0624], dtype=float), _rpy(math.pi, 0.0, -math.pi)),
    (np.array([-0.0303992, -0.0182778, -0.0542], dtype=float), _rpy(-math.pi / 2.0, -math.pi / 2.0, 0.0)),
    (np.array([-0.11257, -0.028, 0.0], dtype=float), _rpy(0.0, 0.0, math.pi / 2.0)),
    (np.array([-0.1349, 0.0052, 0.0], dtype=float), _rpy(0.0, 0.0, -math.pi / 2.0)),
    (np.array([0.0, -0.0611, 0.0181], dtype=float), _rpy(math.pi / 2.0, 0.0486795, math.pi)),
)
_EE_LOCAL_NOMINAL = np.array([-0.0079, -0.000218121, -0.0981274], dtype=float)

# Nominal MJCF joint ranges [lo, hi] in radians (auto-calibrated online from q and q_rad)
_NOMINAL_LO = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385, -0.174533], dtype=float)
_NOMINAL_HI = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121, 1.74533], dtype=float)
_NORM_LO = np.array([-100.0, -100.0, -100.0, -100.0, -100.0, 0.0], dtype=float)
_NORM_HI = np.array([100.0, 100.0, 100.0, 100.0, 100.0, 100.0], dtype=float)


class _PickPlaceController:
    def __init__(self) -> None:
        self.reset(0)

    def reset(self, seed: int) -> None:
        self.seed = seed
        self.initialized = False
        self.last_t = 0.0

        # Online q_norm <-> q_rad linear calibration: q_rad = slope * q_norm + intercept
        self.q_lo = _NOMINAL_LO.copy()
        self.q_hi = _NOMINAL_HI.copy()
        self.slope = (self.q_hi - self.q_lo) / (_NORM_HI - _NORM_LO)
        self.intercept = self.q_lo - self.slope * _NORM_LO
        self.seen_min_n = np.full(6, np.inf, dtype=float)
        self.seen_max_n = np.full(6, -np.inf, dtype=float)
        self.seen_min_r = np.zeros(6, dtype=float)
        self.seen_max_r = np.zeros(6, dtype=float)

        # Online local EE offset residual (handles small FK discrepancies cleanly)
        self.ee_local = _EE_LOCAL_NOMINAL.copy()

        # Joint-space smooth reference & gravity-compensation integrator
        self.q_ref = np.zeros(5, dtype=float)
        self.q_int = np.zeros(5, dtype=float)
        self.q_ik_prev = np.zeros(5, dtype=float)
        self.g_cmd = 50.0

        # State machine
        self.state = "HOVER_CUBE"
        self.state_enter_t = 0.0
        self.ever_lifted = False
        self.retries = 0

        # Grasp / place geometry state
        self.d_grasp = 0.0185  # Offset of fixed jaw (ee) in -u_jaw from cube centre
        self.z_hover = 0.058
        self.z_grasp = 0.011
        self.z_lift = 0.062
        self.g_open = 60.0
        self.g_release = 70.0
        self.g_squeeze_delta = 6.5  # Norm units below measured q[5] (safe < 15, strong ~25N grip)

        self.grasp_xy = np.zeros(2, dtype=float)
        self.grasp_yaw = 0.0
        self.grasp_u_jaw = np.array([1.0, 0.0, 0.0], dtype=float)
        self.z_cur_target = self.z_hover
        self.bump_steps = 0
        self.both_contact_steps = 0
        self.settle_steps = 0

        # Measured cube offset relative to ee during carry
        self.cube_in_gripper = np.array([0.015, 0.0, 0.002], dtype=float)
        self.cube_offset_samples = 0

        # Carry arc interpolation state
        self.carry_start_r = 0.20
        self.carry_start_phi = 0.0
        self.carry_start_z = self.z_lift
        self.carry_start_yaw = 0.0
        self.carry_dur = 1.0

        # Place / retreat state
        self.place_ee_xy = np.zeros(2, dtype=float)
        self.place_yaw = 0.0
        self.place_u_jaw = np.array([1.0, 0.0, 0.0], dtype=float)
        self.retreat_start_ee = np.zeros(3, dtype=float)
        self.clear_contact_steps = 0

    # --- Joint normalization helpers ---

    def _update_joint_calib(self, q_norm: np.ndarray, q_rad: np.ndarray) -> None:
        for i in range(6):
            qn, qr = float(q_norm[i]), float(q_rad[i])
            if qn < self.seen_min_n[i]:
                self.seen_min_n[i] = qn
                self.seen_min_r[i] = qr
            if qn > self.seen_max_n[i]:
                self.seen_max_n[i] = qn
                self.seen_max_r[i] = qr
            span = self.seen_max_n[i] - self.seen_min_n[i]
            if span > 0.8:
                s = (self.seen_max_r[i] - self.seen_min_r[i]) / span
                if 0.005 < s < 0.06:
                    self.slope[i] = s
                    self.intercept[i] = self.seen_min_r[i] - s * self.seen_min_n[i]
                    self.q_lo[i] = self.slope[i] * _NORM_LO[i] + self.intercept[i]
                    self.q_hi[i] = self.slope[i] * _NORM_HI[i] + self.intercept[i]

    def _rad_to_norm(self, q_rad_5: np.ndarray) -> np.ndarray:
        return (q_rad_5 - self.intercept[:5]) / self.slope[:5]

    # --- Forward kinematics & analytical Jacobian ---

    def _fk(self, q5: np.ndarray, ee_local: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
        loc = self.ee_local if ee_local is None else ee_local
        R = np.eye(3, dtype=float)
        p = np.zeros(3, dtype=float)
        for i in range(5):
            pos, R0 = _JOINTS[i]
            p = p + R @ pos
            c, s = math.cos(float(q5[i])), math.sin(float(q5[i]))
            Rzq = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=float)
            R = R @ R0 @ Rzq
        return p + R @ loc, R

    def _fk_and_jac(self, q5: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        R = np.eye(3, dtype=float)
        p = np.zeros(3, dtype=float)
        origins = [None] * 5
        axes = [None] * 5
        for i in range(5):
            pos, R0 = _JOINTS[i]
            p = p + R @ pos
            R = R @ R0
            origins[i] = p.copy()
            axes[i] = R[:, 2].copy()
            c, s = math.cos(float(q5[i])), math.sin(float(q5[i]))
            Rzq = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=float)
            R = R @ Rzq
        ee = p + R @ self.ee_local
        Jp = np.zeros((3, 5), dtype=float)
        Jw = np.zeros((3, 5), dtype=float)
        for i in range(5):
            ax = axes[i]
            Jp[:, i] = np.cross(ax, ee - origins[i])
            Jw[:, i] = ax
        return ee, R, Jp, Jw

    def _solve_ik_once(
        self,
        p_des: np.ndarray,
        jaw_yaw_des: float,
        q_init: np.ndarray,
        n_iter: int = 22,
    ) -> tuple[np.ndarray, float]:
        margin = 0.025
        lo = self.q_lo[:5] + margin
        hi = self.q_hi[:5] - margin
        q = np.clip(q_init.astype(float).copy(), lo, hi)

        w_pos = 1.0
        w_tilt = 0.008
        w_yaw = 0.035
        damp = 1.5e-4
        ez = np.array([0.0, 0.0, 1.0], dtype=float)

        for _ in range(n_iter):
            ee, R, Jp, Jw = self._fk_and_jac(q)
            e_pos = p_des - ee
            zg = R[:, 2]
            e_tilt = np.cross(zg, ez)
            xg = R[:, 0]
            yaw_cur = math.atan2(float(xg[1]), float(xg[0]))
            e_yaw = _wrap_pi(jaw_yaw_des - yaw_cur)

            if np.linalg.norm(e_pos) < 5e-5 and np.linalg.norm(e_tilt[:2]) < 1e-3 and abs(e_yaw) < 1e-3:
                break

            r = np.array(
                [
                    w_pos * e_pos[0],
                    w_pos * e_pos[1],
                    w_pos * e_pos[2],
                    w_tilt * e_tilt[0],
                    w_tilt * e_tilt[1],
                    w_yaw * e_yaw,
                ],
                dtype=float,
            )
            J = np.empty((6, 5), dtype=float)
            J[0:3, :] = w_pos * Jp
            J[3:5, :] = w_tilt * Jw[0:2, :]
            J[5, :] = w_yaw * Jw[2, :]

            A = J.T @ J
            A[0, 0] += damp
            A[1, 1] += damp
            A[2, 2] += damp
            A[3, 3] += damp
            A[4, 4] += damp
            b = J.T @ r
            try:
                dq = np.linalg.solve(A, b)
            except np.linalg.LinAlgError:
                break

            max_dq = float(np.max(np.abs(dq)))
            if max_dq > 0.35:
                dq *= 0.35 / max_dq
            q = np.clip(q + dq, lo, hi)

        ee, R = self._fk(q)
        pos_err = float(np.linalg.norm(p_des - ee))
        return q, pos_err

    def _solve_ik(self, p_des: np.ndarray, jaw_yaw_des: float, q_warm: np.ndarray) -> np.ndarray:
        q_best, err_best = self._solve_ik_once(p_des, jaw_yaw_des, q_warm, n_iter=16)
        if err_best > 0.004:
            phi = math.atan2(float(p_des[1] - _SHOULDER_XY[1]), float(p_des[0] - _SHOULDER_XY[0]))
            q0 = float(np.clip(-phi, self.q_lo[0] + 0.03, self.q_hi[0] - 0.03))
            q4 = float(np.clip(_wrap_pi(jaw_yaw_des + q0 + 0.0486795), self.q_lo[4] + 0.03, self.q_hi[4] - 0.03))
            seed = np.array([q0, 0.55, -0.60, 1.55, q4], dtype=float)
            q_alt, err_alt = self._solve_ik_once(p_des, jaw_yaw_des, seed, n_iter=25)
            if err_alt < err_best:
                q_best = q_alt
        return q_best

    # --- Geometry helpers ---

    def _best_cube_jaw_yaw(self, cube_xy: np.ndarray, cube_quat: np.ndarray) -> float:
        """Choose cube face normal closest to radial outward ray (keeps |q4| <= pi/4 and maximizes reach)."""
        phi_rad = math.atan2(float(cube_xy[1] - _SHOULDER_XY[1]), float(cube_xy[0] - _SHOULDER_XY[0]))
        psi = _quat_yaw(cube_quat)
        k = round(_wrap_pi(phi_rad - psi) / (math.pi / 2.0))
        return _wrap_pi(psi + k * (math.pi / 2.0))

    def _radial_yaw(self, xy: np.ndarray) -> float:
        return math.atan2(float(xy[1] - _SHOULDER_XY[1]), float(xy[0] - _SHOULDER_XY[0]))

    def _set_state(self, new_state: str, t: float) -> None:
        self.state = new_state
        self.state_enter_t = t
        self.bump_steps = 0
        self.both_contact_steps = 0
        self.settle_steps = 0
        self.clear_contact_steps = 0

    def _begin_retry(self, t: float) -> None:
        self.retries += 1
        self.z_cur_target = self.z_hover
        self._set_state("HOVER_CUBE", t)

    # --- Main control loop ---

    def control(self, obs: dict, t: float) -> list[float]:
        q_norm = np.asarray(obs["q"], dtype=float)
        q_rad = np.asarray(obs["q_rad"], dtype=float)
        qd = np.asarray(obs["qd"], dtype=float)
        ee = np.asarray(obs["ee"], dtype=float)
        cube = np.asarray(obs["cube"], dtype=float)
        cube_quat = np.asarray(obs["cube_quat"], dtype=float)
        cube_vel = np.asarray(obs["cube_vel"], dtype=float)
        contacts = np.asarray(obs["cube_contacts"], dtype=float)
        goal = np.asarray(obs["goal"], dtype=float)

        if not self.initialized:
            self.initialized = True
            self.last_t = t
            self.q_ref = q_rad[:5].copy()
            self.q_ik_prev = q_rad[:5].copy()
            self.g_cmd = float(q_norm[5])
            # Initialize local EE residual if nominal FK differs slightly
            p_nom, R_nom = self._fk(q_rad[:5], _EE_LOCAL_NOMINAL)
            err_loc = R_nom.T @ (ee - p_nom)
            if np.linalg.norm(err_loc) < 0.04:
                self.ee_local = _EE_LOCAL_NOMINAL + err_loc
            self._set_state("HOVER_CUBE", t)

        dt = max(0.005, min(0.05, t - self.last_t)) if t > self.last_t else 0.02
        self.last_t = t

        # Update online joint range calibration
        self._update_joint_calib(q_norm, q_rad)

        # Update online local EE offset smoothly
        p_nom, R_nom = self._fk(q_rad[:5], _EE_LOCAL_NOMINAL)
        err_loc = R_nom.T @ (ee - p_nom)
        if np.linalg.norm(err_loc) < 0.045:
            target_loc = _EE_LOCAL_NOMINAL + err_loc
            self.ee_local = 0.85 * self.ee_local + 0.15 * target_loc

        _, R_cur = self._fk(q_rad[:5])

        if cube[2] > 0.032:
            self.ever_lifted = True

        st_t = t - self.state_enter_t
        both_touch = (contacts[0] > 0) and (contacts[1] > 0)
        any_touch = (contacts[0] > 0) or (contacts[1] > 0) or (contacts[2] > 0)

        # Default control targets for this step
        v_max_arm = 1.9  # rad/s (well below 5.0 rad/s safety limit)
        g_target = self.g_cmd
        g_rate_norm = 1.8  # norm units per step (~1.7 rad/s)
        ee_des = ee.copy()
        yaw_des = self.grasp_yaw

        # ---------------- STATE MACHINE ----------------
        if self.state == "HOVER_CUBE":
            yaw_des = self._best_cube_jaw_yaw(cube[:2], cube_quat)
            u_jaw = np.array([math.cos(yaw_des), math.sin(yaw_des), 0.0], dtype=float)
            self.grasp_yaw = yaw_des
            self.grasp_u_jaw = u_jaw
            self.grasp_xy = cube[:2] - self.d_grasp * u_jaw[:2]
            ee_des = np.array([self.grasp_xy[0], self.grasp_xy[1], self.z_hover], dtype=float)
            g_target = self.g_open

            xy_err = float(np.linalg.norm(ee[:2] - ee_des[:2]))
            z_err = abs(float(ee[2]) - self.z_hover)
            g_err = abs(float(q_norm[5]) - self.g_open)
            arm_spd = float(np.linalg.norm(qd[:5]))

            if (xy_err < 0.0045 and z_err < 0.006 and g_err < 5.0 and arm_spd < 0.40) or st_t > 2.4:
                self.z_cur_target = max(float(ee[2]), self.z_hover - 0.005)
                self._set_state("DESCEND_CUBE", t)

        elif self.state == "DESCEND_CUBE":
            v_max_arm = 1.3
            g_target = self.g_open
            yaw_des = self.grasp_yaw
            # Track live cube XY while still above cube top
            if ee[2] > 0.028 and not any_touch:
                self.grasp_xy = cube[:2] - self.d_grasp * self.grasp_u_jaw[:2]

            # Guard against grazing top of cube during descent
            if ee[2] > 0.022 and any_touch:
                self.bump_steps += 1
                if self.bump_steps >= 3 and self.retries < 3:
                    self.d_grasp = min(0.024, self.d_grasp + 0.003)
                    self._begin_retry(t)
            else:
                self.bump_steps = 0

            self.z_cur_target = max(self.z_grasp, self.z_cur_target - 0.095 * dt)
            ee_des = np.array([self.grasp_xy[0], self.grasp_xy[1], self.z_cur_target], dtype=float)

            z_err = abs(float(ee[2]) - self.z_grasp)
            xy_err = float(np.linalg.norm(ee[:2] - self.grasp_xy))
            if (self.z_cur_target <= self.z_grasp + 1e-4 and z_err < 0.0045 and xy_err < 0.006) or st_t > 1.3:
                self._set_state("CLOSE_GRIPPER", t)

        elif self.state == "CLOSE_GRIPPER":
            v_max_arm = 0.8
            yaw_des = self.grasp_yaw
            ee_des = np.array([self.grasp_xy[0], self.grasp_xy[1], self.z_grasp], dtype=float)

            # Close smoothly while never exceeding safety step margin below measured q[5]
            g_target = max(0.0, float(q_norm[5]) - self.g_squeeze_delta)
            g_rate_norm = 1.6

            if both_touch:
                self.both_contact_steps += 1
            else:
                self.both_contact_steps = max(0, self.both_contact_steps - 1)

            # Wait until both jaws touch and gripper has built solid clamping preload
            if self.both_contact_steps >= 10 and self.g_cmd <= float(q_norm[5]) - 4.0:
                self.z_cur_target = float(ee[2])
                self.cube_offset_samples = 0
                self._set_state("LIFT_CUBE", t)
            elif float(q_norm[5]) < 10.0 and not both_touch and st_t > 0.45:
                # Closed empty: retry slightly closer to cube
                if self.retries < 3:
                    self.d_grasp = max(0.013, self.d_grasp - 0.002)
                    self._begin_retry(t)
                else:
                    self.z_cur_target = float(ee[2])
                    self._set_state("LIFT_CUBE", t)
            elif st_t > 1.3:
                if both_touch:
                    self.z_cur_target = float(ee[2])
                    self.cube_offset_samples = 0
                    self._set_state("LIFT_CUBE", t)
                elif self.retries < 3:
                    self._begin_retry(t)
                else:
                    self.z_cur_target = float(ee[2])
                    self._set_state("LIFT_CUBE", t)

        elif self.state == "LIFT_CUBE":
            v_max_arm = 1.4
            yaw_des = self.grasp_yaw
            g_target = max(0.0, float(q_norm[5]) - self.g_squeeze_delta)
            g_rate_norm = 1.5

            self.z_cur_target = min(self.z_lift, self.z_cur_target + 0.095 * dt)
            ee_des = np.array([self.grasp_xy[0], self.grasp_xy[1], self.z_cur_target], dtype=float)

            # Record cube position in gripper frame once lifted off the table
            if cube[2] > 0.025 and both_touch:
                c_loc = R_cur.T @ (cube - ee)
                if self.cube_offset_samples == 0:
                    self.cube_in_gripper = c_loc.copy()
                else:
                    self.cube_in_gripper = 0.7 * self.cube_in_gripper + 0.3 * c_loc
                self.cube_offset_samples += 1

            # Drop check
            if ee[2] > 0.036 and cube[2] < 0.018 and not any_touch and self.retries < 3:
                self._begin_retry(t)
            elif (self.z_cur_target >= self.z_lift - 1e-4 and ee[2] > 0.048 and cube[2] > 0.035) or st_t > 1.2:
                # Set up cylindrical arc carry to goal
                rel_start = ee[:2] - _SHOULDER_XY
                self.carry_start_r = float(np.linalg.norm(rel_start))
                self.carry_start_phi = math.atan2(float(rel_start[1]), float(rel_start[0]))
                self.carry_start_z = float(ee[2])
                self.carry_start_yaw = self.grasp_yaw

                self.place_yaw = self._radial_yaw(goal[:2])
                self.place_u_jaw = np.array([math.cos(self.place_yaw), math.sin(self.place_yaw), 0.0], dtype=float)
                # Predict ee XY at goal from grasped cube offset rotated to place_yaw
                c_p, s_p = math.cos(self.place_yaw), math.sin(self.place_yaw)
                pred_off_xy = np.array(
                    [
                        c_p * self.cube_in_gripper[0] - s_p * self.cube_in_gripper[1],
                        s_p * self.cube_in_gripper[0] + c_p * self.cube_in_gripper[1],
                    ],
                    dtype=float,
                )
                self.place_ee_xy = goal[:2] - pred_off_xy
                rel_goal = self.place_ee_xy - _SHOULDER_XY
                phi_goal = math.atan2(float(rel_goal[1]), float(rel_goal[0]))
                dphi = abs(_wrap_pi(phi_goal - self.carry_start_phi))
                self.carry_dur = max(0.75, dphi / 1.35)
                self._set_state("CARRY_TO_GOAL", t)

        elif self.state == "CARRY_TO_GOAL":
            v_max_arm = 1.9
            g_target = max(0.0, float(q_norm[5]) - self.g_squeeze_delta)
            g_rate_norm = 1.5

            # Update grasped offset continuously while holding cube
            if both_touch:
                c_loc = R_cur.T @ (cube - ee)
                if np.linalg.norm(c_loc) < 0.05:
                    self.cube_in_gripper = 0.85 * self.cube_in_gripper + 0.15 * c_loc

            # Smooth cosine-eased cylindrical interpolation
            u = min(1.0, st_t / self.carry_dur)
            s = 0.5 - 0.5 * math.cos(math.pi * u)

            c_p, s_p = math.cos(self.place_yaw), math.sin(self.place_yaw)
            pred_off_xy = np.array(
                [
                    c_p * self.cube_in_gripper[0] - s_p * self.cube_in_gripper[1],
                    s_p * self.cube_in_gripper[0] + c_p * self.cube_in_gripper[1],
                ],
                dtype=float,
            )
            ee_goal_xy = goal[:2] - pred_off_xy
            # When close to goal, blend directly toward live observed (cube - ee) offset
            dist_goal_xy = float(np.linalg.norm(cube[:2] - goal[:2]))
            if u > 0.85 and dist_goal_xy < 0.05 and any_touch:
                live_ee_goal = goal[:2] - (cube[:2] - ee[:2])
                ee_goal_xy = 0.5 * ee_goal_xy + 0.5 * live_ee_goal
            self.place_ee_xy = ee_goal_xy

            rel_goal = ee_goal_xy - _SHOULDER_XY
            r_goal = float(np.linalg.norm(rel_goal))
            phi_goal = math.atan2(float(rel_goal[1]), float(rel_goal[0]))
            dphi = _wrap_pi(phi_goal - self.carry_start_phi)

            r_des = (1.0 - s) * self.carry_start_r + s * r_goal
            phi_des = self.carry_start_phi + s * dphi
            z_des = (1.0 - s) * self.carry_start_z + s * self.z_lift
            dyaw = _wrap_pi(self.place_yaw - self.carry_start_yaw)
            yaw_des = _wrap_pi(self.carry_start_yaw + s * dyaw)

            ee_des = np.array(
                [
                    _SHOULDER_XY[0] + r_des * math.cos(phi_des),
                    _SHOULDER_XY[1] + r_des * math.sin(phi_des),
                    z_des,
                ],
                dtype=float,
            )

            # Drop check during carry
            if cube[2] < 0.020 and not any_touch:
                if dist_goal_xy < 0.024 and self.ever_lifted:
                    self.retreat_start_ee = ee.copy()
                    self._set_state("RETREAT_UP", t)
                elif self.retries < 3 and t < 10.0:
                    self._begin_retry(t)
            elif (u >= 1.0 and dist_goal_xy < 0.008 and float(np.linalg.norm(qd[:5])) < 0.45) or st_t > self.carry_dur + 1.4:
                self.place_ee_xy = goal[:2] - (cube[:2] - ee[:2]) if any_touch else ee_goal_xy
                self.z_cur_target = float(ee[2])
                self._set_state("PLACE_DESCEND", t)

        elif self.state == "PLACE_DESCEND":
            v_max_arm = 1.2
            yaw_des = self.place_yaw
            g_target = max(0.0, float(q_norm[5]) - self.g_squeeze_delta)
            g_rate_norm = 1.5

            # Keep cube centered over goal XY while lowering
            if any_touch and cube[2] > 0.017:
                xy_cube_err = goal[:2] - cube[:2]
                self.place_ee_xy = self.place_ee_xy + np.clip(0.15 * xy_cube_err, -0.0015, 0.0015)

            if cube[2] > 0.0145 and self.z_cur_target > 0.0085:
                self.z_cur_target = max(0.0085, self.z_cur_target - 0.075 * dt)
                self.settle_steps = 0
            else:
                self.settle_steps += 1

            ee_des = np.array([self.place_ee_xy[0], self.place_ee_xy[1], self.z_cur_target], dtype=float)

            if self.settle_steps >= 6 or (cube[2] <= 0.014 and float(np.linalg.norm(cube_vel)) < 0.025) or st_t > 1.3:
                self.place_ee_xy = ee[:2].copy()
                self.z_cur_target = float(ee[2])
                # Record exact current jaw axis for horizontal fixed-jaw detachment
                u_cur = R_cur[:2, 0]
                n_u = float(np.linalg.norm(u_cur))
                if n_u > 1e-4:
                    self.place_u_jaw = np.array([u_cur[0] / n_u, u_cur[1] / n_u, 0.0], dtype=float)
                self._set_state("RELEASE_OPEN", t)

        elif self.state == "RELEASE_OPEN":
            v_max_arm = 0.6
            yaw_des = self.place_yaw
            ee_des = np.array([self.place_ee_xy[0], self.place_ee_xy[1], self.z_cur_target], dtype=float)
            g_target = self.g_release
            g_rate_norm = 2.0

            if (float(q_norm[5]) >= 52.0 and contacts[1] == 0) or st_t > 0.75:
                self.retreat_start_ee = ee.copy()
                self._set_state("RETREAT_BACK", t)

        elif self.state == "RETREAT_BACK":
            v_max_arm = 1.0
            yaw_des = self.place_yaw
            g_target = self.g_release
            g_rate_norm = 2.0

            # Pull fixed jaw horizontally back in -u_jaw to cleanly detach from cube face
            back_dist = min(0.012, 0.05 * st_t)
            ee_des = self.retreat_start_ee - back_dist * self.place_u_jaw
            ee_des[2] = self.retreat_start_ee[2]

            if not any_touch:
                self.clear_contact_steps += 1
            else:
                self.clear_contact_steps = 0

            if self.clear_contact_steps >= 4 or back_dist >= 0.0115 or st_t > 0.40:
                self.retreat_start_ee = ee.copy()
                self.z_cur_target = float(ee[2])
                self._set_state("RETREAT_UP", t)

        elif self.state == "RETREAT_UP":
            v_max_arm = 1.5
            yaw_des = self.place_yaw
            g_target = self.g_release
            g_rate_norm = 2.0

            self.z_cur_target = min(0.080, self.z_cur_target + 0.11 * dt)
            ee_des = np.array([self.retreat_start_ee[0], self.retreat_start_ee[1], self.z_cur_target], dtype=float)

            if ee[2] > 0.064 or st_t > 0.85:
                self.retreat_start_ee = ee.copy()
                self._set_state("DONE", t)

        else:  # DONE
            v_max_arm = 0.5
            yaw_des = self.place_yaw
            ee_des = self.retreat_start_ee.copy()
            g_target = self.g_release
            g_rate_norm = 1.5

            # Retry if cube missed goal or wasn't lifted, and plenty of time remains
            dist_goal_xy = float(np.linalg.norm(cube[:2] - goal[:2]))
            cube_spd = float(np.linalg.norm(cube_vel))
            if st_t > 0.35 and cube_spd < 0.04 and t < 10.2 and self.retries < 2:
                if (dist_goal_xy > 0.026) or (not self.ever_lifted) or any_touch:
                    self._begin_retry(t)

        # ---------------- IK & SAFE JOINT TRACKING ----------------
        q_target = self._solve_ik(ee_des, yaw_des, self.q_ik_prev)
        self.q_ik_prev = q_target.copy()

        # Velocity-limited smooth reference
        dq_step = q_target - self.q_ref
        max_step_rad = v_max_arm * dt
        max_abs = float(np.max(np.abs(dq_step)))
        if max_abs > max_step_rad:
            dq_step *= max_step_rad / max_abs
        self.q_ref = np.clip(self.q_ref + dq_step, self.q_lo[:5] + 0.01, self.q_hi[:5] - 0.01)

        # Gravity-compensation joint integrator (stronger on pitch joints 1, 2, 3)
        ki = np.array([0.4, 2.2, 2.2, 2.2, 0.4], dtype=float)
        for i in range(5):
            if abs(q_target[i] - self.q_ref[i]) < 0.15:
                self.q_int[i] = float(np.clip(self.q_int[i] + ki[i] * dt * (self.q_ref[i] - q_rad[i]), -0.12, 0.12))
            else:
                self.q_int[i] *= 0.96

        q_cmd_rad = np.clip(self.q_ref + self.q_int, self.q_lo[:5], self.q_hi[:5])

        # Active joint velocity guard (guarantee |qd| stays far below 5.0 rad/s safety limit)
        for i in range(5):
            if abs(qd[i]) > 3.2:
                blend = min(1.0, (abs(qd[i]) - 3.2) / 1.2)
                q_cmd_rad[i] = (1.0 - blend) * q_cmd_rad[i] + blend * q_rad[i]

        # Smooth gripper command
        dg = float(np.clip(g_target - self.g_cmd, -g_rate_norm, g_rate_norm))
        self.g_cmd = float(np.clip(self.g_cmd + dg, 0.0, 100.0))
        if abs(qd[5]) > 3.2:
            blend = min(1.0, (abs(qd[5]) - 3.2) / 1.2)
            self.g_cmd = (1.0 - blend) * self.g_cmd + blend * float(q_norm[5])

        # Convert arm targets to normalized units and enforce strict safety envelope
        arm_norm = self._rad_to_norm(q_cmd_rad)
        cmd_norm = np.empty(6, dtype=float)
        cmd_norm[:5] = arm_norm
        cmd_norm[5] = self.g_cmd

        # Strict per-step deviation limit (< 15 norm units from measured q) and joint range clamp
        max_dev = 11.5
        for i in range(6):
            lo_step = float(q_norm[i]) - max_dev
            hi_step = float(q_norm[i]) + max_dev
            cmd_norm[i] = float(np.clip(cmd_norm[i], max(_NORM_LO[i], lo_step), min(_NORM_HI[i], hi_step)))

        return [float(x) for x in cmd_norm]


_CTRL = _PickPlaceController()


def reset(seed: int) -> None:
    _CTRL.reset(seed)


def control(obs: dict, t: float) -> list[float]:
    return _CTRL.control(obs, t)
