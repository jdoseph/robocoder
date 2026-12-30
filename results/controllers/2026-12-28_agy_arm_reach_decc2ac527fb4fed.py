import math
import numpy as np

L1 = 0.5
L2 = 0.4
M1 = 1.0
M2 = 0.8
LC1 = 0.5 * L1
LC2 = 0.5 * L2
I1 = (1.0 / 12.0) * M1 * L1 * L1
I2 = (1.0 / 12.0) * M2 * L2 * L2
A1 = I1 + M1 * LC1 * LC1 + M2 * L1 * L1
A2 = I2 + M2 * LC2 * LC2
A3 = M2 * L1 * LC2
G = 9.81
B_DAMP = 0.5
Q2_LIMIT = 2.6
TAU_LIMIT = 15.0
DT_NOMINAL = 0.02

_state = {
    "target": None,
    "q_des": None,
    "int_e": np.zeros(2),
    "last_t": None,
}


def reset(seed: int) -> None:
    _state["target"] = None
    _state["q_des"] = None
    _state["int_e"] = np.zeros(2)
    _state["last_t"] = None


def _wrap_angle(a: float) -> float:
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def _solve_ik(target: np.ndarray, q_curr: np.ndarray) -> np.ndarray:
    tx, tz = float(target[0]), float(target[1])
    r2 = tx * tx + tz * tz
    cos_q2 = (r2 - L1 * L1 - L2 * L2) / (2.0 * L1 * L2)
    cos_q2 = max(-1.0, min(1.0, cos_q2))
    q2_mag = min(math.acos(cos_q2), Q2_LIMIT - 0.02)

    phi = math.atan2(tz, tx)
    best_q = None
    best_cost = float("inf")
    for sign in (1.0, -1.0):
        q2_cand = sign * q2_mag
        q1_cand = phi - math.atan2(L2 * math.sin(q2_cand), L1 + L2 * math.cos(q2_cand))
        dq1 = _wrap_angle(q1_cand - float(q_curr[0]))
        dq2 = q2_cand - float(q_curr[1])
        cost = 2.0 * dq1 * dq1 + dq2 * dq2
        if cost < best_cost:
            best_cost = cost
            best_q = np.array([q1_cand, q2_cand], dtype=float)
    return best_q


def _jacobian(q: np.ndarray) -> np.ndarray:
    q1, q2 = float(q[0]), float(q[1])
    s1 = math.sin(q1)
    c1 = math.cos(q1)
    s12 = math.sin(q1 + q2)
    c12 = math.cos(q1 + q2)
    return np.array([
        [-L1 * s1 - L2 * s12, -L2 * s12],
        [L1 * c1 + L2 * c12, L2 * c12],
    ], dtype=float)


def _dynamics(q: np.ndarray, qd: np.ndarray):
    q1, q2 = float(q[0]), float(q[1])
    qd1, qd2 = float(qd[0]), float(qd[1])
    c2 = math.cos(q2)
    s2 = math.sin(q2)

    M = np.array([
        [A1 + A2 + 2.0 * A3 * c2, A2 + A3 * c2],
        [A2 + A3 * c2, A2],
    ], dtype=float)
    Cqd = np.array([
        -A3 * s2 * (2.0 * qd1 * qd2 + qd2 * qd2),
        A3 * s2 * (qd1 * qd1),
    ], dtype=float)
    grav = np.array([
        (M1 * LC1 + M2 * L1) * G * math.cos(q1) + M2 * LC2 * G * math.cos(q1 + q2),
        M2 * LC2 * G * math.cos(q1 + q2),
    ], dtype=float)
    return M, Cqd, grav


def control(obs: dict, t: float) -> list[float]:
    q = np.asarray(obs["q"], dtype=float)
    qd = np.asarray(obs["qd"], dtype=float)
    ee = np.asarray(obs["ee"], dtype=float)
    target = np.asarray(obs["target"], dtype=float)

    # Detect episode reset or target change
    last_t = _state["last_t"]
    if (
        _state["target"] is None
        or last_t is None
        or t < last_t - 1e-9
        or np.linalg.norm(target - _state["target"]) > 1e-6
    ):
        _state["target"] = target.copy()
        _state["q_des"] = _solve_ik(target, q)
        _state["int_e"] = np.zeros(2)
        dt = DT_NOMINAL
    else:
        dt = max(1e-4, min(0.1, t - last_t))
    _state["last_t"] = t

    q_des = _state["q_des"]

    # Joint error (wrap shoulder angle only; elbow is bounded)
    e = np.array([
        _wrap_angle(float(q_des[0] - q[0])),
        float(q_des[1] - q[1]),
    ], dtype=float)

    # Velocity-clamped critically damped PD in acceleration space
    wn = 9.0
    zeta = 1.05
    kv = 2.0 * zeta * wn
    kp_v = wn / (2.0 * zeta)
    v_max = np.array([4.0, 5.0], dtype=float)

    qd_des = np.clip(kp_v * e, -v_max, v_max)
    qdd_pd = kv * (qd_des - qd)

    # Conditional integral action using exact Cartesian error mapped to joint space
    ee_err = target - ee
    ee_dist = float(np.linalg.norm(ee_err))
    candidate_int_e = _state["int_e"]
    if ee_dist < 0.12 and float(np.linalg.norm(qd)) < 1.5:
        J = _jacobian(q)
        # Damped least-squares inverse for safety near singularities
        JJt = J @ J.T + 1e-4 * np.eye(2)
        e_cart_q = J.T @ np.linalg.solve(JJt, ee_err)
        candidate_int_e = np.clip(_state["int_e"] + dt * e_cart_q, -0.35, 0.35)

    ki = 60.0
    qdd_cmd = qdd_pd + ki * candidate_int_e

    # Computed torque: tau = M * qdd_cmd + C(q, qd)*qd + B*qd + G(q)
    M, Cqd, grav = _dynamics(q, qd)
    tau = M @ qdd_cmd + Cqd + B_DAMP * qd + grav

    # Anti-windup: commit integral update only when actuator is not saturated
    tau_clipped = np.clip(tau, -TAU_LIMIT, TAU_LIMIT)
    if np.all(np.abs(tau) < TAU_LIMIT - 1e-6):
        _state["int_e"] = candidate_int_e

    return [float(tau_clipped[0]), float(tau_clipped[1])]
