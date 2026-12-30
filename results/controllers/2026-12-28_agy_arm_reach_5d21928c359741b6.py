import math

# Physical parameters from TASK.md
L1 = 0.5
L2 = 0.4
M1 = 1.0
M2 = 0.8
LC1 = 0.5 * L1
LC2 = 0.5 * L2
I1 = M1 * L1 * L1 / 12.0
I2 = M2 * L2 * L2 / 12.0
G = 9.81
B_DAMP = 0.5

TAU_MAX = 15.0
Q2_SAFE_MAX = 2.58
Q2_SAFE_MIN = 0.04
COS_Q2_MIN = math.cos(Q2_SAFE_MAX)
COS_Q2_MAX = math.cos(Q2_SAFE_MIN)

# Precomputed inertia and gravity constants
_A = M2 * L1 * LC2
_C1 = I1 + M1 * LC1 * LC1 + I2 + M2 * (L1 * L1 + LC2 * LC2)
_C2 = I2 + M2 * LC2 * LC2
_G1_COEFF = (M1 * LC1 + M2 * L1) * G
_G2_COEFF = M2 * LC2 * G

# Module-level episode state
_plan = None
_last_target = None
_q1_ref_prev = None
_int_ee = [0.0, 0.0]
_prev_t = None


def reset(seed: int) -> None:
    global _plan, _last_target, _q1_ref_prev, _int_ee, _prev_t
    _plan = None
    _last_target = None
    _q1_ref_prev = None
    _int_ee = [0.0, 0.0]
    _prev_t = None


def _wrap_pi(angle: float) -> float:
    return (angle + math.pi) % (2.0 * math.pi) - math.pi


def _fk(q1: float, q2: float) -> tuple[float, float]:
    return (
        L1 * math.cos(q1) + L2 * math.cos(q1 + q2),
        L1 * math.sin(q1) + L2 * math.sin(q1 + q2),
    )


def _ik_branch(x: float, z: float, branch: float, q1_near: float) -> tuple[float, float]:
    r2 = x * x + z * z
    c2 = (r2 - L1 * L1 - L2 * L2) / (2.0 * L1 * L2)
    c2 = max(COS_Q2_MIN, min(COS_Q2_MAX, c2))
    q2 = branch * math.acos(c2)
    theta = math.atan2(z, x)
    q1_raw = theta - math.atan2(L2 * math.sin(q2), L1 + L2 * math.cos(q2))
    q1 = q1_near + _wrap_pi(q1_raw - q1_near)
    return q1, q2


def _eval_bezier(
    p0: tuple[float, float],
    pm: tuple[float, float],
    pt: tuple[float, float],
    s: float,
) -> tuple[float, float, float, float, float, float]:
    u = 1.0 - s
    x = u * u * p0[0] + 2.0 * u * s * pm[0] + s * s * pt[0]
    z = u * u * p0[1] + 2.0 * u * s * pm[1] + s * s * pt[1]
    dx = 2.0 * u * (pm[0] - p0[0]) + 2.0 * s * (pt[0] - pm[0])
    dz = 2.0 * u * (pm[1] - p0[1]) + 2.0 * s * (pt[1] - pm[1])
    ddx = 2.0 * (p0[0] - 2.0 * pm[0] + pt[0])
    ddz = 2.0 * (p0[1] - 2.0 * pm[1] + pt[1])
    return x, z, dx, dz, ddx, ddz


def _inv_diff_kin(
    x: float,
    z: float,
    vx: float,
    vz: float,
    ax: float,
    az: float,
    branch: float,
    q1_near: float,
) -> tuple[float, float, float, float, float, float]:
    q1, q2 = _ik_branch(x, z, branch, q1_near)
    s1 = math.sin(q1)
    c1 = math.cos(q1)
    s2 = math.sin(q2)
    s12 = math.sin(q1 + q2)
    c12 = math.cos(q1 + q2)

    j11 = -L1 * s1 - L2 * s12
    j12 = -L2 * s12
    j21 = L1 * c1 + L2 * c12
    j22 = L2 * c12

    det = L1 * L2 * s2
    if abs(det) < 1e-4:
        det = 1e-4 if det >= 0.0 else -1e-4

    qd1 = (j22 * vx - j12 * vz) / det
    qd2 = (-j21 * vx + j11 * vz) / det
    qd12 = qd1 + qd2

    ax_corr = ax + L1 * c1 * qd1 * qd1 + L2 * c12 * qd12 * qd12
    az_corr = az + L1 * s1 * qd1 * qd1 + L2 * s12 * qd12 * qd12
    qdd1 = (j22 * ax_corr - j12 * az_corr) / det
    qdd2 = (-j21 * ax_corr + j11 * az_corr) / det
    return q1, q2, qd1, qd2, qdd1, qdd2


def _inv_dyn(
    q1: float, q2: float, qd1: float, qd2: float, qdd1: float, qdd2: float
) -> tuple[float, float]:
    c1 = math.cos(q1)
    s2 = math.sin(q2)
    c2 = math.cos(q2)
    c12 = math.cos(q1 + q2)

    m11 = _C1 + 2.0 * _A * c2
    m12 = _C2 + _A * c2
    m22 = _C2
    h1 = -_A * s2 * (2.0 * qd1 * qd2 + qd2 * qd2)
    h2 = _A * s2 * (qd1 * qd1)
    g1 = _G1_COEFF * c1 + _G2_COEFF * c12
    g2 = _G2_COEFF * c12

    tau1 = m11 * qdd1 + m12 * qdd2 + h1 + B_DAMP * qd1 + g1
    tau2 = m12 * qdd1 + m22 * qdd2 + h2 + B_DAMP * qd2 + g2
    return tau1, tau2


def _min_jerk_eval(
    p0: tuple[float, float],
    pm: tuple[float, float],
    pt: tuple[float, float],
    t_rel: float,
    duration: float,
) -> tuple[float, float, float, float, float, float]:
    if duration <= 1e-6 or t_rel >= duration:
        return pt[0], pt[1], 0.0, 0.0, 0.0, 0.0
    if t_rel <= 0.0:
        return p0[0], p0[1], 0.0, 0.0, 0.0, 0.0

    tau = t_rel / duration
    tau2 = tau * tau
    tau3 = tau2 * tau
    tau4 = tau3 * tau
    s = tau3 * (10.0 - 15.0 * tau + 6.0 * tau2)
    sd = (30.0 * tau2 - 60.0 * tau3 + 30.0 * tau4) / duration
    sdd = (60.0 * tau - 180.0 * tau2 + 120.0 * tau3) / (duration * duration)

    x, z, dx, dz, ddx, ddz = _eval_bezier(p0, pm, pt, s)
    vx = dx * sd
    vz = dz * sd
    ax = dx * sdd + ddx * sd * sd
    az = dz * sdd + ddz * sd * sd
    return x, z, vx, vz, ax, az


def _plan_trajectory(
    q1_0: float, q2_0: float, tx: float, tz: float, t0: float
) -> dict:
    """Plan a smooth Cartesian trajectory staying inside the convex hull of
    start and target, keeping the initial elbow branch and staying within
    torque, velocity, and joint-limit margins."""
    p0 = _fk(q1_0, q2_0)
    pt = (tx, tz)
    branch = 1.0 if q2_0 >= 0.0 else -1.0

    r0 = math.hypot(p0[0], p0[1])
    rt = math.hypot(pt[0], pt[1])
    r_max = max(r0, rt)
    r_min_safe = min(0.285, min(r0, rt) - 0.002)

    mx0 = 0.5 * (p0[0] + pt[0])
    mz0 = 0.5 * (p0[1] + pt[1])

    def min_radius(pm_cand: tuple[float, float]) -> float:
        mr = float("inf")
        for k in range(1, 30):
            x, z, _, _, _, _ = _eval_bezier(p0, pm_cand, pt, k / 30.0)
            mr = min(mr, math.hypot(x, z))
        return mr

    pm = (mx0, mz0)
    if min_radius(pm) < r_min_safe:
        # Nudge Bezier control point toward +x while staying inside both the
        # [p0, pt] axis-aligned bounding box and the disk r <= max(r0, rt).
        x_disk = math.sqrt(max(0.0, r_max * r_max - mz0 * mz0))
        x_hi = min(max(p0[0], pt[0]), x_disk)
        lo, hi = mx0, max(mx0, x_hi)
        for _ in range(16):
            mid = 0.5 * (lo + hi)
            if min_radius((mid, mz0)) >= r_min_safe:
                hi = mid
            else:
                lo = mid
        pm = (hi, mz0)

    dist = math.hypot(pt[0] - p0[0], pt[1] - p0[1])
    if dist < 1e-4:
        duration = 0.25
    else:
        def feasible(dur: float) -> bool:
            q1_prev = q1_0
            for k in range(1, 25):
                t_rel = dur * (k / 25.0)
                x, z, vx, vz, ax, az = _min_jerk_eval(p0, pm, pt, t_rel, dur)
                if math.hypot(vx, vz) > 1.6:
                    return False
                q1, q2, qd1, qd2, qdd1, qdd2 = _inv_diff_kin(
                    x, z, vx, vz, ax, az, branch, q1_prev
                )
                q1_prev = q1
                if max(abs(qd1), abs(qd2)) > 4.2:
                    return False
                t1, t2 = _inv_dyn(q1, q2, qd1, qd2, qdd1, qdd2)
                if max(abs(t1), abs(t2)) > 11.0:
                    return False
            return True

        t_lo, t_hi = 0.45, 2.2
        if feasible(t_lo):
            duration = t_lo
        elif not feasible(t_hi):
            duration = t_hi
        else:
            for _ in range(12):
                mid = 0.5 * (t_lo + t_hi)
                if feasible(mid):
                    t_hi = mid
                else:
                    t_lo = mid
            duration = t_hi

    return {
        "p0": p0,
        "pm": pm,
        "pt": pt,
        "branch": branch,
        "t0": t0,
        "duration": duration,
    }


def control(obs: dict, t: float) -> list[float]:
    global _plan, _last_target, _q1_ref_prev, _int_ee, _prev_t

    q1 = float(obs["q"][0])
    q2 = float(obs["q"][1])
    qd1 = float(obs["qd"][0])
    qd2 = float(obs["qd"][1])
    ee_x = float(obs["ee"][0])
    ee_z = float(obs["ee"][1])
    ee_vx = float(obs["ee_vel"][0])
    ee_vz = float(obs["ee_vel"][1])
    tx = float(obs["target"][0])
    tz = float(obs["target"][1])

    # Reset internal state automatically if a new episode begins without reset()
    if _prev_t is None or t <= _prev_t:
        dt = 0.02
        _plan = None
        _last_target = None
        _q1_ref_prev = q1
        _int_ee = [0.0, 0.0]
    else:
        dt = min(max(t - _prev_t, 0.0), 0.1)
    _prev_t = t

    if (
        _plan is None
        or _last_target is None
        or math.hypot(tx - _last_target[0], tz - _last_target[1]) > 1e-6
    ):
        _plan = _plan_trajectory(q1, q2, tx, tz, t)
        _last_target = (tx, tz)
        _q1_ref_prev = q1
        _int_ee = [0.0, 0.0]

    p0 = _plan["p0"]
    pm = _plan["pm"]
    pt = _plan["pt"]
    branch = _plan["branch"]
    t_rel = t - _plan["t0"]
    duration = _plan["duration"]

    # Current-time reference for PD position/velocity tracking
    x_now, z_now, vx_now, vz_now, _, _ = _min_jerk_eval(p0, pm, pt, t_rel, duration)
    q1_ref, q2_ref, qd1_ref, qd2_ref, _, _ = _inv_diff_kin(
        x_now, z_now, vx_now, vz_now, 0.0, 0.0, branch, _q1_ref_prev
    )
    _q1_ref_prev = q1_ref

    # Half-step lookahead acceleration feedforward to compensate ZOH delay at 50 Hz
    x_mid, z_mid, vx_mid, vz_mid, ax_mid, az_mid = _min_jerk_eval(
        p0, pm, pt, t_rel + 0.5 * dt, duration
    )
    _, _, _, _, qdd1_ref, qdd2_ref = _inv_diff_kin(
        x_mid, z_mid, vx_mid, vz_mid, ax_mid, az_mid, branch, q1_ref
    )

    # Slightly overdamped joint-space computed-torque PD
    e1 = _wrap_pi(q1_ref - q1)
    e2 = q2_ref - q2
    ed1 = qd1_ref - qd1
    ed2 = qd2_ref - qd2

    wn1, wn2 = 12.0, 14.0
    zeta1, zeta2 = 1.05, 1.05
    a_des1 = qdd1_ref + (wn1 * wn1) * e1 + (2.0 * zeta1 * wn1) * ed1
    a_des2 = qdd2_ref + (wn2 * wn2) * e2 + (2.0 * zeta2 * wn2) * ed2

    # Operational-space integral term after arrival for zero steady-state error
    ex = tx - ee_x
    ez = tz - ee_z
    dist = math.hypot(ex, ez)
    speed = math.hypot(ee_vx, ee_vz)
    if t_rel >= duration and dist < 0.15 and speed < 0.30:
        _int_ee[0] += ex * dt
        _int_ee[1] += ez * dt
        nrm = math.hypot(_int_ee[0], _int_ee[1])
        if nrm > 0.15:
            scale = 0.15 / nrm
            _int_ee[0] *= scale
            _int_ee[1] *= scale

    # Manipulator dynamics: M(q) * qdd + h(q, qd) + B * qd + G(q) = tau
    s1 = math.sin(q1)
    c1 = math.cos(q1)
    s2 = math.sin(q2)
    c2 = math.cos(q2)
    s12 = math.sin(q1 + q2)
    c12 = math.cos(q1 + q2)

    m11 = _C1 + 2.0 * _A * c2
    m12 = _C2 + _A * c2
    m22 = _C2

    h1 = -_A * s2 * (2.0 * qd1 * qd2 + qd2 * qd2)
    h2 = _A * s2 * (qd1 * qd1)

    g1 = _G1_COEFF * c1 + _G2_COEFF * c12
    g2 = _G2_COEFF * c12

    # End-effector Jacobian J(q)
    j11 = -L1 * s1 - L2 * s12
    j12 = -L2 * s12
    j21 = L1 * c1 + L2 * c12
    j22 = L2 * c12

    ki_ee = 250.0
    fx = ki_ee * _int_ee[0]
    fz = ki_ee * _int_ee[1]
    tau_i1 = j11 * fx + j21 * fz
    tau_i2 = j12 * fx + j22 * fz

    tau_ff1 = h1 + B_DAMP * qd1 + g1 + tau_i1
    tau_ff2 = h2 + B_DAMP * qd2 + g2 + tau_i2

    tau_acc1 = m11 * a_des1 + m12 * a_des2
    tau_acc2 = m12 * a_des1 + m22 * a_des2

    # Scale acceleration torque uniformly if total torque would saturate
    alpha = 1.0
    for tau_ff, tau_acc in ((tau_ff1, tau_acc1), (tau_ff2, tau_acc2)):
        if abs(tau_ff + tau_acc) > TAU_MAX and abs(tau_acc) > 1e-9:
            avail = (TAU_MAX - tau_ff) if tau_acc > 0.0 else (TAU_MAX + tau_ff)
            avail = max(0.0, avail)
            alpha = min(alpha, avail / abs(tau_acc))

    tau1 = max(-TAU_MAX, min(TAU_MAX, tau_ff1 + alpha * tau_acc1))
    tau2 = max(-TAU_MAX, min(TAU_MAX, tau_ff2 + alpha * tau_acc2))
    return [tau1, tau2]
