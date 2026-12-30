"""Inverse kinematics + smooth joint trajectory + computed-torque control."""
import math

DT = 0.02
L1, L2 = 0.5, 0.4
M1, M2 = 1.0, 0.8
LC1, LC2 = L1 / 2, L2 / 2
I1, I2 = M1 * L1**2 / 12, M2 * L2**2 / 12
G = 9.81
DAMP = 0.5
ELBOW_LIMIT = 2.6

MOVE_TIME = 1.0            # s, duration of the reference motion
KP, KD, KI = 100.0, 20.0, 150.0

_state = {}


def reset(seed: int) -> None:
    _state.clear()


def _wrap(a):
    return math.atan2(math.sin(a), math.cos(a))


def _ik(x, z, q):
    """Joint angles reaching (x, z), always on the positive-elbow branch.

    The arm starts with a positive elbow angle. Switching to the negative
    branch sweeps through the straight pose, which swings the end effector out
    to full reach and outside the workspace.
    """
    c2 = (x * x + z * z - L1**2 - L2**2) / (2 * L1 * L2)
    c2 = max(math.cos(ELBOW_LIMIT), min(1.0, c2))
    q2 = math.acos(c2)
    q1 = math.atan2(z, x) - math.atan2(L2 * math.sin(q2), L1 + L2 * math.cos(q2))
    return q[0] + _wrap(q1 - q[0]), q2


def control(obs: dict, t: float) -> list[float]:
    q, qd, target = obs["q"], obs["qd"], obs["target"]

    if "goal" not in _state or _state["target"] != list(target):
        _state.update(target=list(target), goal=_ik(target[0], target[1], q),
                      start=list(q), t0=t, integral=[0.0, 0.0])

    # Minimum-jerk reference from the start pose to the goal pose.
    s = max(0.0, min(1.0, (t - _state["t0"]) / MOVE_TIME))
    pos = s**3 * (10 - 15 * s + 6 * s * s)
    vel = 30 * s * s * (1 - s) ** 2 / MOVE_TIME
    acc = 60 * s * (1 - s) * (1 - 2 * s) / MOVE_TIME**2

    v = []
    for i in range(2):
        delta = _state["goal"][i] - _state["start"][i]
        err = _state["start"][i] + pos * delta - q[i]
        derr = vel * delta - qd[i]
        _state["integral"][i] = max(-0.05, min(0.05, _state["integral"][i] + err * DT))
        v.append(acc * delta + KP * err + KD * derr + KI * _state["integral"][i])

    # Rigid-body dynamics.
    c2, s2 = math.cos(q[1]), math.sin(q[1])
    m11 = I1 + I2 + M1 * LC1**2 + M2 * (L1**2 + LC2**2 + 2 * L1 * LC2 * c2)
    m12 = I2 + M2 * (LC2**2 + L1 * LC2 * c2)
    m22 = I2 + M2 * LC2**2
    h = -M2 * L1 * LC2 * s2
    cor = (h * (2 * qd[0] * qd[1] + qd[1] ** 2), -h * qd[0] ** 2)
    g2 = M2 * LC2 * G * math.cos(q[0] + q[1])
    g1 = (M1 * LC1 + M2 * L1) * G * math.cos(q[0]) + g2

    tau1 = m11 * v[0] + m12 * v[1] + cor[0] + g1 + DAMP * qd[0]
    tau2 = m12 * v[0] + m22 * v[1] + cor[1] + g2 + DAMP * qd[1]
    return [max(-15.0, min(15.0, tau1)), max(-15.0, min(15.0, tau2))]
