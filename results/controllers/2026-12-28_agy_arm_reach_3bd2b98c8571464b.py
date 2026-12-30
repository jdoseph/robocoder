import math

# Physical parameters from TASK.md
L1 = 0.5
L2 = 0.4
M1 = 1.0
M2 = 0.8
LC1 = 0.5 * L1
LC2 = 0.5 * L2
I1 = (1.0 / 12.0) * M1 * L1 * L1
I2 = (1.0 / 12.0) * M2 * L2 * L2
G = 9.81
B_DAMP = 0.5

# Precomputed inertia constants
A1 = I1 + M1 * LC1 * LC1 + M2 * L1 * L1
A2 = I2 + M2 * LC2 * LC2
A3 = M2 * L1 * LC2

Q2_LIMIT_SAFE = 2.58
TAU_LIMIT = 15.0

# Gains for computed-torque PD+I (real negative poles at 50 Hz ZOH)
KP = 121.0
KD = 20.0
KI = 150.0
INT_ACC_LIMIT = 40.0

_state = None


def reset(seed: int) -> None:
    global _state
    _state = None


def _wrap_pi(angle: float) -> float:
    return math.atan2(math.sin(angle), math.cos(angle))


def _clip(val: float, lo: float, hi: float) -> float:
    if val < lo:
        return lo
    if val > hi:
        return hi
    return val


def _fk(q1: float, q2: float) -> tuple[float, float]:
    x = L1 * math.cos(q1) + L2 * math.cos(q1 + q2)
    z = L1 * math.sin(q1) + L2 * math.sin(q1 + q2)
    return x, z


def _solve_ik(xt: float, zt: float, q1_ref: float, q2_ref: float) -> tuple[float, float]:
    r2 = xt * xt + zt * zt
    cos_q2 = (r2 - L1 * L1 - L2 * L2) / (2.0 * L1 * L2)
    cos_q2 = _clip(cos_q2, -1.0, 1.0)
    q2_mag = min(math.acos(cos_q2), Q2_LIMIT_SAFE)

    phi = math.atan2(zt, xt)
    best = None
    best_cost = float("inf")

    for sign in (1.0, -1.0):
        q2 = sign * q2_mag
        q1_raw = phi - math.atan2(L2 * math.sin(q2), L1 + L2 * math.cos(q2))
        q1 = q1_ref + _wrap_pi(q1_raw - q1_ref)
        dq1 = q1 - q1_ref
        dq2 = q2 - q2_ref
        cost = dq1 * dq1 + 1.5 * dq2 * dq2
        if cost < best_cost:
            best_cost = cost
            best = (q1, q2)

    return best


def _plan_trajectory(
    q0: tuple[float, float],
    qd0: tuple[float, float],
    q_goal: tuple[float, float],
    t0: float,
) -> dict:
    dq1 = q_goal[0] - q0[0]
    dq2 = q_goal[1] - q0[1]
    max_dq = max(abs(dq1), abs(dq2))
    duration = max(0.65, 0.50 * max_dq)

    coeffs = []
    for i in range(2):
        dq = q_goal[i] - q0[i]
        v0T = qd0[i] * duration
        c0 = q0[i]
        c1 = v0T
        c2 = 0.0
        c3 = 10.0 * dq - 6.0 * v0T
        c4 = -15.0 * dq + 8.0 * v0T
        c5 = 6.0 * dq - 3.0 * v0T
        coeffs.append((c0, c1, c2, c3, c4, c5))

    return {
        "t0": t0,
        "T": duration,
        "coeffs": coeffs,
        "q_goal": [q_goal[0], q_goal[1]],
    }


def _eval_trajectory(plan: dict, t: float) -> tuple[list[float], list[float], list[float]]:
    T = plan["T"]
    dt = t - plan["t0"]
    if dt >= T:
        qg = plan["q_goal"]
        return [qg[0], qg[1]], [0.0, 0.0], [0.0, 0.0]

    tau = _clip(dt / T, 0.0, 1.0)
    tau2 = tau * tau
    tau3 = tau2 * tau
    tau4 = tau3 * tau
    tau5 = tau4 * tau
    inv_T = 1.0 / T
    inv_T2 = inv_T * inv_T

    q_ref = [0.0, 0.0]
    qd_ref = [0.0, 0.0]
    qdd_ref = [0.0, 0.0]
    for i in range(2):
        c0, c1, c2, c3, c4, c5 = plan["coeffs"][i]
        q_ref[i] = c0 + c1 * tau + c2 * tau2 + c3 * tau3 + c4 * tau4 + c5 * tau5
        qd_ref[i] = (c1 + 2.0 * c2 * tau + 3.0 * c3 * tau2 + 4.0 * c4 * tau3 + 5.0 * c5 * tau4) * inv_T
        qdd_ref[i] = (2.0 * c2 + 6.0 * c3 * tau + 12.0 * c4 * tau2 + 20.0 * c5 * tau3) * inv_T2
    return q_ref, qd_ref, qdd_ref


def control(obs: dict, t: float) -> list[float]:
    global _state

    q1, q2 = float(obs["q"][0]), float(obs["q"][1])
    qd1, qd2 = float(obs["qd"][0]), float(obs["qd"][1])
    xt, zt = float(obs["target"][0]), float(obs["target"][1])
    ee_x, ee_z = float(obs["ee"][0]), float(obs["ee"][1])

    need_init = (
        _state is None
        or t <= 1e-9
        or t < _state["last_t"] - 1e-9
    )

    if need_init:
        q_goal = _solve_ik(xt, zt, q1, q2)
        plan = _plan_trajectory((q1, q2), (qd1, qd2), q_goal, t)
        _state = {
            "target": (xt, zt),
            "plan": plan,
            "int_err": [0.0, 0.0],
            "last_t": t,
            "last_sat": [False, False],
        }
        dt = 0.02
    else:
        dt = _clip(t - _state["last_t"], 0.001, 0.05)
        _state["last_t"] = t
        prev_xt, prev_zt = _state["target"]
        if math.hypot(xt - prev_xt, zt - prev_zt) > 1e-4:
            q_goal = _solve_ik(xt, zt, q1, q2)
            _state["plan"] = _plan_trajectory((q1, q2), (qd1, qd2), q_goal, t)
            _state["target"] = (xt, zt)
            _state["int_err"] = [0.0, 0.0]

    plan = _state["plan"]

    # Safety net: if FK ever differs slightly from reported ee near the goal, trim q_goal gently
    if t >= plan["t0"] + plan["T"]:
        fk_x, fk_z = _fk(q1, q2)
        fk_mismatch = math.hypot(ee_x - fk_x, ee_z - fk_z)
        ee_err_x = xt - ee_x
        ee_err_z = zt - ee_z
        if fk_mismatch > 1e-3 and math.hypot(ee_err_x, ee_err_z) < 0.1:
            s1, c1 = math.sin(q1), math.cos(q1)
            s12, c12 = math.sin(q1 + q2), math.cos(q1 + q2)
            j11 = -L1 * s1 - L2 * s12
            j12 = -L2 * s12
            j21 = L1 * c1 + L2 * c12
            j22 = L2 * c12
            det = j11 * j22 - j12 * j21
            if abs(det) > 0.02:
                dq1_trim = (j22 * ee_err_x - j12 * ee_err_z) / det
                dq2_trim = (-j21 * ee_err_x + j11 * ee_err_z) / det
                gain = 0.15
                plan["q_goal"][0] += _clip(gain * dq1_trim, -0.005, 0.005)
                plan["q_goal"][1] = _clip(
                    plan["q_goal"][1] + _clip(gain * dq2_trim, -0.005, 0.005),
                    -Q2_LIMIT_SAFE,
                    Q2_LIMIT_SAFE,
                )

    q_ref, qd_ref, qdd_ref = _eval_trajectory(plan, t)

    # Joint errors (wrap shoulder error for safety if simulator wraps q1 to [-pi, pi])
    e1 = _wrap_pi(q_ref[0] - q1)
    e2 = q_ref[1] - q2
    ed1 = qd_ref[0] - qd1
    ed2 = qd_ref[1] - qd2

    # Anti-windup integral update when near reference and not saturated
    int_err = _state["int_err"]
    max_int = INT_ACC_LIMIT / KI
    for i, err in enumerate((e1, e2)):
        if abs(err) < 0.3 and (not _state["last_sat"][i] or err * int_err[i] < 0.0):
            int_err[i] = _clip(int_err[i] + err * dt, -max_int, max_int)

    # Desired joint accelerations
    qdd_des1 = qdd_ref[0] + KP * e1 + KD * ed1 + KI * int_err[0]
    qdd_des2 = qdd_ref[1] + KP * e2 + KD * ed2 + KI * int_err[1]

    # Exact 2-link rigid-body inverse dynamics
    c2 = math.cos(q2)
    s2 = math.sin(q2)
    m11 = A1 + A2 + 2.0 * A3 * c2
    m12 = A2 + A3 * c2
    m22 = A2

    h1 = -A3 * s2 * (2.0 * qd1 * qd2 + qd2 * qd2)
    h2 = A3 * s2 * qd1 * qd1

    c1 = math.cos(q1)
    c12 = math.cos(q1 + q2)
    g1 = (M1 * LC1 + M2 * L1) * G * c1 + M2 * LC2 * G * c12
    g2 = M2 * LC2 * G * c12

    # Use qd_ref for damping feedforward so physical damping remains purely stabilizing
    tau1 = m11 * qdd_des1 + m12 * qdd_des2 + h1 + g1 + B_DAMP * qd_ref[0]
    tau2 = m12 * qdd_des1 + m22 * qdd_des2 + h2 + g2 + B_DAMP * qd_ref[1]

    tau1_clipped = _clip(tau1, -TAU_LIMIT, TAU_LIMIT)
    tau2_clipped = _clip(tau2, -TAU_LIMIT, TAU_LIMIT)

    _state["last_sat"] = [
        abs(tau1) > TAU_LIMIT - 1e-6,
        abs(tau2) > TAU_LIMIT - 1e-6,
    ]

    return [float(tau1_clipped), float(tau2_clipped)]
