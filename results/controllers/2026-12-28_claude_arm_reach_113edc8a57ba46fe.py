"""Computed-torque control along a minimum-jerk joint trajectory."""
import math

import numpy as np

L1, L2 = 0.5, 0.4
M1, M2 = 1.0, 0.8
LC1, LC2 = L1 / 2, L2 / 2
I1, I2 = M1 * L1 ** 2 / 12, M2 * L2 ** 2 / 12
GRAV = 9.81
DAMPING = 0.5
DT = 0.02

MOVE_TIME = 1.2
KP, KD, KI = 100.0, 20.0, 100.0

_state = {}


def reset(seed: int) -> None:
    _state.clear()


def _inverse_kinematics(x, z):
    """Joint angles reaching (x, z), using the positive-elbow branch."""
    c2 = (x * x + z * z - L1 ** 2 - L2 ** 2) / (2 * L1 * L2)
    q2 = math.acos(max(-1.0, min(1.0, c2)))
    q2 = min(q2, 2.6)
    q1 = math.atan2(z, x) - math.atan2(L2 * math.sin(q2), L1 + L2 * math.cos(q2))
    return np.array([q1, q2])


def control(obs: dict, t: float) -> list[float]:
    q = np.array(obs["q"], dtype=float)
    qd = np.array(obs["qd"], dtype=float)
    target = tuple(obs["target"])

    # Plan once per episode (and again if the target or clock changes).
    if _state.get("target") != target or t < _state["t0"]:
        _state.update(target=target, t0=t, start=q.copy(),
                      goal=_inverse_kinematics(*target), integral=np.zeros(2))

    start, goal = _state["start"], _state["goal"]
    s = min(1.0, (t - _state["t0"]) / MOVE_TIME)
    delta = goal - start
    q_ref = start + delta * (10 * s ** 3 - 15 * s ** 4 + 6 * s ** 5)
    qd_ref = delta * (30 * s ** 2 - 60 * s ** 3 + 30 * s ** 4) / MOVE_TIME
    qdd_ref = delta * (60 * s - 180 * s ** 2 + 120 * s ** 3) / MOVE_TIME ** 2

    error = q_ref - q
    # Integrate only near the end of the move to remove steady-state offset.
    if s >= 1.0:
        _state["integral"] = np.clip(_state["integral"] + error * DT, -0.3, 0.3)

    accel = qdd_ref + KP * error + KD * (qd_ref - qd) + KI * _state["integral"]

    c2, s2 = math.cos(q[1]), math.sin(q[1])
    m11 = I1 + I2 + M1 * LC1 ** 2 + M2 * (L1 ** 2 + LC2 ** 2 + 2 * L1 * LC2 * c2)
    m12 = I2 + M2 * (LC2 ** 2 + L1 * LC2 * c2)
    m22 = I2 + M2 * LC2 ** 2
    mass = np.array([[m11, m12], [m12, m22]])

    h = -M2 * L1 * LC2 * s2
    coriolis = np.array([h * (2 * qd[0] * qd[1] + qd[1] ** 2), -h * qd[0] ** 2])

    g2 = M2 * LC2 * GRAV * math.cos(q[0] + q[1])
    gravity = np.array([(M1 * LC1 + M2 * L1) * GRAV * math.cos(q[0]) + g2, g2])

    torque = mass @ accel + coriolis + gravity + DAMPING * qd
    return [float(max(-15.0, min(15.0, u))) for u in torque]
