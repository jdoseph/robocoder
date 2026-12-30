import math
import numpy as np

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
DAMPING = 0.5
ELBOW_LIMIT = 2.6
TORQUE_LIMIT = 15.0

# Precomputed inertia constants
A1 = M1 * LC1 * LC1 + I1 + M2 * L1 * L1 + M2 * LC2 * LC2 + I2
A2 = M2 * L1 * LC2
A3 = M2 * LC2 * LC2 + I2
G_C1 = (M1 * LC1 + M2 * L1) * G
G_C2 = M2 * LC2 * G

# Control tuning
WN = 12.0
ZETA = 1.05
KP = WN * WN
KD = 2.0 * ZETA * WN
VMAX = 5.0
DAMP_COMP = 0.7
KI_TAU = np.array([15.0, 5.0], dtype=float)
INT_CLAMP = 0.3

# Episode state
_int_e = np.zeros(2, dtype=float)
_last_t = None
_last_target = None
_elbow_sign = None
_fk_offset = np.zeros(2, dtype=float)


def reset(seed: int) -> None:
    global _int_e, _last_t, _last_target, _elbow_sign, _fk_offset
    _int_e = np.zeros(2, dtype=float)
    _last_t = None
    _last_target = None
    _elbow_sign = None
    _fk_offset = np.zeros(2, dtype=float)


def _fk(q: np.ndarray) -> np.ndarray:
    q1 = float(q[0])
    q12 = q1 + float(q[1])
    return np.array(
        [
            L1 * math.cos(q1) + L2 * math.cos(q12),
            L1 * math.sin(q1) + L2 * math.sin(q12),
        ],
        dtype=float,
    )


def _wrap_near(angle: float, ref: float) -> float:
    return ref + ((angle - ref + math.pi) % (2.0 * math.pi) - math.pi)


def _solve_ik(target: np.ndarray, q_cur: np.ndarray, elbow_sign: float | None) -> tuple[np.ndarray, float]:
    tx = float(target[0])
    tz = float(target[1])
    r2 = tx * tx + tz * tz
    c2 = (r2 - L1 * L1 - L2 * L2) / (2.0 * L1 * L2)
    c2 = max(-1.0, min(1.0, c2))
    q2_abs = min(math.acos(c2), ELBOW_LIMIT - 0.01)
    phi = math.atan2(tz, tx)

    if elbow_sign is not None:
        signs = (elbow_sign,)
    else:
        signs = (1.0, -1.0)

    best_q = None
    best_sign = 1.0
    best_cost = float("inf")
    for sgn in signs:
        q2 = sgn * q2_abs
        q1_raw = phi - math.atan2(L2 * math.sin(q2), L1 + L2 * math.cos(q2))
        q1 = _wrap_near(q1_raw, float(q_cur[0]))
        dq1 = q1 - float(q_cur[0])
        dq2 = q2 - float(q_cur[1])
        cost = dq1 * dq1 + dq2 * dq2
        if cost < best_cost:
            best_cost = cost
            best_q = np.array([q1, q2], dtype=float)
            best_sign = sgn

    return best_q, best_sign


def _dynamics(q: np.ndarray, qd: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    q1 = float(q[0])
    q2 = float(q[1])
    dq1 = float(qd[0])
    dq2 = float(qd[1])

    c2 = math.cos(q2)
    s2 = math.sin(q2)
    m11 = A1 + 2.0 * A2 * c2
    m12 = A3 + A2 * c2
    m22 = A3
    M = np.array([[m11, m12], [m12, m22]], dtype=float)

    h = -A2 * s2
    Cqd = np.array([h * (2.0 * dq1 * dq2 + dq2 * dq2), -h * dq1 * dq1], dtype=float)

    c1 = math.cos(q1)
    c12 = math.cos(q1 + q2)
    G_vec = np.array([G_C1 * c1 + G_C2 * c12, G_C2 * c12], dtype=float)

    return M, Cqd, G_vec


def control(obs: dict, t: float) -> list[float]:
    global _int_e, _last_t, _last_target, _elbow_sign, _fk_offset

    if _last_t is None or t < _last_t:
        _int_e = np.zeros(2, dtype=float)
        _last_target = None
        _elbow_sign = None
        _fk_offset = np.zeros(2, dtype=float)
        dt = 0.02
    else:
        dt = float(t - _last_t)
        if dt <= 0.0 or dt > 0.1:
            dt = 0.02
    _last_t = float(t)

    q = np.asarray(obs["q"], dtype=float)
    qd = np.asarray(obs["qd"], dtype=float)
    ee = np.asarray(obs["ee"], dtype=float)
    target = np.asarray(obs["target"], dtype=float)

    # Reset branch selection and integrator if target changes
    if _last_target is None or float(np.linalg.norm(target - _last_target)) > 1e-6:
        _elbow_sign = None
        _int_e = np.zeros(2, dtype=float)
        _last_target = target.copy()

    # Compensate any small kinematic discrepancy between obs["ee"] and analytical FK
    fk_err = ee - _fk(q)
    fk_err_norm = float(np.linalg.norm(fk_err))
    if fk_err_norm > 1e-4:
        if fk_err_norm > 0.1:
            fk_err = fk_err * (0.1 / fk_err_norm)
        _fk_offset = 0.7 * _fk_offset + 0.3 * fk_err
    else:
        _fk_offset = np.zeros(2, dtype=float)

    eff_target = target - _fk_offset
    q_ref, chosen_sign = _solve_ik(eff_target, q, _elbow_sign)
    if _elbow_sign is None:
        _elbow_sign = chosen_sign

    # Joint error (handle shoulder angle wrap)
    e = np.array(
        [
            _wrap_near(float(q_ref[0]), float(q[0])) - float(q[0]),
            float(q_ref[1]) - float(q[1]),
        ],
        dtype=float,
    )

    # Velocity-clamped critically-damped desired acceleration
    qd_des = np.clip((KP / KD) * e, -VMAX, VMAX)
    qdd_des = KD * (qd_des - qd)

    # Inverse dynamics (computed torque) + partial damping compensation
    M, Cqd, G_vec = _dynamics(q, qd)
    tau_ff_pd = M @ qdd_des + Cqd + G_vec + (DAMP_COMP * DAMPING) * qd

    # Conditional integral action with anti-windup to eliminate any steady-state bias
    e_norm = float(np.linalg.norm(e))
    qd_norm = float(np.linalg.norm(qd))
    if e_norm < 0.25 and qd_norm < 1.2:
        tau_trial = tau_ff_pd + KI_TAU * _int_e
        for i in range(2):
            if abs(tau_trial[i]) < TORQUE_LIMIT - 0.5 or (tau_trial[i] * e[i] < 0.0):
                _int_e[i] = max(-INT_CLAMP, min(INT_CLAMP, float(_int_e[i] + e[i] * dt)))

    tau = tau_ff_pd + KI_TAU * _int_e
    tau = np.clip(tau, -TORQUE_LIMIT, TORQUE_LIMIT)

    out = [float(tau[0]), float(tau[1])]
    if not (math.isfinite(out[0]) and math.isfinite(out[1])):
        return [0.0, 0.0]
    return out
