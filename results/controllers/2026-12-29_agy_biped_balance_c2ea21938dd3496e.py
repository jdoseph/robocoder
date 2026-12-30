import math

L1 = 0.30
L2 = 0.30

_state = {}


def _clip(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else (hi if x > hi else x)


def _smoothstep(s: float) -> float:
    s = _clip(s, 0.0, 1.0)
    return s * s * (3.0 - 2.0 * s)


def _smoothstep_dot(s: float) -> float:
    if s <= 0.0 or s >= 1.0:
        return 0.0
    return 6.0 * s * (1.0 - s)


def _leg_fk(theta0: float, q_hip_c: float, q_knee_c: float) -> tuple[float, float]:
    """Forward kinematics in canonical +y coordinates.
    Returns (x_ankle - x_hip, z_ankle - z_hip).
    """
    th1 = theta0 + q_hip_c
    th2 = th1 + q_knee_c
    x_a = -L1 * math.sin(th1) - L2 * math.sin(th2)
    z_a = -L1 * math.cos(th1) - L2 * math.cos(th2)
    return x_a, z_a


def _leg_ik(
    dx: float, dz: float, theta0_ref: float = 0.0, foot_pitch_des: float = 0.0
) -> tuple[float, float, float]:
    """2-link inverse kinematics in canonical +y coordinates.
    dx = x_ankle - x_hip, dz = z_ankle - z_hip (< 0).
    Returns (q_hip_c, q_knee_c, q_ankle_c).
    """
    r = math.hypot(dx, dz)
    r_max = 0.594
    r_min = 0.25
    if r > r_max:
        scale = r_max / r
        dx *= scale
        dz *= scale
        r = r_max
    elif r < r_min:
        scale = r_min / max(r, 1e-6)
        dx *= scale
        dz *= scale
        r = r_min

    cos_g = _clip(r / (L1 + L2), -1.0, 1.0)
    gamma = math.acos(cos_g)
    phi = math.atan2(-dx, -dz)
    th1 = phi - gamma
    th2 = phi + gamma
    q_hip_c = th1 - theta0_ref
    q_knee_c = 2.0 * gamma
    q_ankle_c = foot_pitch_des - th2
    return q_hip_c, q_knee_c, q_ankle_c


def _pack_cmd(
    u_l_c: tuple[float, float, float],
    u_r_c: tuple[float, float, float],
    s_hip: float,
    s_ankle: float,
) -> list[float]:
    return [
        _clip(s_hip * u_l_c[0], -1.2, 1.2),
        _clip(u_l_c[1], 0.0, 2.4),
        _clip(s_ankle * u_l_c[2], -0.8, 0.8),
        _clip(s_hip * u_r_c[0], -1.2, 1.2),
        _clip(u_r_c[1], 0.0, 2.4),
        _clip(s_ankle * u_r_c[2], -0.8, 0.8),
    ]


def reset(seed: int) -> None:
    _state.clear()
    _state.update(
        {
            "last_t": -1.0,
            "phase": "id",
            "id_step": 0,
            "s_hip": 1.0,
            "s_ankle": 1.0,
            "z_off": 0.05,
            "vx_0": 0.0,
            "pr_0": 0.0,
            "dvx_base": 0.0,
            "dpr_base": 0.0,
            "vx_prev": 0.0,
            "pr_prev": 0.0,
            "t_phase": 0.0,
            "D_x": 0.0,
            "x_h0": 0.0,
            "dz0": -0.540,
            "x_h_last": 0.0,
        }
    )


def control(obs: dict, t: float) -> list[float]:
    if not _state or t < _state["last_t"] - 1e-9:
        reset(0)
    _state["last_t"] = t

    torso_h = float(obs["torso_height"])
    pitch = float(obs["torso_pitch"])
    pitch_rate = float(obs["torso_pitch_rate"])
    vx = float(obs["torso_vel"][0])
    vz = float(obs["torso_vel"][1])
    q = obs["q"]
    fc_l = bool(obs["foot_contact"][0])
    fc_r = bool(obs["foot_contact"][1])

    # ------------------------------------------------------------------
    # Phase 0: 3-step micro-probe to identify hip and ankle joint signs
    # ------------------------------------------------------------------
    if _state["phase"] == "id":
        step = _state["id_step"]
        if step == 0:
            if not (fc_l and fc_r):
                return [0.0] * 6
            _state["z_off"] = _clip(torso_h - 0.60, 0.01, 0.09)
            _state["vx_0"] = vx
            _state["pr_0"] = pitch_rate
            _state["id_step"] = 1
            return [0.0] * 6
        elif step == 1:
            _state["dvx_base"] = vx - _state["vx_0"]
            _state["dpr_base"] = pitch_rate - _state["pr_0"]
            _state["vx_prev"] = vx
            _state["pr_prev"] = pitch_rate
            _state["id_step"] = 2
            # Gentle ankle probe: 4 N*m per ankle (8 N*m total < 15.6 N*m tip limit)
            return [0.0, 0.0, 0.02, 0.0, 0.0, 0.02]
        elif step == 2:
            dvx_ank = (vx - _state["vx_prev"]) - _state["dvx_base"]
            if abs(dvx_ank) > 1e-5:
                _state["s_ankle"] = 1.0 if dvx_ank < 0.0 else -1.0
            _state["pr_prev"] = pitch_rate
            _state["id_step"] = 3
            # Gentle hip probe: 2.4 N*m per hip (4.8 N*m total on torso)
            return [0.012, 0.0, 0.0, 0.012, 0.0, 0.0]
        else:
            dpr_hip = (pitch_rate - _state["pr_prev"]) - _state["dpr_base"]
            if abs(dpr_hip) > 1e-5:
                _state["s_hip"] = 1.0 if dpr_hip < 0.0 else -1.0
            _state["phase"] = "crouch"
            _state["t_phase"] = t

    s_hip = _state["s_hip"]
    s_ankle = _state["s_ankle"]
    z_off = _state["z_off"]

    # Current ankle positions relative to hip in canonical +y coordinates
    x_aL, z_aL = _leg_fk(pitch, s_hip * float(q[0]), float(q[1]))
    x_aR, z_aR = _leg_fk(pitch, s_hip * float(q[3]), float(q[4]))

    # ------------------------------------------------------------------
    # Phase 1: Smooth micro-crouch to prepare for single-support step
    # ------------------------------------------------------------------
    if _state["phase"] == "crouch":
        T_crouch = 0.22
        s = _clip((t - _state["t_phase"]) / T_crouch, 0.0, 1.0)
        p = _smoothstep(s)
        dz_des = -0.594 + (-0.540 - (-0.594)) * p

        x_h = -0.5 * (x_aL + x_aR)
        _state["x_h_last"] = x_h

        u_l = list(_leg_ik(0.0, dz_des, theta0_ref=0.0))
        u_r = list(_leg_ik(0.0, dz_des, theta0_ref=0.0))

        du_hip = _clip(0.35 * pitch + 0.012 * pitch_rate, -0.20, 0.20)
        du_ank = _clip(0.60 * x_h + 0.20 * vx, -0.14, 0.14)
        u_l[0] += du_hip
        u_r[0] += du_hip
        u_l[2] += du_ank
        u_r[2] += du_ank

        if s >= 1.0:
            _state["phase"] = "step"
            _state["t_phase"] = t

        return _pack_cmd(tuple(u_l), tuple(u_r), s_hip, s_ankle)

    # ------------------------------------------------------------------
    # Phase 2: Step right foot forward into a wide A-frame split stance
    # ------------------------------------------------------------------
    if _state["phase"] == "step":
        T_step = 0.64
        dt_p = t - _state["t_phase"]
        s = _clip(dt_p / T_step, 0.0, 1.0)
        extra_drop = min(0.03, 0.08 * max(0.0, dt_p - T_step))

        s_x = _clip((s - 0.14) / 0.72, 0.0, 1.0)
        p_x = _smoothstep(s_x)
        dp_x = _smoothstep_dot(s_x) / (0.72 * T_step)

        x_h_des = 0.065 * p_x
        vx_des = 0.065 * dp_x
        dx_R_des = 0.225 * p_x

        # Left (stance) leg
        z_target = z_off + 0.540
        sag_ff = 0.008 * _smoothstep(s / 0.15)
        dz_corr = _clip(0.35 * (z_target - torso_h) - 0.025 * vz + sag_ff, -0.02, 0.030)
        dz_L = -0.540 - dz_corr
        u_l = list(_leg_ik(-x_h_des, dz_L, theta0_ref=0.0))

        x_h_meas = -x_aL
        e_x = x_h_meas - x_h_des
        x_com_L = 0.87 * x_h_des + 0.13 * dx_R_des
        du_ank_L = _clip(
            0.50 * x_com_L + 0.75 * e_x + 0.24 * (vx - vx_des), -0.18, 0.18
        )
        du_hip_L = _clip(0.40 * pitch + 0.012 * pitch_rate, -0.20, 0.20)
        u_l[0] += du_hip_L
        u_l[2] += du_ank_L

        # Right (swing) leg: lift cleanly, advance, plant flat
        sin_s = max(0.0, math.sin(math.pi * s))
        lift = 0.065 * (sin_s ** 1.5)
        td_push = 0.006 * max(0.0, (s - 0.86) / 0.14) + extra_drop
        dz_R = -0.540 + lift - td_push
        u_r = list(_leg_ik(dx_R_des, dz_R, theta0_ref=pitch, foot_pitch_des=0.0))

        if (s >= 0.88 and fc_r) or dt_p >= 0.90:
            _state["D_x"] = _clip(x_aR - x_aL, 0.0, 0.38)
            _state["x_h0"] = -0.5 * (x_aL + x_aR)
            _state["dz0"] = -0.540
            _state["x_h_last"] = _state["x_h0"]
            _state["phase"] = "center"
            _state["t_phase"] = t

        return _pack_cmd(tuple(u_l), tuple(u_r), s_hip, s_ankle)

    # ------------------------------------------------------------------
    # Phase 3 & 4: Center weight in split stance and hold braced balance
    # ------------------------------------------------------------------
    D_x = _state["D_x"]
    if _state["phase"] == "brace" and fc_l and fc_r and abs(vx) < 0.08 and abs(pitch_rate) < 0.3:
        D_x_meas = _clip(x_aR - x_aL, 0.0, 0.38)
        D_x = 0.96 * D_x + 0.04 * D_x_meas
        _state["D_x"] = D_x

    d_half = 0.5 * D_x
    dz_braced = -min(0.570, math.sqrt(max(0.25, 0.588 * 0.588 - d_half * d_half)))

    if _state["phase"] == "center":
        T_center = 0.45
        s = _clip((t - _state["t_phase"]) / T_center, 0.0, 1.0)
        p = _smoothstep(s)
        x_h_des = _state["x_h0"] * (1.0 - p)
        vx_des = -_state["x_h0"] * _smoothstep_dot(s) / T_center
        dz_nom = _state["dz0"] + (dz_braced - _state["dz0"]) * p
        if s >= 1.0:
            _state["phase"] = "brace"
    else:
        x_h_des = 0.0
        vx_des = 0.0
        dz_nom = dz_braced

    # Smooth hip horizontal position relative to support center (no jumps if a foot unloads)
    if fc_l and fc_r:
        x_h = -0.5 * (x_aL + x_aR)
    elif fc_r:
        x_h = d_half - x_aR
    elif fc_l:
        x_h = -d_half - x_aL
    else:
        x_h = _state["x_h_last"]
    _state["x_h_last"] = x_h

    e_x = x_h - x_h_des
    e_vx = vx - vx_des

    # Height regulation
    z_target = z_off + (-dz_nom)
    dz_corr = _clip(0.35 * (z_target - torso_h) - 0.030 * vz, -0.025, 0.035)
    dz_cmd = dz_nom - dz_corr

    # Cartesian horizontal damping + centering via IK
    dx_shift = _clip(0.15 * e_x + 0.035 * e_vx, -0.06, 0.06)
    dx_L = -d_half - x_h_des + dx_shift
    dx_R = +d_half - x_h_des + dx_shift

    u_l = list(_leg_ik(dx_L, dz_cmd, theta0_ref=0.0, foot_pitch_des=0.0))
    u_r = list(_leg_ik(dx_R, dz_cmd, theta0_ref=0.0, foot_pitch_des=0.0))

    # Torso upright stabilization (gentle on top of 500 Hz native hip PD)
    du_hip = _clip(0.40 * pitch + 0.012 * pitch_rate, -0.25, 0.25)
    # Ankle CoP balance feedback
    du_ank = _clip(0.80 * e_x + 0.25 * e_vx, -0.25, 0.25)

    u_l[0] += du_hip
    u_r[0] += du_hip
    u_l[2] += du_ank
    u_r[2] += du_ank

    return _pack_cmd(tuple(u_l), tuple(u_r), s_hip, s_ankle)
