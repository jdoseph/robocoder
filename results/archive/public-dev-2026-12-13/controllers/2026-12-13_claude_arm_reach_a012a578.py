import math

L1, L2 = 0.5, 0.4
M1, M2 = 1.0, 0.8
G = 9.81
KP = (40.0, 10.0)
KD = (6.0, 1.3)
MAX_ERR = 0.4  # rad, clamp on setpoint error to avoid saturation windup


def _ik(x, z):
    c = (x * x + z * z - L1 * L1 - L2 * L2) / (2 * L1 * L2)
    c = max(-1.0, min(1.0, c))
    q2 = math.acos(c)  # elbow-positive solution (start pose has elbow > 0)
    q1 = math.atan2(z, x) - math.atan2(L2 * math.sin(q2), L1 + L2 * math.cos(q2))
    return q1, q2


def reset(seed: int) -> None:
    pass


def control(obs: dict, t: float) -> list[float]:
    q1, q2 = obs["q"]
    qd1, qd2 = obs["qd"]
    tx, tz = obs["target"]
    d1, d2 = _ik(tx, tz)

    a2 = q1 + q2
    g2 = M2 * G * (L2 / 2) * math.cos(a2)
    g1 = G * math.cos(q1) * (M1 * L1 / 2 + M2 * L1) + g2

    e1 = max(-MAX_ERR, min(MAX_ERR, d1 - q1))
    e2 = max(-MAX_ERR, min(MAX_ERR, d2 - q2))
    u1 = g1 + KP[0] * e1 - KD[0] * qd1
    u2 = g2 + KP[1] * e2 - KD[1] * qd2
    return [u1, u2]
