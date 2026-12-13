import math
import numpy as np

# Physical parameters from TASK.md
L1 = 0.5
L2 = 0.4
M1 = 1.0
M2 = 0.8
LC1 = L1 * 0.5
LC2 = L2 * 0.5
I1 = (1.0 / 12.0) * M1 * L1 * L1
I2 = (1.0 / 12.0) * M2 * L2 * L2
G_ACC = 9.81
DAMP = 0.5
ELBOW_LIMIT = 2.6
TAU_LIMIT = 15.0
NOMINAL_DT = 0.02

# Precomputed inertial & gravitational constants
A1 = I1 + M1 * LC1 * LC1 + I2 + M2 * (L1 * L1 + LC2 * LC2)
A2 = I2 + M2 * LC2 * LC2
A3 = M2 * L1 * LC2
CG1 = M1 * LC1 + M2 * L1
CG2 = M2 * LC2

# Module-level episode state
_state = {
    "initialized": False,
    "t0": 0.0,
    "prev_t": None,
    "T": 1.0,
    "q0": np.zeros(2),
    "qd0": np.zeros(2),
    "q_des": np.zeros(2),
    "target": np.zeros(2),
    "tau_i": np.zeros(2),
}


def reset(seed: int) -> None:
    """Reset controller state at the start of each episode."""
    _state["initialized"] = False
    _state["t0"] = 0.0
    _state["prev_t"] = None
    _state["T"] = 1.0
    _state["q0"] = np.zeros(2)
    _state["qd0"] = np.zeros(2)
    _state["q_des"] = np.zeros(2)
    _state["target"] = np.zeros(2)
    _state["tau_i"] = np.zeros(2)


def _solve_ik(target: np.ndarray, q_ref: np.ndarray) -> np.ndarray:
    """Analytical 2-link planar IK selecting the closest branch within elbow limits."""
    xt = float(target[0])
    zt = float(target[1])
    r2 = xt * xt + zt * zt
    c2 = (r2 - L1 * L1 - L2 * L2) / (2.0 * L1 * L2)
    c2 = max(-1.0, min(1.0, c2))
    q2_abs = min(math.acos(c2), ELBOW_LIMIT - 0.02)

    phi = math.atan2(zt, xt)
    best_cost = float("inf")
    best_q = q_ref.copy()

    for sign in (1.0, -1.0):
        q2 = sign * q2_abs
        psi = math.atan2(L2 * math.sin(q2), L1 + L2 * math.cos(q2))
        q1_raw = phi - psi
        # Wrap q1 to the branch closest to q_ref[0]
        dq1 = math.atan2(math.sin(q1_raw - q_ref[0]), math.cos(q1_raw - q_ref[0]))
        q1 = float(q_ref[0]) + dq1
        dq2 = q2 - float(q_ref[1])
        cost = 1.2 * dq1 * dq1 + dq2 * dq2
        if cost < best_cost:
            best_cost = cost
            best_q = np.array([q1, q2], dtype=float)

    return best_q


def _plan_trajectory(q: np.ndarray, qd: np.ndarray, target: np.ndarray, t: float) -> None:
    """Initialize a smooth quintic trajectory from current state to target IK pose."""
    q_des = _solve_ik(target, q)
    dq = np.abs(q_des - q)
    # Peak acceleration of a zero-vel/zero-acc quintic is ~5.77 * dq / T^2.
    # Choose duration T to keep acceleration torques comfortably within [-15, 15] N*m.
    t_req1 = math.sqrt(5.77 * max(float(dq[0]), 0.05) / 8.0)
    t_req2 = math.sqrt(5.77 * max(float(dq[1]), 0.05) / 16.0)
    duration = max(0.45, min(1.5, max(t_req1, t_req2)))

    _state["initialized"] = True
    _state["t0"] = t
    _state["prev_t"] = t
    _state["T"] = duration
    _state["q0"] = q.copy()
    _state["qd0"] = qd.copy()
    _state["q_des"] = q_des
    _state["target"] = target.copy()
    _state["tau_i"] = np.zeros(2)


def _eval_trajectory(t: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Evaluate quintic reference (q_ref, qd_ref, qdd_ref) at time t."""
    T = _state["T"]
    tau_s = (t - _state["t0"]) / T
    if tau_s >= 1.0:
        return _state["q_des"], np.zeros(2), np.zeros(2)

    s = max(0.0, tau_s)
    q0 = _state["q0"]
    qd0 = _state["qd0"]
    dq = _state["q_des"] - q0

    c0 = q0
    c1 = qd0 * T
    c3 = 10.0 * dq - 6.0 * qd0 * T
    c4 = -15.0 * dq + 8.0 * qd0 * T
    c5 = 6.0 * dq - 3.0 * qd0 * T

    s2 = s * s
    s3 = s2 * s
    s4 = s3 * s
    s5 = s4 * s

    q_ref = c0 + c1 * s + c3 * s3 + c4 * s4 + c5 * s5
    qd_ref = (c1 + 3.0 * c3 * s2 + 4.0 * c4 * s3 + 5.0 * c5 * s4) / T
    qdd_ref = (6.0 * c3 * s + 12.0 * c4 * s2 + 20.0 * c5 * s3) / (T * T)

    # Ensure elbow reference always remains inside joint limits
    if q_ref[1] > ELBOW_LIMIT - 0.02:
        q_ref[1] = ELBOW_LIMIT - 0.02
        qd_ref[1] = min(qd_ref[1], 0.0)
    elif q_ref[1] < -(ELBOW_LIMIT - 0.02):
        q_ref[1] = -(ELBOW_LIMIT - 0.02)
        qd_ref[1] = max(qd_ref[1], 0.0)

    return q_ref, qd_ref, qdd_ref


def control(obs: dict, t: float) -> list[float]:
    """Computed-torque controller with smooth quintic trajectory and gravity/Coriolis compensation."""
    q = np.asarray(obs["q"], dtype=float)
    qd = np.asarray(obs["qd"], dtype=float)
    target = np.asarray(obs["target"], dtype=float)

    prev_t = _state["prev_t"]
    new_episode = (
        (not _state["initialized"])
        or (prev_t is not None and t < prev_t - 1e-9)
        or (np.linalg.norm(target - _state["target"]) > 1e-6)
    )
    if new_episode:
        _plan_trajectory(q, qd, target, t)

    if prev_t is not None and t > prev_t:
        dt = max(1e-4, min(0.05, t - prev_t))
    else:
        dt = NOMINAL_DT
    _state["prev_t"] = t

    q_ref, qd_ref, qdd_ref = _eval_trajectory(t)
    e = q_ref - q
    ed = qd_ref - qd

    # Rigid-body dynamics at current state
    q1 = float(q[0])
    q2 = float(q[1])
    qd1 = float(qd[0])
    qd2 = float(qd[1])

    c2 = math.cos(q2)
    s2 = math.sin(q2)
    c1 = math.cos(q1)
    c12 = math.cos(q1 + q2)

    m11 = A1 + 2.0 * A3 * c2
    m12 = A2 + A3 * c2
    m22 = A2

    h1 = -A3 * s2 * (2.0 * qd1 * qd2 + qd2 * qd2)
    h2 = A3 * s2 * (qd1 * qd1)

    g1 = G_ACC * (CG1 * c1 + CG2 * c12)
    g2 = G_ACC * (CG2 * c12)

    # Critically damped closed-loop gains (stable with wide margin at 50 Hz ZOH)
    wn = 10.0
    zeta = 1.05
    kp = wn * wn
    kd = 2.0 * zeta * wn

    qdd_cmd = qdd_ref + kp * e + kd * ed

    # Gentle torque-space integral action for steady-state robustness
    tau_i = _state["tau_i"]
    if np.max(np.abs(e)) < 0.4:
        ki_tau = np.array([18.0, 8.0])
        tau_i = np.clip(tau_i + ki_tau * e * dt, -4.5, 4.5)
        _state["tau_i"] = tau_i

    tau_ff = np.array(
        [
            h1 + g1 + DAMP * qd1 + tau_i[0],
            h2 + g2 + DAMP * qd2 + tau_i[1],
        ],
        dtype=float,
    )
    tau_acc = np.array(
        [
            m11 * qdd_cmd[0] + m12 * qdd_cmd[1],
            m12 * qdd_cmd[0] + m22 * qdd_cmd[1],
        ],
        dtype=float,
    )
    tau = tau_ff + tau_acc

    # Dynamically consistent saturation scaling prioritizing gravity/feedforward
    if abs(tau[0]) > TAU_LIMIT or abs(tau[1]) > TAU_LIMIT:
        scale = 1.0
        for i in range(2):
            if abs(tau[i]) > TAU_LIMIT and abs(tau_acc[i]) > 1e-6:
                if tau[i] > TAU_LIMIT:
                    s_i = (TAU_LIMIT - tau_ff[i]) / tau_acc[i]
                else:
                    s_i = (-TAU_LIMIT - tau_ff[i]) / tau_acc[i]
                scale = min(scale, max(0.0, s_i))
        tau = np.clip(tau_ff + scale * tau_acc, -TAU_LIMIT, TAU_LIMIT)

    return [float(tau[0]), float(tau[1])]
