"""Inverse kinematics plus computed-torque control for the planar 2-link arm."""
import math

import numpy as np

L1, L2 = 0.5, 0.4
M1, M2 = 1.0, 0.8
LC1, LC2 = L1 / 2, L2 / 2
I1, I2 = M1 * L1**2 / 12, M2 * L2**2 / 12
G, DAMPING, DT = 9.81, 0.5, 0.02
KP, KD, KI = 64.0, 16.0, 60.0

_integral = np.zeros(2)
_goal = None


def reset(seed: int) -> None:
    global _goal
    _goal = None
    _integral[:] = 0.0


def _ik(target, q):
    """Joint angles reaching target, using the in-limit solution closest to q."""
    x, z = target
    c2 = (x * x + z * z - L1**2 - L2**2) / (2 * L1 * L2)
    elbow = math.acos(max(-1.0, min(1.0, c2)))
    solutions = []
    for q2 in (elbow, -elbow):
        q1 = math.atan2(z, x) - math.atan2(L2 * math.sin(q2), L1 + L2 * math.cos(q2))
        # express the shoulder angle on the branch nearest the current one
        q1 = q[0] + math.remainder(q1 - q[0], 2 * math.pi)
        solutions.append(np.array([q1, max(-2.6, min(2.6, q2))]))
    return min(solutions, key=lambda s: float(np.sum((s - q) ** 2)))


def control(obs: dict, t: float) -> list[float]:
    global _goal
    q = np.array(obs["q"], dtype=float)
    qd = np.array(obs["qd"], dtype=float)
    if _goal is None or t == 0.0:
        _goal = _ik(obs["target"], q)
        _integral[:] = 0.0
    err = _goal - q

    # integrate only near the goal to remove residual offset without windup
    if np.max(np.abs(err)) < 0.15:
        _integral[:] = np.clip(_integral + err * DT, -0.05, 0.05)

    c2 = math.cos(q[1])
    m11 = I1 + I2 + M1 * LC1**2 + M2 * (L1**2 + LC2**2 + 2 * L1 * LC2 * c2)
    m12 = I2 + M2 * (LC2**2 + L1 * LC2 * c2)
    m22 = I2 + M2 * LC2**2
    mass = np.array([[m11, m12], [m12, m22]])

    h = -M2 * L1 * LC2 * math.sin(q[1])
    coriolis = np.array([h * (2 * qd[0] * qd[1] + qd[1] ** 2), -h * qd[0] ** 2])

    g2 = M2 * LC2 * G * math.cos(q[0] + q[1])
    g1 = (M1 * LC1 + M2 * L1) * G * math.cos(q[0]) + g2

    accel = KP * err - KD * qd + KI * _integral
    tau = mass @ accel + coriolis + np.array([g1, g2]) + DAMPING * qd
    return [float(max(-15.0, min(15.0, u))) for u in tau]
