import math

L_THIGH = 0.30
L_SHIN = 0.30
L_LEG = L_THIGH + L_SHIN

JOINT_LIMITS = [
    (-1.2, 1.2),  # hip_l
    (0.0, 2.4),   # knee_l
    (-0.8, 0.8),  # ankle_l
    (-1.2, 1.2),  # hip_r
    (0.0, 2.4),   # knee_r
    (-0.8, 0.8),  # ankle_r
]

_state = {}


def _clip(x: float, lo: float, hi: float) -> float:
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _smooth(s: float) -> float:
    s = _clip(s, 0.0, 1.0)
    return 0.5 * (1.0 - math.cos(math.pi * s))


def _leg_fk(theta: float, h: float, k: float) -> tuple[float, float]:
    """Hip-to-ankle (dx, dz) in world frame using canonical +y angles."""
    th1 = theta + h
    th2 = th1 + k
    dx = -L_THIGH * math.sin(th1) - L_SHIN * math.sin(th2)
    dz = -L_THIGH * math.cos(th1) - L_SHIN * math.cos(th2)
    return dx, dz


def _leg_ik(
    dx: float,
    dz: float,
    theta_torso: float = 0.0,
    theta_foot: float = 0.0,
    r_max: float = 0.596,
) -> tuple[float, float, float]:
    """2-link IK returning canonical +y angles (h, k, a) with k >= 0."""
    dz = min(dz, -0.10)
    r = math.hypot(dx, dz)
    if r > r_max:
        # Preserve dz where possible; clamp dx first, then scale if needed
        if abs(dz) < r_max:
            max_dx = math.sqrt(max(0.0, r_max * r_max - dz * dz))
            dx = _clip(dx, -max_dx, max_dx)
            r = math.hypot(dx, dz)
        else:
            scale = r_max / r
            dx *= scale
            dz *= scale
            r = r_max
    if r < 0.15:
        scale = 0.15 / max(r, 1e-6)
        dx *= scale
        dz *= scale
        r = 0.15

    cos_half_k = _clip(r / L_LEG, -1.0, 1.0)
    k = 2.0 * math.acos(cos_half_k)
    phi = math.atan2(-dx, -dz)
    h = phi - 0.5 * k - theta_torso
    a = theta_foot - phi - 0.5 * k
    return h, k, a


def _to_action(
    hl: float,
    kl: float,
    al: float,
    hr: float,
    kr: float,
    ar: float,
    s_h: float,
    s_a: float,
) -> list[float]:
    raw = [s_h * hl, kl, s_a * al, s_h * hr, kr, s_a * ar]
    out = []
    for val, (lo, hi) in zip(raw, JOINT_LIMITS):
        if not math.isfinite(val):
            val = 0.0
        out.append(float(_clip(val, lo, hi)))
    return out


def reset(seed: int = 0) -> None:
    _state.clear()
    _state["initialized"] = False
    _state["prev_t"] = -1.0
    _state["t0"] = 0.0
    _state["z_init"] = 0.65
    _state["z_ankle_offset"] = 0.05
    _state["s_a"] = 1.0
    _state["s_h"] = 1.0
    _state["p1_done"] = False
    _state["p2_done"] = False
    _state["theta_p1"] = 0.0
    _state["sum_vx_p1"] = 0.0
    _state["theta_p2"] = 0.0
    _state["q_p2"] = [0.0] * 6
    _state["p2_recorded"] = False
    _state["phase"] = "probe"
    _state["t_phase"] = 0.0
    _state["dx_l_start"] = 0.0
    _state["dx_r_start"] = 0.0
    _state["dz_l_start"] = -0.525
    _state["dz_r_start"] = -0.525
    _state["d_span"] = 0.30
    _state["td_count"] = 0


def control(obs: dict, t: float) -> list[float]:
    if not _state or not _state.get("initialized", False) or t < _state.get("prev_t", -1.0) - 1e-9:
        reset(0)
        _state["initialized"] = True
        _state["t0"] = float(t)
        z_init = float(obs["torso_height"])
        _state["z_init"] = z_init
        _state["z_ankle_offset"] = _clip(z_init - L_LEG, 0.02, 0.09)
        _state["theta_p1"] = float(obs["torso_pitch"])

    _state["prev_t"] = float(t)
    dt_ep = float(t) - _state["t0"]

    z_hip = float(obs["torso_height"])
    theta = float(obs["torso_pitch"])
    theta_dot = float(obs["torso_pitch_rate"])
    vx = float(obs["torso_vel"][0])
    vz = float(obs["torso_vel"][1])
    q = [float(x) for x in obs["q"]]
    fc_l = int(obs["foot_contact"][0])
    fc_r = int(obs["foot_contact"][1])

    s_a = _state["s_a"]
    s_h = _state["s_h"]
    z_off = _state["z_ankle_offset"]

    # --- Phase 0: Fast, safe online calibration of ankle and hip axis signs ---
    if _state["phase"] == "probe":
        if dt_ep < 0.015:
            _state["theta_p1"] = theta
            return [0.0] * 6

        # Probe 1: tiny ankle nudge to verify s_a
        if dt_ep < 0.115:
            _state["sum_vx_p1"] += vx
            return [0.0, 0.0, 0.03, 0.0, 0.0, 0.03]

        if not _state["p1_done"]:
            d_theta = theta - _state["theta_p1"]
            score_a = -d_theta - 0.10 * _state["sum_vx_p1"]
            _state["s_a"] = -1.0 if score_a < 0.0 else 1.0
            s_a = _state["s_a"]
            _state["p1_done"] = True

        # Settle 1 using identified s_a
        if dt_ep < 0.195:
            a_stab = _clip(0.30 * theta + 0.06 * vx, -0.06, 0.06)
            return _to_action(0.0, 0.0, a_stab, 0.0, 0.0, a_stab, 1.0, s_a)

        if not _state["p2_recorded"]:
            _state["theta_p2"] = theta
            _state["q_p2"] = list(q)
            _state["p2_recorded"] = True

        # Probe 2: tiny hip nudge to verify s_h
        if dt_ep < 0.275:
            return [0.05, 0.0, 0.0, 0.05, 0.0, 0.0]

        if not _state["p2_done"]:
            d_theta = theta - _state["theta_p2"]
            q_p2 = _state["q_p2"]
            d_qh = 0.5 * ((q[0] - q_p2[0]) + (q[3] - q_p2[3]))
            d_qk = 0.5 * ((q[1] - q_p2[1]) + (q[4] - q_p2[4]))
            d_qa = 0.5 * ((q[2] - q_p2[2]) + (q[5] - q_p2[5]))
            score_h = -(d_theta + d_qk + s_a * d_qa) * d_qh
            _state["s_h"] = -1.0 if score_h < 0.0 else 1.0
            s_h = _state["s_h"]
            _state["p2_done"] = True

        # Settle 2 upright before pre-crouch (straight legs, zero jump)
        if dt_ep < 0.355:
            h_fb = 0.35 * theta + 0.015 * theta_dot
            a_fb = _clip(0.25 * theta + 0.03 * theta_dot + 0.10 * vx, -0.06, 0.06)
            return _to_action(
                h_fb, 0.0, a_fb,
                h_fb, 0.0, a_fb,
                s_h, s_a,
            )

        _state["phase"] = "precrouch"
        _state["t_phase"] = dt_ep

    # Canonical current joint angles & measured hip-to-ankle positions
    hl_m, kl_m, al_m = s_h * q[0], q[1], s_a * q[2]
    hr_m, kr_m, ar_m = s_h * q[3], q[4], s_a * q[5]
    dx_l_m, dz_l_m = _leg_fk(theta, hl_m, kl_m)
    dx_r_m, dz_r_m = _leg_fk(theta, hr_m, kr_m)

    # --- Phase 1: Gentle pre-crouch (smooth joint-space ramp from straight legs) ---
    if _state["phase"] == "precrouch":
        dur = 0.26
        u = _smooth((dt_ep - _state["t_phase"]) / dur)
        dx_target = 0.02
        dz_target = -0.525
        h_end, k_end, a_end = _leg_ik(dx_target, dz_target, 0.0, 0.0, r_max=0.594)
        h_ik = h_end * u
        k_ik = k_end * u
        a_ik = a_end * u
        dx_des, _ = _leg_fk(0.0, h_ik, k_ik)

        x_err = dx_des - 0.5 * (dx_l_m + dx_r_m)
        h_fb = 0.40 * theta + 0.015 * theta_dot
        a_fb = _clip(0.40 * x_err + 0.10 * vx + 0.20 * theta + 0.025 * theta_dot, -0.08, 0.08)

        if dt_ep - _state["t_phase"] >= dur:
            _state["phase"] = "step"
            _state["t_phase"] = dt_ep

        return _to_action(
            h_ik + h_fb, k_ik, a_ik + a_fb,
            h_ik + h_fb, k_ik, a_ik + a_fb,
            s_h, s_a,
        )

    # --- Phase 2: Single-support step (left foot forward, right leg balances) ---
    if _state["phase"] == "step":
        dur = 0.44
        s = _clip((dt_ep - _state["t_phase"]) / dur, 0.0, 1.0)
        u_r = _smooth((s - 0.15) / 0.80)
        u_x = _smooth((s - 0.12) / 0.78)

        # Right (stance) leg: shift hip smoothly from -2 cm to +5 cm over right ankle
        dx_r_des = 0.02 - 0.07 * u_r
        dz_r_des = -0.525
        z_des = -dz_r_des + z_off
        dz_r_cmd = _clip(dz_r_des - 0.30 * (z_des - z_hip) + 0.02 * vz, -0.570, -0.505)

        hr_ik, kr_ik, ar_ik = _leg_ik(dx_r_des, dz_r_cmd, 0.0, 0.0, r_max=0.590)
        hr_fb = 0.40 * theta + 0.020 * theta_dot
        x_r_err = dx_r_des - dx_r_m
        ar_fb = _clip(
            0.40 * x_r_err + 0.14 * vx + 0.25 * theta + 0.03 * theta_dot,
            -0.08,
            0.08,
        )

        # Left (swing) leg: vertical liftoff, 7 cm clearance, reach +0.25 m, vertical landing
        dx_l_des = 0.02 + 0.23 * u_x
        lift = 0.070 * math.sin(math.pi * s)
        dz_l_des = dz_r_des + lift - 0.004 * (s ** 4)
        hl_ik, kl_ik, al_ik = _leg_ik(dx_l_des, dz_l_des, theta, 0.0, r_max=0.590)

        if s >= 1.0:
            _state["phase"] = "touchdown"
            _state["t_phase"] = dt_ep
            _state["td_count"] = 0

        return _to_action(
            hl_ik, kl_ik, al_ik,
            hr_ik + hr_fb, kr_ik, ar_ik + ar_fb,
            s_h, s_a,
        )

    # --- Phase 3: Ensure firm touchdown of left foot before centering ---
    if _state["phase"] == "touchdown":
        elapsed = dt_ep - _state["t_phase"]
        if fc_l == 1:
            _state["td_count"] += 1
        else:
            _state["td_count"] = 0

        dx_r_des = -0.05
        dz_r_des = -0.525 + 0.012 * _clip(elapsed / 0.16, 0.0, 1.0)
        z_des = -dz_r_des + z_off
        dz_r_cmd = _clip(dz_r_des - 0.25 * (z_des - z_hip) + 0.02 * vz, -0.560, -0.505)

        hr_ik, kr_ik, ar_ik = _leg_ik(dx_r_des, dz_r_cmd, 0.0, 0.0, r_max=0.590)
        hr_fb = 0.40 * theta + 0.018 * theta_dot
        x_r_err = dx_r_des - dx_r_m
        ar_fb = _clip(
            0.40 * x_r_err + 0.12 * vx + 0.25 * theta + 0.03 * theta_dot,
            -0.08,
            0.08,
        )

        dx_l_des = 0.25
        dz_l_des = dz_r_des - 0.004 - 0.008 * _clip(elapsed / 0.14, 0.0, 1.0)
        hl_ik, kl_ik, al_ik = _leg_ik(dx_l_des, dz_l_des, theta * 0.5, 0.0, r_max=0.590)

        if _state["td_count"] >= 2 or elapsed >= 0.20:
            _state["phase"] = "center"
            _state["t_phase"] = dt_ep
            _state["dx_l_start"] = dx_l_m
            _state["dx_r_start"] = dx_r_m
            _state["dz_l_start"] = _clip(dz_l_m, -0.56, -0.49)
            _state["dz_r_start"] = _clip(dz_r_m, -0.56, -0.49)
            _state["d_span"] = _clip(dx_l_m - dx_r_m, 0.12, 0.44)

        return _to_action(
            hl_ik, kl_ik, al_ik,
            hr_ik + hr_fb, kr_ik, ar_ik + ar_fb,
            s_h, s_a,
        )

    # --- Phase 4: Smoothly center hip into symmetric double-support split stance ---
    if _state["phase"] == "center":
        dur = 0.36
        u = _smooth((dt_ep - _state["t_phase"]) / dur)

        if fc_l == 1 and fc_r == 1 and abs(vx) < 0.25 and abs(theta) < 0.15:
            meas_span = _clip(dx_l_m - dx_r_m, 0.12, 0.44)
            _state["d_span"] = 0.85 * _state["d_span"] + 0.15 * meas_span

        d_span = _state["d_span"]
        half_span = 0.5 * d_span
        dz_target = -min(0.560, math.sqrt(max(0.25, 0.586 * 0.586 - half_span * half_span)))

        dx_l_des = _state["dx_l_start"] + (half_span - _state["dx_l_start"]) * u
        dx_r_des = _state["dx_r_start"] + (-half_span - _state["dx_r_start"]) * u
        dz_l_des = _state["dz_l_start"] + (dz_target - _state["dz_l_start"]) * u
        dz_r_des = _state["dz_r_start"] + (dz_target - _state["dz_r_start"]) * u

        dz_avg = 0.5 * (dz_l_des + dz_r_des)
        z_des = -dz_avg + z_off
        dz_fb = _clip(-0.30 * (z_des - z_hip) + 0.02 * vz, -0.03, 0.03)
        dz_l_cmd = _clip(dz_l_des + dz_fb, -0.585, -0.500)
        dz_r_cmd = _clip(dz_r_des + dz_fb, -0.585, -0.500)

        x_rel_err = 0.5 * ((dx_l_des - dx_l_m) + (dx_r_des - dx_r_m))
        x_yield = _clip(0.30 * x_rel_err - 0.02 * vx, -0.06, 0.06)

        hl_ik, kl_ik, al_ik = _leg_ik(dx_l_des - x_yield, dz_l_cmd, 0.0, 0.0, r_max=0.594)
        hr_ik, kr_ik, ar_ik = _leg_ik(dx_r_des - x_yield, dz_r_cmd, 0.0, 0.0, r_max=0.594)

        h_fb = 0.45 * theta + 0.015 * theta_dot
        a_fb = _clip(
            0.40 * x_rel_err + 0.12 * vx + 0.25 * theta + 0.03 * theta_dot,
            -0.10,
            0.10,
        )

        if dt_ep - _state["t_phase"] >= dur:
            _state["phase"] = "balance"
            _state["t_phase"] = dt_ep

        return _to_action(
            hl_ik + h_fb, kl_ik, al_ik + a_fb,
            hr_ik + h_fb, kr_ik, ar_ik + a_fb,
            s_h, s_a,
        )

    # --- Phase 5: Active double-support split-stance push-recovery balance ---
    if fc_l == 1 and fc_r == 1 and abs(vx) < 0.06 and abs(theta) < 0.06 and abs(theta_dot) < 0.15:
        meas_span = _clip(dx_l_m - dx_r_m, 0.12, 0.44)
        _state["d_span"] = 0.96 * _state["d_span"] + 0.04 * meas_span

    d_span = _state["d_span"]
    half_span = 0.5 * d_span
    dz_nom = -min(0.560, math.sqrt(max(0.25, 0.586 * 0.586 - half_span * half_span)))

    # Hip displacement relative to midpoint of the two ankles (+x = hip forward of midpoint)
    x_rel = -0.5 * (dx_l_m + dx_r_m)

    # Overdamped horizontal compliance + active velocity braking
    x_cmd = _clip(0.35 * x_rel - 0.025 * vx, -0.10, 0.10)

    # Height regulation (keep torso_height well above 0.50 m)
    z_des = -dz_nom + z_off
    dz_cmd = _clip(dz_nom - 0.30 * (z_des - z_hip) + 0.02 * vz, -0.585, -0.515)

    dx_l_cmd = half_span - x_cmd
    dx_r_cmd = -half_span - x_cmd

    hl_ik, kl_ik, al_ik = _leg_ik(dx_l_cmd, dz_cmd, 0.0, 0.0, r_max=0.594)
    hr_ik, kr_ik, ar_ik = _leg_ik(dx_r_cmd, dz_cmd, 0.0, 0.0, r_max=0.594)

    # Strong, well-damped upright torso pitch stabilization
    h_fb = 0.45 * theta + 0.015 * theta_dot

    # ZMP / ankle balance torque resisting tipping and horizontal velocity
    a_fb = _clip(
        0.50 * x_rel + 0.12 * vx + 0.25 * theta + 0.03 * theta_dot,
        -0.12,
        0.12,
    )

    return _to_action(
        hl_ik + h_fb, kl_ik, al_ik + a_fb,
        hr_ik + h_fb, kr_ik, ar_ik + a_fb,
        s_h, s_a,
    )
