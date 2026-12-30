import math
import numpy as np

# MJCF joint limits in radians for the 5 arm joints:
# shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll
LO_RAD = np.array([-1.91986, -1.74533, -1.69, -1.658063, -2.743847], dtype=float)
HI_RAD = np.array([1.91986, 1.74533, 1.69, 1.658063, 2.841206], dtype=float)
RANGE_RAD = HI_RAD - LO_RAD
RAD_PER_NORM = RANGE_RAD / 200.0

# Soft joint bounds in radians (corresponding to [-98.5, 98.5] normalized)
Q_MIN_RAD = LO_RAD + 0.0075 * RANGE_RAD
Q_MAX_RAD = HI_RAD - 0.0075 * RANGE_RAD

# Base mobility weights for weighted DLS (keep wrist_roll helpful near overhead singularities)
BASE_WEIGHTS = np.array([1.0, 1.0, 1.0, 1.0, 0.8], dtype=float)

# Module-level episode state
_state = None


def reset(seed: int) -> None:
    global _state
    _state = None


def _wrap_pi(angle: float) -> float:
    return (angle + math.pi) % (2.0 * math.pi) - math.pi


def _norm_to_rad(q_norm: np.ndarray) -> np.ndarray:
    return LO_RAD + (q_norm + 100.0) / 200.0 * RANGE_RAD


def _rad_to_norm_i(rad: float, idx: int) -> float:
    return 200.0 * (rad - LO_RAD[idx]) / RANGE_RAD[idx] - 100.0


def _solve_weighted_dls_svd(
    J: np.ndarray,
    v_des: np.ndarray,
    qd_null: np.ndarray,
    w: np.ndarray,
) -> np.ndarray:
    """Weighted damped least-squares via SVD with exact orthogonal nullspace projection.

    Using exact right-singular-vector projection (I - V_r^T V_r) ensures that qd_null
    NEVER leaks into task space even near singularities where damping is active.
    """
    s_w = np.sqrt(np.maximum(w, 0.0))
    J_w = J * s_w[None, :]

    U, sv, Vt = np.linalg.svd(J_w, full_matrices=False)
    s_min = float(sv[-1]) if sv.size > 0 else 0.0

    # Gentle adaptive damping: protects exact singularities without stalling near overhead
    lam_min = 0.008
    lam_max = 0.022
    s_thresh = 0.032
    if s_min >= s_thresh:
        lam = lam_min
    else:
        ratio = 1.0 - s_min / s_thresh
        lam = math.sqrt(
            lam_min * lam_min + (lam_max * lam_max - lam_min * lam_min) * ratio * ratio
        )

    # Damped pseudoinverse solution in weighted coordinates
    ut_v = U.T @ v_des
    gains = sv / (sv * sv + lam * lam)
    y_task = Vt.T @ (gains * ut_v)
    qd_task = s_w * y_task

    # Exact orthogonal nullspace projection in weighted coordinates
    y_null = np.zeros(5, dtype=float)
    nz = s_w > 1e-6
    y_null[nz] = qd_null[nz] / s_w[nz]

    active = sv > 1e-4
    if np.any(active):
        Vt_act = Vt[active, :]
        y_ns = y_null - Vt_act.T @ (Vt_act @ y_null)
    else:
        y_ns = y_null
    qd_ns = s_w * y_ns

    return qd_task + qd_ns


def _estimate_pan_geometry(obs: dict) -> dict:
    """Infer exact shoulder_pan axis (x_pan, y_pan), rotation sign, and target pan angles."""
    q_rad = np.asarray(obs["q_rad"][:5], dtype=float)
    ee = np.asarray(obs["ee"], dtype=float)
    target = np.asarray(obs["target"], dtype=float)
    J = np.asarray(obs["ee_jac"], dtype=float).reshape(3, 5)

    j0 = J[:, 0]
    j0_xy = math.hypot(float(j0[0]), float(j0[1]))
    valid = j0_xy > 0.05 and abs(float(j0[2])) < 0.05

    if valid:
        # At t=0 the arm starts near q=0 (extended forward, ee[0] - x_pan > 0)
        # J[:, 0] = (0, 0, s_z) x (ee - p_pan) = (-s_z*(ee[1]-y_pan), s_z*(ee[0]-x_pan), 0)
        s_z = 1.0 if float(j0[1]) >= 0.0 else -1.0
        x_pan = float(ee[0]) - s_z * float(j0[1])
        y_pan = float(ee[1]) + s_z * float(j0[0])
        phi_e0 = math.atan2(float(ee[1]) - y_pan, float(ee[0]) - x_pan)
        phi_zero = _wrap_pi(phi_e0 - s_z * float(q_rad[0]))
        if abs(phi_zero) > 0.30:
            phi_zero = 0.0
    else:
        s_z = -1.0
        x_pan = 0.038
        y_pan = 0.0
        phi_zero = 0.0

    dx_t = float(target[0]) - x_pan
    dy_t = float(target[1]) - y_pan
    r_t = math.hypot(dx_t, dy_t)
    phi_t = math.atan2(dy_t, dx_t)

    q_pan_fwd = _wrap_pi(s_z * (phi_t - phi_zero))
    q_pan_back = _wrap_pi(s_z * (phi_t + math.pi - phi_zero))

    # Choose the natural branch (smaller pan angle)
    use_back = (dx_t < -0.015 and r_t > 0.015 and float(target[2]) > 0.20) or (
        abs(q_pan_fwd) > 1.50 and r_t > 0.015 and float(target[2]) > 0.20
    )
    q_pan_pref = q_pan_back if abs(q_pan_back) < abs(q_pan_fwd) else q_pan_fwd

    return {
        "x_pan": x_pan,
        "y_pan": y_pan,
        "dx_t": dx_t,
        "dy_t": dy_t,
        "r_t": r_t,
        "q_pan_fwd": q_pan_fwd,
        "q_pan_back": q_pan_back,
        "q_pan_pref": q_pan_pref,
        "use_back": use_back,
    }


def _init_state(obs: dict, t: float) -> dict:
    q_rad = np.asarray(obs["q_rad"][:5], dtype=float).copy()
    ee = np.asarray(obs["ee"], dtype=float)
    target = np.asarray(obs["target"], dtype=float)
    dist = float(np.linalg.norm(target - ee))
    geom = _estimate_pan_geometry(obs)

    pan_back_norm = float(np.clip(_rad_to_norm_i(geom["q_pan_back"], 0), -75.0, 75.0))
    stage_target_norm = np.array([pan_back_norm, -44.0, -36.0, -20.0, 0.0], dtype=float)

    return {
        "q_ref_rad": q_rad,
        "v_prev": np.zeros(5, dtype=float),
        "gripper_ref": float(np.clip(obs["q"][5], 0.0, 100.0)),
        "prev_t": float(t),
        "geom": geom,
        "in_stage": bool(geom["use_back"] and dist > 0.08),
        "used_back_stage": bool(geom["use_back"] and dist > 0.08),
        "stage_target_rad": _norm_to_rad(stage_target_norm),
        "stage_until": float(t) + 0.85,
        "best_dist": dist,
        "last_progress_t": float(t),
        "jam_time": 0.0,
        "in_recovery": False,
        "recovery_until": -1.0,
        "recovery_count": 0,
        "recovery_target_rad": _norm_to_rad(np.zeros(5, dtype=float)),
        "post_recovery_bias_until": -1.0,
        "post_recovery_bias_norm": np.zeros(5, dtype=float),
        "holding": False,
    }


def _build_recovery_candidates(geom: dict, used_back_stage: bool) -> list[np.ndarray]:
    pan_fwd_n = float(np.clip(_rad_to_norm_i(geom["q_pan_fwd"], 0), -82.0, 82.0))
    pan_back_n = float(np.clip(_rad_to_norm_i(geom["q_pan_back"], 0), -75.0, 75.0))

    cand_back_1 = np.array([pan_back_n, -46.0, -40.0, -22.0, 0.0], dtype=float)
    cand_back_2 = np.array([pan_back_n, -62.0, -20.0, -35.0, 0.0], dtype=float)
    cand_back_3 = np.array([pan_back_n, -25.0, -58.0, -15.0, 0.0], dtype=float)
    cand_fwd_high = np.array([pan_fwd_n, -25.0, 15.0, 10.0, 0.0], dtype=float)
    cand_fwd_tuck = np.array([pan_fwd_n, -42.0, 52.0, -15.0, 0.0], dtype=float)
    cand_fwd_low = np.array([pan_fwd_n, 22.0, -42.0, 22.0, 0.0], dtype=float)

    # Strictly behind pan axis: forward pan is unreachable, explore backward-branch postures
    if abs(geom["q_pan_fwd"]) > 1.75:
        if used_back_stage:
            return [cand_back_2, cand_back_3, cand_back_1, cand_fwd_high]
        return [cand_back_1, cand_back_2, cand_back_3, cand_fwd_high]

    if used_back_stage:
        return [cand_fwd_high, cand_back_2, cand_fwd_tuck, cand_fwd_low]

    if geom["use_back"] or abs(geom["q_pan_fwd"]) > 1.45:
        return [cand_back_1, cand_fwd_high, cand_fwd_tuck, cand_fwd_low]
    return [cand_fwd_high, cand_fwd_tuck, cand_back_1, cand_fwd_low]


def control(obs: dict, t: float) -> list[float]:
    global _state

    t = float(t)
    if _state is None or t <= 1e-9 or t < _state["prev_t"] - 1e-9:
        _state = _init_state(obs, t)
        dt = 0.02
    else:
        dt = float(np.clip(t - _state["prev_t"], 0.005, 0.05))
    _state["prev_t"] = t

    q_norm = np.asarray(obs["q"][:5], dtype=float)
    q_rad = np.asarray(obs["q_rad"][:5], dtype=float)
    qd = np.asarray(obs["qd"][:5], dtype=float)
    ee = np.asarray(obs["ee"], dtype=float)
    ee_vel = np.asarray(obs["ee_vel"], dtype=float)
    target = np.asarray(obs["target"], dtype=float)
    J = np.asarray(obs["ee_jac"], dtype=float).reshape(3, 5)

    e = target - ee
    dist = float(np.linalg.norm(e))
    ee_speed = float(np.linalg.norm(ee_vel))
    geom = _state["geom"]

    q_ref_rad = _state["q_ref_rad"]
    v_prev = _state["v_prev"]

    # 1. Check initial backward-branch staging completion
    if _state["in_stage"]:
        pan_err = abs(float(q_rad[0]) - float(_state["stage_target_rad"][0]))
        if (
            t >= _state["stage_until"]
            or dist < 0.06
            or (pan_err < 0.22 and q_norm[1] < -25.0 and q_norm[2] < -15.0)
        ):
            _state["in_stage"] = False
            _state["best_dist"] = dist
            _state["last_progress_t"] = t
            _state["jam_time"] = 0.0

    # 2. Check active recovery completion
    if _state["in_recovery"]:
        err_rec = _state["recovery_target_rad"] - q_rad
        if t >= _state["recovery_until"] or float(np.linalg.norm(err_rec)) < 0.18:
            _state["in_recovery"] = False
            _state["best_dist"] = dist
            _state["last_progress_t"] = t
            _state["jam_time"] = 0.0

    # 3. Progress tracking, physical-jam detection, and recovery trigger
    if not _state["in_stage"] and not _state["in_recovery"]:
        if dist < _state["best_dist"] - 0.004:
            _state["best_dist"] = dist
            _state["last_progress_t"] = t
            _state["jam_time"] = 0.0
        else:
            lead_norm = float(np.linalg.norm(q_ref_rad - q_rad))
            qd_norm = float(np.linalg.norm(qd))
            if dist > 0.018 and lead_norm > 0.040 and qd_norm < 0.12:
                _state["jam_time"] += dt
            else:
                _state["jam_time"] = max(0.0, _state["jam_time"] - dt)

            stalled = (t - _state["last_progress_t"]) > 0.52
            jammed = _state["jam_time"] > 0.28
            if dist > 0.018 and (stalled or jammed) and t < 4.75:
                _state["recovery_count"] += 1
                cands = _build_recovery_candidates(geom, _state["used_back_stage"])
                idx = (_state["recovery_count"] - 1) % len(cands)
                rec_norm = cands[idx]
                if float(np.linalg.norm(q_norm - rec_norm)) < 25.0:
                    idx = (idx + 1) % len(cands)
                    rec_norm = cands[idx]
                _state["recovery_target_rad"] = _norm_to_rad(rec_norm)
                _state["recovery_until"] = t + 0.60
                _state["post_recovery_bias_norm"] = rec_norm
                _state["post_recovery_bias_until"] = t + 1.40
                _state["in_recovery"] = True
                _state["holding"] = False
                _state["best_dist"] = dist
                _state["last_progress_t"] = t
                _state["jam_time"] = 0.0

    # 4. Compute desired joint velocities
    if _state["in_stage"]:
        qd_des = 3.2 * (_state["stage_target_rad"] - q_rad)
    elif _state["in_recovery"]:
        qd_des = 3.2 * (_state["recovery_target_rad"] - q_rad)
    else:
        # Hysteresis hold inside tight target sphere for rock-steady 0.5 s settle
        if _state["holding"]:
            if dist > 0.008:
                _state["holding"] = False
        else:
            if dist < 0.0035 and ee_speed < 0.02:
                _state["holding"] = True

        if _state["holding"]:
            qd_des = np.zeros(5, dtype=float)
        else:
            # Pure proportional task-space velocity (avoid high-freq ee_vel feedback at 50 Hz)
            kp_ee = 7.5
            v_ee_des = kp_ee * e

            # Smooth floor-clearance lift during longer transits when gripper is low
            alpha_floor = float(np.clip((dist - 0.035) / 0.035, 0.0, 1.0))
            if alpha_floor > 0.0 and ee[2] < 0.095:
                v_floor = alpha_floor * 0.14 * (0.095 - float(ee[2])) / 0.045
                if v_ee_des[2] < v_floor:
                    v_ee_des[2] = v_floor

            # Gentle upward arc if transiting low across the workspace
            alpha_arc = float(np.clip((dist - 0.14) / 0.08, 0.0, 1.0))
            if alpha_arc > 0.0 and ee[2] < 0.16 and target[2] < 0.16:
                v_arc = 0.12 * alpha_arc
                if v_ee_des[2] < v_arc:
                    v_ee_des[2] = v_arc

            v_ee_norm = float(np.linalg.norm(v_ee_des))
            v_ee_max = 0.48
            if v_ee_norm > v_ee_max:
                v_ee_des = v_ee_des * (v_ee_max / v_ee_norm)

            # Nullspace posture centering (completely off inside 0.035 m)
            alpha_null = float(np.clip((dist - 0.035) / (0.080 - 0.035), 0.0, 1.0))
            if t < _state["post_recovery_bias_until"] and dist > 0.04:
                q_bias_norm = _state["post_recovery_bias_norm"]
            else:
                q_bias_norm = np.zeros(5, dtype=float)
                if geom["r_t"] > 0.035:
                    pan_pref_n = float(
                        np.clip(_rad_to_norm_i(geom["q_pan_pref"], 0), -65.0, 65.0)
                    )
                    q_bias_norm[0] = pan_pref_n

            q_err_n = (q_norm - q_bias_norm) / 100.0
            qd_null = -0.65 * alpha_null * q_err_n * (1.0 + 3.0 * (q_err_n * q_err_n))

            # Active-set weighted DLS to stay comfortably away from joint limits
            w_eff = BASE_WEIGHTS.copy()
            qd_des = np.zeros(5, dtype=float)
            for _ in range(3):
                qd_des = _solve_weighted_dls_svd(J, v_ee_des, qd_null, w_eff)
                changed = False
                for i in range(5):
                    if q_norm[i] > 76.0 and qd_des[i] > 0.0:
                        factor = max(0.0, (96.0 - float(q_norm[i])) / 20.0) ** 2
                        new_w = float(BASE_WEIGHTS[i]) * factor
                        if new_w < w_eff[i] - 1e-9:
                            w_eff[i] = new_w
                            changed = True
                    elif q_norm[i] < -76.0 and qd_des[i] < 0.0:
                        factor = max(0.0, (96.0 + float(q_norm[i])) / 20.0) ** 2
                        new_w = float(BASE_WEIGHTS[i]) * factor
                        if new_w < w_eff[i] - 1e-9:
                            w_eff[i] = new_w
                            changed = True
                if not changed:
                    break

    # 5. Uniformly cap joint velocity to preserve task direction and stay well below 5 rad/s
    v_max = 2.2
    max_qd = float(np.max(np.abs(qd_des)))
    if max_qd > v_max:
        qd_des = qd_des * (v_max / max_qd)

    # Smooth acceleration limit
    a_max = 16.0
    max_dv = a_max * dt
    dv = np.clip(qd_des - v_prev, -max_dv, max_dv)
    qd_cmd = v_prev + dv
    _state["v_prev"] = qd_cmd

    # 6. Integrate position reference with anti-windup lead clamp
    if not _state["holding"]:
        q_ref_rad = q_ref_rad + qd_cmd * dt
        q_ref_rad = np.clip(q_ref_rad, Q_MIN_RAD, Q_MAX_RAD)
        q_ref_rad = np.clip(q_ref_rad, q_rad - 0.050, q_rad + 0.050)
        _state["q_ref_rad"] = q_ref_rad

    # Active joint-speed guard well below the 5.0 rad/s safety trip
    q_cmd_rad = q_ref_rad.copy()
    for i in range(5):
        speed = abs(float(qd[i]))
        if speed > 2.8:
            brake = min(1.0, (speed - 2.8) / 0.9)
            lead = float(q_cmd_rad[i] - q_rad[i])
            if lead * float(qd[i]) > 0.0:
                q_cmd_rad[i] = q_rad[i] + lead * (1.0 - brake)
            if speed > 3.7:
                q_cmd_rad[i] = q_rad[i] - math.copysign(
                    min(0.015, 0.01 * (speed - 3.7)), float(qd[i])
                )
                _state["q_ref_rad"][i] = q_rad[i]
                _state["v_prev"][i] = 0.0

    # Smoothly narrow gripper toward 12 (avoid jaw-on-jaw hard stop at 0) while approaching,
    # and freeze once near target so settling is completely undisturbed.
    grip_q = float(np.clip(obs["q"][5], 0.0, 100.0))
    grip_qd = float(obs["qd"][5])
    if dist > 0.06 and not _state["holding"] and abs(grip_qd) < 2.5:
        if _state["gripper_ref"] > 12.0:
            _state["gripper_ref"] = max(12.0, _state["gripper_ref"] - 0.8)
        _state["gripper_ref"] = float(
            np.clip(_state["gripper_ref"], grip_q - 4.0, grip_q + 4.0)
        )
    elif abs(grip_qd) >= 2.5:
        _state["gripper_ref"] = grip_q

    # Convert back to normalized space anchored at obs["q"]
    arm_norm = q_norm + (q_cmd_rad - q_rad) / RAD_PER_NORM
    arm_norm = np.clip(arm_norm, q_norm - 12.0, q_norm + 12.0)
    arm_norm = np.clip(arm_norm, -100.0, 100.0)

    return [
        float(arm_norm[0]),
        float(arm_norm[1]),
        float(arm_norm[2]),
        float(arm_norm[3]),
        float(arm_norm[4]),
        float(np.clip(_state["gripper_ref"], 0.0, 100.0)),
    ]
