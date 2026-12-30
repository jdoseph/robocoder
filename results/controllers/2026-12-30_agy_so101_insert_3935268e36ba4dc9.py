import math
import numpy as np


# SO-101 (MuJoCo Menagerie robotstudio_so101) exact kinematic parameters
def _quat_to_mat(q):
    w, x, y, z = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    n = math.sqrt(w * w + x * x + y * y + z * z)
    if n < 1e-12:
        return np.eye(3)
    w, x, y, z = w / n, x / n, y / n, z / n
    return np.array(
        [
            [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w)],
            [2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w)],
            [2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y)],
        ],
        dtype=float,
    )


def _rot_z(a):
    c = math.cos(a)
    s = math.sin(a)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=float)


_CHAIN = [
    (
        np.array([0.0388353, -8.97657e-09, 0.0624], dtype=float),
        _quat_to_mat([3.56167e-16, 1.22818e-15, -1.0, -4.14635e-16]),
        0,
    ),
    (
        np.array([-0.0303992, -0.0182778, -0.0542], dtype=float),
        _quat_to_mat([0.5, -0.5, -0.5, -0.5]),
        1,
    ),
    (
        np.array([-0.11257, -0.028, 1.73763e-16], dtype=float),
        _quat_to_mat([0.707107, -5.98613e-17, -2.58051e-17, 0.707107]),
        2,
    ),
    (
        np.array([-0.1349, 0.0052, 3.62355e-17], dtype=float),
        _quat_to_mat([0.707107, 9.58722e-16, -7.51313e-16, -0.707107]),
        3,
    ),
    (
        np.array([5.55112e-17, -0.0611, 0.0181], dtype=float),
        _quat_to_mat([0.0172091, -0.0172091, 0.706897, 0.706897]),
        4,
    ),
    (
        np.array([-0.0079, -0.000218121, -0.0981274], dtype=float),
        _quat_to_mat([0.707107, 0.0, 0.707107, -2.37788e-17]),
        None,
    ),
]

_EE_LOCAL = np.array([-0.0079, -0.000218121, -0.0981274], dtype=float)
_Q_MIN = np.array([-1.91986, -1.74533, -1.69, -1.65806, -2.74385, -0.174533], dtype=float)
_Q_MAX = np.array([1.91986, 1.74533, 1.69, 1.65806, 2.84121, 1.74533], dtype=float)
_WRIST_ROLL_OFFSET = 0.0486795
_SHOULDER_X = 0.0388353
_L1 = math.hypot(0.028, 0.11257)
_A1 = math.atan2(0.028, 0.11257)
_L2 = math.hypot(0.1349, 0.0052)
_A2 = math.atan2(0.0052, 0.1349)
_DT = 0.02


def _rad_to_norm(q_rad):
    out = np.zeros(6, dtype=float)
    for i in range(5):
        out[i] = -100.0 + 200.0 * (q_rad[i] - _Q_MIN[i]) / (_Q_MAX[i] - _Q_MIN[i])
    out[5] = 100.0 * (q_rad[5] - _Q_MIN[5]) / (_Q_MAX[5] - _Q_MIN[5])
    out[:5] = np.clip(out[:5], -100.0, 100.0)
    out[5] = np.clip(out[5], 0.0, 100.0)
    return out


def _norm_to_rad_grip(g_norm):
    return _Q_MIN[5] + (float(g_norm) / 100.0) * (_Q_MAX[5] - _Q_MIN[5])


def _fk(q5):
    p = np.zeros(3, dtype=float)
    R = np.eye(3, dtype=float)
    R_g = R
    for idx, (pos, R0, j) in enumerate(_CHAIN):
        p = p + R @ pos
        R = R @ R0
        if j is not None:
            R = R @ _rot_z(float(q5[j]))
        if idx == 4:
            R_g = R.copy()
    return p, R_g


def _solve_ik(target_ee, jaw_yaw, desired_pitch=math.pi / 2.0, max_q3=1.57):
    target_ee = np.asarray(target_ee, dtype=float)

    def _solve_pitch(pitch):
        dx0 = target_ee[0] - _SHOULDER_X
        dy0 = target_ee[1]
        q0 = -math.atan2(dy0, dx0)
        q4 = jaw_yaw + q0 + _WRIST_ROLL_OFFSET
        q1 = q2 = q3 = 0.0
        for _ in range(4):
            _, R_g = _fk([q0, 0.0, 0.0, pitch, q4])
            p_grip = target_ee - R_g @ _EE_LOCAL
            dx = p_grip[0] - _SHOULDER_X
            dy = p_grip[1]
            r_tot = math.hypot(dx, dy)
            y_lat = -0.0001778
            if r_tot > 1e-4:
                q0 = -math.atan2(dy, dx) + math.asin(max(-0.9, min(0.9, y_lat / r_tot)))
            q4 = jaw_yaw + q0 + _WRIST_ROLL_OFFSET
            r_grip = math.sqrt(max(0.0, r_tot * r_tot - y_lat * y_lat))
            z_grip = p_grip[2]
            r_w = r_grip - 0.0611 * math.cos(pitch)
            z_w = z_grip + 0.0611 * math.sin(pitch)
            dr = r_w - 0.0303992
            dz = z_w - 0.1166
            d = math.hypot(dr, dz)
            if d > _L1 + _L2 - 1e-5 or d < abs(_L1 - _L2) + 1e-5:
                return None
            cos_gamma = max(-1.0, min(1.0, (d * d + _L1 * _L1 - _L2 * _L2) / (2.0 * d * _L1)))
            gamma = math.acos(cos_gamma)
            cos_delta = max(-1.0, min(1.0, (_L1 * _L1 + _L2 * _L2 - d * d) / (2.0 * _L1 * _L2)))
            delta = math.acos(cos_delta)
            beta = math.atan2(-dz, dr)
            phi1 = beta - gamma
            phi2 = phi1 + (math.pi - delta)
            q1 = phi1 + math.pi / 2.0 - _A1
            q2 = phi2 - q1 + _A2
            q3 = pitch - q1 - q2
        return np.array([q0, q1, q2, q3, q4], dtype=float)

    def _valid(q):
        if q is None:
            return False
        if q[3] > max_q3:
            return False
        for i in range(4):
            if q[i] < _Q_MIN[i] + 0.025 or q[i] > _Q_MAX[i] - 0.025:
                return False
        return True

    q = _solve_pitch(desired_pitch)
    if _valid(q):
        q[4] = max(_Q_MIN[4] + 0.02, min(_Q_MAX[4] - 0.02, q[4]))
        return q, desired_pitch

    lo, hi = 0.65, desired_pitch
    best_q, best_p = None, None
    for _ in range(14):
        mid = 0.5 * (lo + hi)
        qm = _solve_pitch(mid)
        if _valid(qm):
            best_q, best_p = qm, mid
            lo = mid
        else:
            hi = mid

    if best_q is not None:
        best_q[4] = max(_Q_MIN[4] + 0.02, min(_Q_MAX[4] - 0.02, best_q[4]))
        return best_q, best_p

    if q is not None:
        return np.clip(q, _Q_MIN[:5] + 0.01, _Q_MAX[:5] - 0.01), desired_pitch
    return None, desired_pitch


def _wrap_pi(a):
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def _wrap_90(a):
    return (a + math.pi / 4.0) % (math.pi / 2.0) - math.pi / 4.0


def _quat_yaw_and_z(q):
    R = _quat_to_mat(q)
    yaw = math.atan2(R[1, 0], R[0, 0])
    z_axis = R[:, 2].copy()
    if z_axis[2] < 0.0:
        z_axis = -z_axis
    return yaw, z_axis


def _choose_grasp_yaw(peg, peg_yaw, socket, socket_yaw):
    q0_peg = -math.atan2(peg[1], peg[0] - _SHOULDER_X)
    q0_sock = -math.atan2(socket[1], socket[0] - _SHOULDER_X)
    delta_yaw = _wrap_90(socket_yaw - peg_yaw)
    to_sock = socket[:2] - peg[:2]
    n_ts = float(np.linalg.norm(to_sock))
    to_sock_dir = to_sock / n_ts if n_ts > 1e-6 else np.array([1.0, 0.0])

    best_score = 1e9
    best_jy = peg_yaw
    for k in range(-4, 5):
        jy_g = peg_yaw + k * (math.pi / 2.0)
        jy_i = jy_g + delta_yaw
        q4_g = jy_g + q0_peg + _WRIST_ROLL_OFFSET
        q4_i = jy_i + q0_sock + _WRIST_ROLL_OFFSET
        if (
            q4_g < _Q_MIN[4] + 0.15
            or q4_g > _Q_MAX[4] - 0.15
            or q4_i < _Q_MIN[4] + 0.15
            or q4_i > _Q_MAX[4] - 0.15
        ):
            continue
        # Prefer small wrist roll angles at both grasp and insert,
        # and avoid opening the moving jaw directly toward the socket if close
        jaw_dir = np.array([math.cos(jy_g), math.sin(jy_g)])
        sock_pen = 0.25 * max(0.0, float(np.dot(jaw_dir, to_sock_dir)))
        score = max(abs(q4_g), abs(q4_i)) + 0.15 * abs(q4_g) + sock_pen
        if score < best_score:
            best_score = score
            best_jy = jy_g
    return best_jy


class _ControllerState:
    def __init__(self):
        self.initialized = False
        self.phase = "PRE_GRASP"
        self.phase_t = 0.0
        self.last_t = 0.0
        self.q_cmd = np.zeros(6, dtype=float)
        self.jaw_yaw_grasp = 0.0
        self.jaw_yaw_cmd = 0.0
        self.jaw_yaw_insert = 0.0

        # Cartesian tracking & integral bias
        self.ee_int = np.zeros(3, dtype=float)
        self.z_traj = 0.075
        self.grasp_offset = -0.016
        self.grasp_xy_anchor = np.zeros(2, dtype=float)
        self.grasp_z = 0.031
        self.grip_cmd = 50.0
        self.grip_hold = 10.0
        self.dual_contact_t = 0.0
        self.dual_contact_seen = False

        # Lifted / carried peg tracking
        self.lifted_achieved = False
        self.p_peg_in_g = np.array([0.010, 0.0, -0.006], dtype=float)
        self.carry_xy = np.zeros(2, dtype=float)
        self.carry_z = 0.056
        self.align_ok_t = 0.0
        self.insert_z = 0.051
        self.insert_ok_t = 0.0
        self.stuck_t = 0.0
        self.insert_retries = 0
        self.dither_phase = 0.0

        # Release & retract
        self.release_ee_base = np.zeros(3, dtype=float)
        self.release_shift = 0.0
        self.release_shift_t = 0.0
        self.retract_z = 0.035
        self.hold_q = np.zeros(6, dtype=float)
        self.hold_t = 0.0
        self.recover_z = 0.080


_S = _ControllerState()


def reset(seed: int) -> None:
    global _S
    _S = _ControllerState()


def _enter_phase(name, t):
    _S.phase = name
    _S.phase_t = t


def _jaw_dir(jaw_yaw):
    return np.array([math.cos(jaw_yaw), math.sin(jaw_yaw)], dtype=float)


def _step_rate_limited(q_goal_5, grip_norm_target, obs_q_norm, obs_qd, dt, arm_vmax=1.6, grip_vmax=1.35):
    q_goal = np.zeros(6, dtype=float)
    q_goal[:5] = np.clip(q_goal_5, _Q_MIN[:5] + 0.01, _Q_MAX[:5] - 0.01)
    q_goal[5] = np.clip(_norm_to_rad_grip(grip_norm_target), _Q_MIN[5] + 0.005, _Q_MAX[5] - 0.005)

    for i in range(6):
        vmax = arm_vmax if i < 5 else grip_vmax
        # Active braking if measured velocity gets anywhere close to the 5.0 rad/s safety limit
        spd = abs(float(obs_qd[i]))
        if spd > 2.8:
            scale = max(0.15, 1.0 - (spd - 2.8) / 1.5)
            vmax *= scale
        max_step = vmax * dt
        diff = q_goal[i] - _S.q_cmd[i]
        if diff > max_step:
            _S.q_cmd[i] += max_step
        elif diff < -max_step:
            _S.q_cmd[i] -= max_step
        else:
            _S.q_cmd[i] = q_goal[i]

    _S.q_cmd = np.clip(_S.q_cmd, _Q_MIN + 0.005, _Q_MAX - 0.005)
    out_norm = _rad_to_norm(_S.q_cmd)

    # Keep inside the 15-normalized-unit per-step safety envelope relative to measured q
    for i in range(6):
        lo_s = float(obs_q_norm[i]) - 14.0
        hi_s = float(obs_q_norm[i]) + 14.0
        if out_norm[i] < lo_s:
            out_norm[i] = lo_s
        elif out_norm[i] > hi_s:
            out_norm[i] = hi_s
    out_norm[:5] = np.clip(out_norm[:5], -100.0, 100.0)
    out_norm[5] = np.clip(out_norm[5], 0.0, 100.0)
    return [float(x) for x in out_norm]


def control(obs: dict, t: float) -> list[float]:
    q_norm = np.asarray(obs["q"], dtype=float)
    q_rad = np.asarray(obs["q_rad"], dtype=float)
    qd = np.asarray(obs["qd"], dtype=float)
    ee = np.asarray(obs["ee"], dtype=float)
    peg = np.asarray(obs["peg"], dtype=float)
    peg_quat = np.asarray(obs["peg_quat"], dtype=float)
    peg_vel = np.asarray(obs["peg_vel"], dtype=float)
    socket = np.asarray(obs["socket"], dtype=float)
    socket_quat = np.asarray(obs["socket_quat"], dtype=float)
    peg_c = obs["peg_contacts"]
    sock_c = obs["socket_contacts"]

    c_fix = int(peg_c[0])
    c_mov = int(peg_c[1])
    c_peg_any = int(peg_c[0]) + int(peg_c[1]) + int(peg_c[2])
    c_sock_any = int(sock_c[0]) + int(sock_c[1]) + int(sock_c[2])

    peg_yaw, peg_z_axis = _quat_yaw_and_z(peg_quat)
    sock_yaw, _ = _quat_yaw_and_z(socket_quat)
    peg_tilt_cos = float(peg_z_axis[2])
    peg_bottom = peg - 0.025 * peg_z_axis

    if not _S.initialized:
        _S.initialized = True
        _S.q_cmd = np.clip(q_rad.copy(), _Q_MIN + 0.005, _Q_MAX - 0.005)
        _S.last_t = t
        _S.jaw_yaw_grasp = _choose_grasp_yaw(peg, peg_yaw, socket, sock_yaw)
        _S.jaw_yaw_cmd = _S.jaw_yaw_grasp
        _S.grip_cmd = 50.0
        _S.z_traj = 0.075
        _enter_phase("PRE_GRASP", t)

    dt = t - _S.last_t
    if dt <= 0.0 or dt > 0.1:
        dt = _DT
    _S.last_t = t
    elapsed = t - _S.phase_t

    # Track lift milestone globally
    if (
        peg[2] > 0.0485
        and c_fix > 0
        and c_mov > 0
        and math.hypot(peg[0] - socket[0], peg[1] - socket[1]) > 0.042
    ):
        _S.lifted_achieved = True

    arm_vmax = 1.65
    grip_vmax = 1.35
    q_goal_5 = _S.q_cmd[:5].copy()
    grip_target = _S.grip_cmd

    # --- STATE MACHINE ---
    if _S.phase == "PRE_GRASP":
        # Continuously align grasp yaw modulo 90 deg to current peg orientation
        _S.jaw_yaw_grasp = _S.jaw_yaw_grasp + _wrap_90(peg_yaw - _S.jaw_yaw_grasp)
        _S.jaw_yaw_cmd = _S.jaw_yaw_grasp
        jdir = _jaw_dir(_S.jaw_yaw_grasp)
        _S.grasp_offset = -0.016
        target_ee = np.array(
            [peg[0] + _S.grasp_offset * jdir[0], peg[1] + _S.grasp_offset * jdir[1], 0.076],
            dtype=float,
        )
        grip_target = 52.0
        _S.grip_cmd = grip_target

        # Gentle integral update once close
        err_ee = target_ee - ee
        if np.linalg.norm(err_ee) < 0.025:
            _S.ee_int = np.clip(_S.ee_int + 1.2 * err_ee * dt, -0.018, 0.018)
        ik_q, _ = _solve_ik(target_ee + _S.ee_int, _S.jaw_yaw_grasp, desired_pitch=math.pi / 2.0, max_q3=1.57)
        if ik_q is not None:
            q_goal_5 = ik_q

        xy_err = math.hypot(ee[0] - target_ee[0], ee[1] - target_ee[1])
        z_err = abs(ee[2] - target_ee[2])
        q4_err = abs(_S.q_cmd[4] - q_goal_5[4])
        if (xy_err < 0.004 and z_err < 0.008 and q4_err < 0.05 and q_norm[5] > 42.0) or elapsed > 2.6:
            _S.z_traj = max(0.068, ee[2])
            _S.grasp_xy_anchor = peg[:2].copy()
            _enter_phase("DESCEND", t)

    elif _S.phase == "DESCEND":
        arm_vmax = 1.35
        # Track live peg XY until any contact
        if c_peg_any == 0:
            _S.grasp_xy_anchor = peg[:2].copy()
            _S.jaw_yaw_grasp = _S.jaw_yaw_grasp + _wrap_90(peg_yaw - _S.jaw_yaw_grasp)
        jdir = _jaw_dir(_S.jaw_yaw_grasp)
        _S.z_traj = max(_S.grasp_z, _S.z_traj - 0.075 * dt)
        target_ee = np.array(
            [
                _S.grasp_xy_anchor[0] + _S.grasp_offset * jdir[0],
                _S.grasp_xy_anchor[1] + _S.grasp_offset * jdir[1],
                _S.z_traj,
            ],
            dtype=float,
        )
        err_ee = target_ee - ee
        _S.ee_int = np.clip(_S.ee_int + 1.8 * err_ee * dt, -0.020, 0.020)
        ik_q, _ = _solve_ik(
            target_ee + _S.ee_int + 0.3 * err_ee,
            _S.jaw_yaw_grasp,
            desired_pitch=math.pi / 2.0,
            max_q3=1.58,
        )
        if ik_q is not None:
            q_goal_5 = ik_q
        grip_target = 52.0
        _S.grip_cmd = grip_target

        if (_S.z_traj <= _S.grasp_z + 1e-4 and abs(ee[2] - _S.grasp_z) < 0.0035) or elapsed > 1.8:
            _S.dual_contact_seen = False
            _S.dual_contact_t = 0.0
            _enter_phase("PRE_CLOSE", t)

    elif _S.phase == "PRE_CLOSE":
        # Close moving jaw to ~35 while gently sliding fixed jaw closer to peg (-0.016 -> -0.0105)
        arm_vmax = 1.0
        grip_vmax = 1.0
        jdir = _jaw_dir(_S.jaw_yaw_grasp)
        if c_fix == 0 and c_mov == 0:
            _S.grasp_xy_anchor = peg[:2].copy()
            _S.grasp_offset = min(-0.0105, _S.grasp_offset + 0.016 * dt)
        elif c_mov > 0 and c_fix == 0:
            # Moving jaw touched first: nudge fixed jaw gently toward peg
            _S.grasp_offset = min(-0.006, _S.grasp_offset + 0.012 * dt)

        target_ee = np.array(
            [
                _S.grasp_xy_anchor[0] + _S.grasp_offset * jdir[0],
                _S.grasp_xy_anchor[1] + _S.grasp_offset * jdir[1],
                _S.grasp_z,
            ],
            dtype=float,
        )
        err_ee = target_ee - ee
        _S.ee_int = np.clip(_S.ee_int + 1.5 * err_ee * dt, -0.020, 0.020)
        ik_q, _ = _solve_ik(target_ee + _S.ee_int + 0.25 * err_ee, _S.jaw_yaw_grasp, desired_pitch=math.pi / 2.0)
        if ik_q is not None:
            q_goal_5 = ik_q
        grip_target = 34.0
        _S.grip_cmd = grip_target

        if (_S.grasp_offset >= -0.0108 or c_fix > 0 or c_mov > 0) and (q_norm[5] <= 38.0 or elapsed > 0.65):
            _S.dual_contact_seen = False
            _S.dual_contact_t = 0.0
            _S.grip_hold = 10.0
            _enter_phase("GRASP", t)

    elif _S.phase == "GRASP":
        arm_vmax = 0.9
        grip_vmax = 0.85
        jdir = _jaw_dir(_S.jaw_yaw_grasp)

        if c_fix > 0 and c_mov > 0:
            if not _S.dual_contact_seen:
                _S.dual_contact_seen = True
                _S.dual_contact_t = 0.0
                # Clamp firmly: ~13 norm units preload below contact position
                _S.grip_hold = max(1.0, min(18.0, float(q_norm[5]) - 13.0))
            _S.dual_contact_t += dt
            grip_target = _S.grip_hold
        else:
            _S.dual_contact_t = 0.0
            if c_mov > 0 and c_fix == 0:
                # Bring fixed jaw gently to meet peg rather than shoving peg sideways
                _S.grasp_offset = min(-0.004, _S.grasp_offset + 0.012 * dt)
                grip_target = max(4.0, _S.grip_cmd - 8.0 * dt)
            else:
                grip_target = max(2.0, _S.grip_cmd - 35.0 * dt)
        _S.grip_cmd = grip_target

        target_ee = np.array(
            [
                _S.grasp_xy_anchor[0] + _S.grasp_offset * jdir[0],
                _S.grasp_xy_anchor[1] + _S.grasp_offset * jdir[1],
                _S.grasp_z,
            ],
            dtype=float,
        )
        err_ee = target_ee - ee
        _S.ee_int = np.clip(_S.ee_int + 1.0 * err_ee * dt, -0.020, 0.020)
        ik_q, _ = _solve_ik(target_ee + _S.ee_int, _S.jaw_yaw_grasp, desired_pitch=math.pi / 2.0)
        if ik_q is not None:
            q_goal_5 = ik_q

        if _S.dual_contact_seen and _S.dual_contact_t >= 0.28:
            _S.z_traj = ee[2]
            _enter_phase("LIFT", t)
        elif (not _S.dual_contact_seen) and (q_norm[5] < 10.0 or elapsed > 1.8):
            # Missed grasp: recover and retry
            _S.recover_z = max(0.080, ee[2] + 0.045)
            _enter_phase("RECOVER", t)

    elif _S.phase == "LIFT":
        arm_vmax = 1.25
        grip_vmax = 0.8
        grip_target = _S.grip_hold
        jdir = _jaw_dir(_S.jaw_yaw_grasp)

        # Lift straight up until peg center > 0.056 m (well above 0.047 m and socket top 0.020 m)
        desired_ee_z = ee[2] + (0.057 - peg[2])
        _S.z_traj = min(max(_S.z_traj, 0.030) + 0.060 * dt, min(0.078, desired_ee_z + 0.008))
        target_ee = np.array(
            [
                _S.grasp_xy_anchor[0] + _S.grasp_offset * jdir[0],
                _S.grasp_xy_anchor[1] + _S.grasp_offset * jdir[1],
                _S.z_traj,
            ],
            dtype=float,
        )
        err_ee = target_ee - ee
        _S.ee_int = np.clip(_S.ee_int + 1.5 * err_ee * dt, -0.022, 0.022)
        ik_q, _ = _solve_ik(target_ee + _S.ee_int + 0.25 * err_ee, _S.jaw_yaw_grasp, desired_pitch=math.pi / 2.0)
        if ik_q is not None:
            q_goal_5 = ik_q

        if (c_fix == 0 or c_mov == 0) and elapsed > 0.25:
            _S.recover_z = 0.082
            _enter_phase("RECOVER", t)
        elif (peg[2] > 0.055 and _S.lifted_achieved) or (peg[2] > 0.054 and elapsed > 1.2):
            # Measure exact peg offset in gripper frame and reset ee_int seamlessly!
            ee_fk, R_g = _fk(_S.q_cmd[:5])
            _S.p_peg_in_g = R_g.T @ (peg - ee)
            _S.ee_int = np.clip(ee_fk - ee, -0.025, 0.025)
            _S.carry_xy = peg[:2].copy()
            _S.carry_z = max(0.056, peg[2])
            delta_yaw = _wrap_90(sock_yaw - peg_yaw)
            _S.jaw_yaw_cmd = _S.jaw_yaw_grasp
            _S.jaw_yaw_insert = _S.jaw_yaw_grasp + delta_yaw
            # Re-verify q4 limits at socket; shift by +-pi/2 if needed
            q0_sock = -math.atan2(socket[1], socket[0] - _SHOULDER_X)
            q4_est = _S.jaw_yaw_insert + q0_sock + _WRIST_ROLL_OFFSET
            while q4_est > _Q_MAX[4] - 0.12:
                _S.jaw_yaw_insert -= math.pi / 2.0
                q4_est -= math.pi / 2.0
            while q4_est < _Q_MIN[4] + 0.12:
                _S.jaw_yaw_insert += math.pi / 2.0
                q4_est += math.pi / 2.0
            _enter_phase("CARRY", t)

    elif _S.phase == "CARRY":
        arm_vmax = 1.45
        grip_vmax = 0.8
        grip_target = _S.grip_hold

        # Drop detection
        if (c_fix == 0 or c_mov == 0) and elapsed > 0.15:
            _S.recover_z = 0.082
            _enter_phase("RECOVER", t)
        else:
            # Smoothly advance peg XY trajectory toward socket XY
            diff_xy = socket[:2] - _S.carry_xy
            dist_xy = float(np.linalg.norm(diff_xy))
            step_xy = 0.11 * dt
            if dist_xy > step_xy:
                _S.carry_xy += (diff_xy / dist_xy) * step_xy
            else:
                _S.carry_xy = socket[:2].copy()

            # Smoothly rotate wrist_roll toward socket alignment
            dyaw = _S.jaw_yaw_insert - _S.jaw_yaw_cmd
            max_dy = 1.15 * dt
            if abs(dyaw) > max_dy:
                _S.jaw_yaw_cmd += math.copysign(max_dy, dyaw)
            else:
                _S.jaw_yaw_cmd = _S.jaw_yaw_insert

            # Keep peg safely above socket top (z = 0.056 m -> bottom at 0.031 m)
            _S.carry_z += np.clip(0.056 - _S.carry_z, -0.04 * dt, 0.04 * dt)

            # Predict gripper rotation for jaw_yaw_cmd (pointing straight down)
            c_y, s_y = math.cos(_S.jaw_yaw_cmd), math.sin(_S.jaw_yaw_cmd)
            R_g_des = np.array([[c_y, -s_y, 0.0], [s_y, c_y, 0.0], [0.0, 0.0, 1.0]], dtype=float)
            des_peg = np.array([_S.carry_xy[0], _S.carry_xy[1], _S.carry_z], dtype=float)
            target_ee = des_peg - R_g_des @ _S.p_peg_in_g

            # Closed-loop peg tracking feedback
            err_peg = des_peg - peg
            _S.ee_int = np.clip(_S.ee_int + 1.4 * err_peg * dt, -0.025, 0.025)
            ik_q, _ = _solve_ik(
                target_ee + _S.ee_int + 0.30 * err_peg,
                _S.jaw_yaw_cmd,
                desired_pitch=math.pi / 2.0,
                max_q3=1.59,
            )
            if ik_q is not None:
                q_goal_5 = ik_q

            if (
                dist_xy < 1e-4
                and abs(dyaw) < 0.03
                and math.hypot(peg[0] - socket[0], peg[1] - socket[1]) < 0.010
            ) or elapsed > 2.6:
                _S.align_ok_t = 0.0
                _S.insert_z = max(0.051, peg[2])
                _enter_phase("ALIGN", t)

    elif _S.phase == "ALIGN":
        arm_vmax = 1.15
        grip_vmax = 0.8
        grip_target = _S.grip_hold

        if (c_fix == 0 or c_mov == 0) and elapsed > 0.15:
            _S.recover_z = 0.082
            _enter_phase("RECOVER", t)
        else:
            # Servo peg BOTTOM center directly over socket XY, peg Z to 0.051 m, and peg yaw to socket yaw
            des_z = 0.051
            err_xy = socket[:2] - peg_bottom[:2]
            err_z = des_z - peg[2]
            err_yaw = _wrap_90(sock_yaw - peg_yaw)

            # Smooth yaw integral servoing
            _S.jaw_yaw_cmd += max(-0.022, min(0.022, 2.4 * err_yaw * dt))
            q0_sock = -math.atan2(socket[1], socket[0] - _SHOULDER_X)
            q4_min_jy = _Q_MIN[4] + 0.06 - q0_sock - _WRIST_ROLL_OFFSET
            q4_max_jy = _Q_MAX[4] - 0.06 - q0_sock - _WRIST_ROLL_OFFSET
            _S.jaw_yaw_cmd = max(q4_min_jy, min(q4_max_jy, _S.jaw_yaw_cmd))

            c_y, s_y = math.cos(_S.jaw_yaw_cmd), math.sin(_S.jaw_yaw_cmd)
            R_g_des = np.array([[c_y, -s_y, 0.0], [s_y, c_y, 0.0], [0.0, 0.0, 1.0]], dtype=float)
            des_peg = np.array([socket[0], socket[1], des_z], dtype=float)
            target_ee = des_peg - R_g_des @ _S.p_peg_in_g

            err_vec = np.array([err_xy[0], err_xy[1], err_z], dtype=float)
            _S.ee_int = np.clip(_S.ee_int + np.array([2.2, 2.2, 2.0]) * err_vec * dt, -0.025, 0.025)
            ik_q, _ = _solve_ik(
                target_ee + _S.ee_int + np.array([0.45, 0.45, 0.35]) * err_vec,
                _S.jaw_yaw_cmd,
                desired_pitch=math.pi / 2.0,
                max_q3=1.59,
            )
            if ik_q is not None:
                q_goal_5 = ik_q

            xy_dist = float(np.linalg.norm(err_xy))
            peg_spd = float(np.linalg.norm(peg_vel))
            if xy_dist < 0.0008 and abs(err_yaw) < 0.018 and abs(err_z) < 0.0035 and peg_spd < 0.025:
                _S.align_ok_t += dt
            else:
                _S.align_ok_t = max(0.0, _S.align_ok_t - dt)

            if _S.align_ok_t >= 0.14 or (elapsed > 1.6 and xy_dist < 0.0020 and abs(err_yaw) < 0.04) or elapsed > 2.4:
                _S.insert_z = peg[2]
                _S.insert_ok_t = 0.0
                _S.stuck_t = 0.0
                _S.dither_phase = 0.0
                _enter_phase("INSERT", t)

    elif _S.phase == "INSERT":
        arm_vmax = 1.0
        grip_vmax = 0.8
        grip_target = _S.grip_hold

        # Check if peg already fell cleanly into the hole
        if (
            peg[2] < 0.027
            and math.hypot(peg[0] - socket[0], peg[1] - socket[1]) < 0.0028
            and peg_tilt_cos > 0.98
        ):
            _S.insert_ok_t += dt
        else:
            _S.insert_ok_t = 0.0

        # If jaws touch the socket while peg is already deep in the hole, release immediately
        if c_sock_any > 0 and peg[2] < 0.032:
            ee_fk, _ = _fk(_S.q_cmd[:5])
            _S.ee_int = np.clip(ee_fk - ee, -0.025, 0.025)
            _S.release_ee_base = ee.copy()
            _S.release_shift = 0.0
            _S.release_shift_t = 0.0
            _enter_phase("RELEASE", t)
        elif (c_fix == 0 and c_mov == 0) and peg[2] < 0.030 and math.hypot(peg[0] - socket[0], peg[1] - socket[1]) < 0.003:
            _S.retract_z = ee[2]
            _enter_phase("RETRACT", t)
        else:
            # Rim catch detection: peg bottom stuck on top of socket (peg_z ~ 0.045)
            rim_stuck = peg[2] > 0.039 and (peg[2] - _S.insert_z) > 0.0032
            if rim_stuck:
                _S.stuck_t += dt
                # Do not wind up downward target
                _S.insert_z = max(_S.insert_z, peg[2] - 0.0035)
                _S.dither_phase += 8.0 * dt
            else:
                _S.stuck_t = max(0.0, _S.stuck_t - 2.0 * dt)
                # Descend slower near the rim entry (0.038..0.050), steady inside hole
                vz = 0.022 if peg[2] > 0.038 else 0.030
                _S.insert_z = max(0.0245, _S.insert_z - vz * dt)

            # Blend XY reference from peg_bottom (at rim entry) to peg center (inside hole)
            alpha = max(0.0, min(1.0, (peg[2] - 0.030) / 0.008))
            peg_ref_xy = alpha * peg_bottom[:2] + (1.0 - alpha) * peg[:2]

            # Tiny micro-search if stuck on rim
            dither_xy = np.zeros(2, dtype=float)
            if rim_stuck and _S.stuck_t > 0.12:
                rad = min(0.0008, 0.0003 + 0.0005 * _S.stuck_t)
                dither_xy = np.array([rad * math.cos(_S.dither_phase), rad * math.sin(_S.dither_phase)])

            err_xy = socket[:2] + dither_xy - peg_ref_xy
            err_z = _S.insert_z - peg[2]
            err_yaw = _wrap_90(sock_yaw - peg_yaw)

            # Soften XY/yaw gains once peg is guided inside the hole walls (peg_z < 0.038)
            in_hole = peg[2] < 0.038
            ki_xy = 0.7 if in_hole else 2.0
            kp_xy = 0.20 if in_hole else 0.42
            kyaw = 0.8 if in_hole else 2.0

            _S.jaw_yaw_cmd += max(-0.015, min(0.015, kyaw * err_yaw * dt))
            q0_sock = -math.atan2(socket[1], socket[0] - _SHOULDER_X)
            q4_min_jy = _Q_MIN[4] + 0.06 - q0_sock - _WRIST_ROLL_OFFSET
            q4_max_jy = _Q_MAX[4] - 0.06 - q0_sock - _WRIST_ROLL_OFFSET
            _S.jaw_yaw_cmd = max(q4_min_jy, min(q4_max_jy, _S.jaw_yaw_cmd))

            c_y, s_y = math.cos(_S.jaw_yaw_cmd), math.sin(_S.jaw_yaw_cmd)
            R_g_des = np.array([[c_y, -s_y, 0.0], [s_y, c_y, 0.0], [0.0, 0.0, 1.0]], dtype=float)
            des_peg = np.array([socket[0] + dither_xy[0], socket[1] + dither_xy[1], _S.insert_z], dtype=float)
            target_ee = des_peg - R_g_des @ _S.p_peg_in_g

            err_vec = np.array([err_xy[0], err_xy[1], err_z], dtype=float)
            _S.ee_int = np.clip(_S.ee_int + np.array([ki_xy, ki_xy, 1.6]) * err_vec * dt, -0.025, 0.025)
            ik_q, _ = _solve_ik(
                target_ee + _S.ee_int + np.array([kp_xy, kp_xy, 0.30]) * err_vec,
                _S.jaw_yaw_cmd,
                desired_pitch=math.pi / 2.0,
                max_q3=1.59,
            )
            if ik_q is not None:
                q_goal_5 = ik_q

            if _S.stuck_t > 0.75 and _S.insert_retries < 4:
                _S.insert_retries += 1
                _S.align_ok_t = 0.0
                _enter_phase("ALIGN", t)
            elif _S.insert_ok_t >= 0.14 or (_S.insert_z <= 0.0247 and peg[2] <= 0.0285 and elapsed > 1.2) or elapsed > 3.0:
                ee_fk, _ = _fk(_S.q_cmd[:5])
                _S.ee_int = np.clip(ee_fk - ee, -0.025, 0.025)
                _S.release_ee_base = ee.copy()
                _S.release_shift = 0.0
                _S.release_shift_t = 0.0
                _enter_phase("RELEASE", t)

    elif _S.phase == "RELEASE":
        arm_vmax = 0.9
        grip_vmax = 1.25
        grip_target = 52.0
        _S.grip_cmd = grip_target
        jdir = _jaw_dir(_S.jaw_yaw_cmd)

        # Once moving jaw has opened clear of peg, gently pull fixed jaw away (-jdir) by 6.5 mm
        if q_norm[5] > 32.0 or elapsed > 0.45:
            _S.release_shift_t += dt
            if c_peg_any > 0 or _S.release_shift < 0.0055:
                _S.release_shift = min(0.0075, _S.release_shift + 0.025 * dt)

        target_ee = _S.release_ee_base.copy()
        target_ee[0] -= _S.release_shift * jdir[0]
        target_ee[1] -= _S.release_shift * jdir[1]

        err_ee = target_ee - ee
        _S.ee_int = np.clip(_S.ee_int + 1.2 * err_ee * dt, -0.025, 0.025)
        ik_q, _ = _solve_ik(target_ee + _S.ee_int, _S.jaw_yaw_cmd, desired_pitch=math.pi / 2.0, max_q3=1.59)
        if ik_q is not None:
            q_goal_5 = ik_q

        if (
            q_norm[5] > 42.0
            and _S.release_shift >= 0.005
            and (c_peg_any == 0 or _S.release_shift_t > 0.40)
        ) or elapsed > 1.3:
            _S.retract_z = ee[2]
            _enter_phase("RETRACT", t)

    elif _S.phase == "RETRACT":
        arm_vmax = 1.3
        grip_vmax = 1.2
        grip_target = 52.0
        _S.grip_cmd = grip_target
        jdir = _jaw_dir(_S.jaw_yaw_cmd)

        _S.retract_z = min(0.095, _S.retract_z + 0.085 * dt)
        target_ee = np.array(
            [
                _S.release_ee_base[0] - _S.release_shift * jdir[0],
                _S.release_ee_base[1] - _S.release_shift * jdir[1],
                _S.retract_z,
            ],
            dtype=float,
        )
        err_ee = target_ee - ee
        _S.ee_int = np.clip(_S.ee_int + 0.8 * err_ee * dt, -0.025, 0.025)
        ik_q, _ = _solve_ik(target_ee + _S.ee_int, _S.jaw_yaw_cmd, desired_pitch=math.pi / 2.0, max_q3=1.56)
        if ik_q is not None:
            q_goal_5 = ik_q

        if (ee[2] > 0.082 and c_peg_any == 0 and c_sock_any == 0) or elapsed > 1.5:
            _S.hold_q = _S.q_cmd.copy()
            _S.hold_t = 0.0
            _enter_phase("HOLD", t)

    elif _S.phase == "HOLD":
        arm_vmax = 0.5
        grip_vmax = 0.5
        q_goal_5 = _S.hold_q[:5].copy()
        grip_target = 52.0
        _S.hold_t += dt

        # If peg is still upright but not in the hole and time remains, retry!
        in_hole_ok = (
            peg_tilt_cos > 0.98
            and abs(peg[2] - 0.025) < 0.003
            and math.hypot(peg[0] - socket[0], peg[1] - socket[1]) < 0.003
        )
        if (not in_hole_ok) and _S.hold_t > 0.8 and t < 13.5 and peg_tilt_cos > 0.88:
            _S.jaw_yaw_grasp = _choose_grasp_yaw(peg, peg_yaw, socket, sock_yaw)
            _S.ee_int[:] = 0.0
            _enter_phase("PRE_GRASP", t)

    elif _S.phase == "RECOVER":
        # Open gripper, lift safely clear of peg/socket, then re-plan PRE_GRASP
        arm_vmax = 1.35
        grip_vmax = 1.35
        grip_target = 52.0
        _S.grip_cmd = grip_target
        target_ee = np.array([ee[0], ee[1], max(_S.recover_z, 0.082)], dtype=float)
        ik_q, _ = _solve_ik(target_ee, _S.jaw_yaw_cmd, desired_pitch=math.pi / 2.0, max_q3=1.56)
        if ik_q is not None:
            q_goal_5 = ik_q

        if (q_norm[5] > 42.0 and ee[2] > 0.075) or elapsed > 1.2:
            _S.jaw_yaw_grasp = _choose_grasp_yaw(peg, peg_yaw, socket, sock_yaw)
            _S.ee_int[:] = 0.0
            _enter_phase("PRE_GRASP", t)

    return _step_rate_limited(
        q_goal_5,
        grip_target,
        q_norm,
        qd,
        dt,
        arm_vmax=arm_vmax,
        grip_vmax=grip_vmax,
    )
