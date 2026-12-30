import math
import numpy as np

# Physical parameters from TASK.md
L1 = 0.5
L2 = 0.4
M1 = 1.0
M2 = 0.8
LC1 = 0.25
LC2 = 0.20
I1 = M1 * L1 * L1 / 12.0
I2 = M2 * L2 * L2 / 12.0
G = 9.81
Q2_LIMIT = 2.6
TORQUE_LIMIT = 15.0

ALPHA = I1 + M1 * LC1 * LC1 + I2 + M2 * (L1 * L1 + LC2 * LC2)
BETA = M2 * L1 * LC2
DELTA = I2 + M2 * LC2 * LC2

# Episode state
_prev_t = None
_cached_target = None
_cached_q_des = None
_int_err = np.zeros(2, dtype=float)


def reset(seed: int = 0) -> None:
    global _prev_t, _cached_target, _cached_q_des, _int_err
    _prev_t = None
    _cached_target = None
    _cached_q_des = None
    _int_err = np.zeros(2, dtype=float)


def _wrap_pi(angle: float) -> float:
    return (angle + math.pi) % (2.0 * math.pi) - math.pi


def _solve_ik(target: np.ndarray, q_ref: np.ndarray) -> np.ndarray:
    xt, zt = float(target[0]), float(target[1])
    r2 = xt * xt + zt * zt
    cos_q2 = (r2 - L1 * L1 - L2 * L2) / (2.0 * L1 * L2)
    cos_q2 = max(-1.0, min(1.0, cos_q2))
    q2_abs = min(math.acos(cos_q2), Q2_LIMIT - 1e-4)

    phi = math.atan2(zt, xt)
    best_q = None
    best_cost = float("inf")
    for sgn in (1.0, -1.0):
        q2_c = sgn * q2_abs
        if abs(q2_c) > Q2_LIMIT:
            continue
        psi = math.atan2(L2 * math.sin(q2_c), L1 + L2 * math.cos(q2_c))
        q1_raw = phi - psi
        dq1 = _wrap_pi(q1_raw - q_ref[0])
        q1_c = q_ref[0] + dq1
        dq2 = q2_c - q_ref[1]
        cost = dq1 * dq1 + 1.5 * dq2 * dq2
        if cost < best_cost:
            best_cost = cost
            best_q = np.array([q1_c, q2_c], dtype=float)
    return best_q


def _dynamics_terms(q: np.ndarray, qd: np.ndarray):
    q1, q2 = float(q[0]), float(q[1])
    qd1, qd2 = float(qd[0]), float(qd[1])
    c2 = math.cos(q2)
    s2 = math.sin(q2)

    m11 = ALPHA + 2.0 * BETA * c2
    m12 = DELTA + BETA * c2
    m22 = DELTA
    M = np.array([[m11, m12], [m12, m22]], dtype=float)

    C = np.array([
        -BETA * s2 * (2.0 * qd1 * qd2 + qd2 * qd2),
        BETA * s2 * qd1 * qd1,
    ], dtype=float)

    g12 = M2 * LC2 * G * math.cos(q1 + q2)
    grav = np.array([
        (M1 * LC1 + M2 * L1) * G * math.cos(q1) + g12,
        g12,
    ], dtype=float)

    return M, C, grav


def _jacobian(q: np.ndarray) -> np.ndarray:
    q1, q2 = float(q[0]), float(q[1])
    s1, c1 = math.sin(q1), math.cos(q1)
    s12, c12 = math.sin(q1 + q2), math.cos(q1 + q2)
    return np.array([
        [-L1 * s1 - L2 * s12, -L2 * s12],
        [L1 * c1 + L2 * c12, L2 * c12],
    ], dtype=float)


def control(obs: dict, t: float) -> list[float]:
    global _prev_t, _cached_target, _cached_q_des, _int_err

    # Auto-reset if time goes backwards (new episode without reset call)
    if _prev_t is not None and t < _prev_t - 1e-9:
        reset()

    if _prev_t is None:
        dt = 0.02
    else:
        dt = max(1e-4, min(0.1, float(t - _prev_t)))
    _prev_t = float(t)

    q = np.asarray(obs["q"], dtype=float)
    qd = np.asarray(obs["qd"], dtype=float)
    ee = np.asarray(obs["ee"], dtype=float)
    target = np.asarray(obs["target"], dtype=float)

    if _cached_target is None or np.linalg.norm(target - _cached_target) > 1e-9:
        _cached_target = target.copy()
        _cached_q_des = _solve_ik(target, q)
        _int_err = np.zeros(2, dtype=float)

    q_des = _cached_q_des
    e_q = np.array([_wrap_pi(q_des[0] - q[0]), q_des[1] - q[1]], dtype=float)

    # Smooth velocity-capped critically-damped reference (no cancellation of passive damping b)
    kp = np.array([140.0, 200.0], dtype=float)
    kd = np.array([22.0, 16.0], dtype=float)
    v_max = np.array([5.0, 6.0], dtype=float)

    qd_ref = np.clip((kp / kd) * e_q, -v_max, v_max)
    qdd_cmd = kd * (qd_ref - qd)

    # Cartesian-mapped integral term near target to eliminate any static model/kinematic error
    ee_err = target - ee
    dist = float(np.linalg.norm(ee_err))
    if dist < 0.15 and float(np.linalg.norm(qd)) < 1.5:
        J = _jacobian(q)
        JT = J.T
        e_q_cart = np.linalg.solve(JT @ J + 1e-4 * np.eye(2), JT @ ee_err)
        _int_err = np.clip(_int_err + e_q_cart * dt, -0.4, 0.4)
    elif dist > 0.25:
        _int_err *= 0.9

    ki = np.array([45.0, 65.0], dtype=float)
    qdd_cmd = qdd_cmd + ki * _int_err
    qdd_cmd = np.clip(qdd_cmd, -45.0, 45.0)

    M, C, grav = _dynamics_terms(q, qd)
    tau_dyn = M @ qdd_cmd + C

    # Prioritize gravity compensation; uniformly scale dynamic torque if saturated
    tau = grav + tau_dyn
    max_ratio = 1.0
    for i in range(2):
        if tau[i] > TORQUE_LIMIT and tau_dyn[i] > 1e-9:
            avail = max(0.0, TORQUE_LIMIT - grav[i])
            max_ratio = min(max_ratio, avail / tau_dyn[i])
        elif tau[i] < -TORQUE_LIMIT and tau_dyn[i] < -1e-9:
            avail = max(0.0, TORQUE_LIMIT + grav[i])
            max_ratio = min(max_ratio, avail / (-tau_dyn[i]))

    tau = grav + max_ratio * tau_dyn
    tau = np.clip(tau, -TORQUE_LIMIT, TORQUE_LIMIT)
    return [float(tau[0]), float(tau[1])]
