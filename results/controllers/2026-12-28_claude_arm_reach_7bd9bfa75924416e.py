"""Computed-torque control along a minimum-jerk joint trajectory."""
import math

L1, L2 = 0.5, 0.4
M1, M2 = 1.0, 0.8
LC1, LC2 = L1 / 2, L2 / 2
I1, I2 = M1 * L1**2 / 12, M2 * L2**2 / 12
G, DAMP, DT = 9.81, 0.5, 0.02
ELBOW_LIMIT = 2.6
MOVE_TIME = 1.2
KP, KD, KI = 100.0, 20.0, 80.0

_state = {}


def reset(seed: int) -> None:
    _state.clear()


def _wrap(a):
    return math.atan2(math.sin(a), math.cos(a))


def _ik(target, q):
    """Return the positive-elbow joint goal reaching target.

    The arm starts with a positive elbow angle. Keeping that sign means the arm
    never straightens on the way, which would swing the tip out of the workspace.
    """
    x, z = target
    c2 = (x * x + z * z - L1**2 - L2**2) / (2 * L1 * L2)
    q2 = min(ELBOW_LIMIT, math.acos(max(-1.0, min(1.0, c2))))
    q1 = math.atan2(z, x) - math.atan2(L2 * math.sin(q2), L1 + L2 * math.cos(q2))
    return [q[0] + _wrap(q1 - q[0]), q2]


def control(obs: dict, t: float) -> list[float]:
    q, qd = obs["q"], obs["qd"]
    target = list(obs["target"])
    if _state.get("target") != target or t < _state.get("t0", 0.0):
        _state.update(target=target, t0=t, start=list(q), goal=_ik(target, q), integral=[0.0, 0.0])

    # Minimum-jerk reference
    s = min(1.0, (t - _state["t0"]) / MOVE_TIME)
    pos = s**3 * (10 - 15 * s + 6 * s * s)
    vel = 30 * s * s * (1 - s) ** 2 / MOVE_TIME
    acc = 60 * s * (1 - s) * (1 - 2 * s) / MOVE_TIME**2

    a = []
    for i in range(2):
        delta = _state["goal"][i] - _state["start"][i]
        err = _state["start"][i] + delta * pos - q[i]
        derr = delta * vel - qd[i]
        if s >= 1.0:
            _state["integral"][i] = max(-0.1, min(0.1, _state["integral"][i] + err * DT))
        a.append(delta * acc + KP * err + KD * derr + KI * _state["integral"][i])

    # Inverse dynamics
    c2, s2 = math.cos(q[1]), math.sin(q[1])
    m22 = M2 * LC2**2 + I2
    m12 = m22 + M2 * L1 * LC2 * c2
    m11 = M1 * LC1**2 + I1 + M2 * L1**2 + m22 + 2 * M2 * L1 * LC2 * c2
    h = -M2 * L1 * LC2 * s2
    g2 = M2 * LC2 * G * math.cos(q[0] + q[1])
    g1 = (M1 * LC1 + M2 * L1) * G * math.cos(q[0]) + g2

    tau1 = m11 * a[0] + m12 * a[1] + h * (2 * qd[0] * qd[1] + qd[1] ** 2) + g1 + DAMP * qd[0]
    tau2 = m12 * a[0] + m22 * a[1] - h * qd[0] ** 2 + g2 + DAMP * qd[1]
    return [max(-15.0, min(15.0, tau1)), max(-15.0, min(15.0, tau2))]
