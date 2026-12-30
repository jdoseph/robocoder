"""Balance by ankle torque (centre of pressure control) plus a hip strategy.

Angle convention: right-hand rotation about +y. A segment hanging down at absolute
angle a points along (-sin a, -cos a); the torso points along (sin p, cos p).
"""
import math

KP, KV = 200.0, 10.0
G = 9.81
M_TORSO, M_THIGH, M_SHIN, M_FOOT = 5.5, 1.3, 1.0, 0.6  # per leg for leg parts
TORSO_COM = 0.2  # assumed height of torso COM above the hip
L = 0.3


def _clip(x, lo, hi):
    return max(lo, min(hi, x))


def _com(obs):
    """COM x, height and x velocity relative to the ankles (averaged over legs)."""
    p, pd = obs["torso_pitch"], obs["torso_pitch_rate"]
    q, qd = obs["q"], obs["qd"]
    xs = zs = vs = 0.0
    total = M_TORSO + 2 * (M_THIGH + M_SHIN + M_FOOT)
    for i in (0, 3):
        a1, w1 = p + q[i], pd + qd[i]                  # thigh
        a2, w2 = a1 + q[i + 1], w1 + qd[i + 1]         # shin
        # positions relative to the ankle
        kx, kz = L * math.sin(a2), L * math.cos(a2)
        hx, hz = kx + L * math.sin(a1), kz + L * math.cos(a1)
        kv = L * math.cos(a2) * w2
        hv = kv + L * math.cos(a1) * w1
        # half of the torso is attributed to each leg
        mt = M_TORSO / 2
        xs += mt * (hx + TORSO_COM * math.sin(p))
        zs += mt * (hz + TORSO_COM * math.cos(p))
        vs += mt * (hv + TORSO_COM * math.cos(p) * pd)
        xs += M_THIGH * (kx + hx) / 2 + M_SHIN * kx / 2
        zs += M_THIGH * (kz + hz) / 2 + M_SHIN * kz / 2
        vs += M_THIGH * (kv + hv) / 2 + M_SHIN * kv / 2
    return xs / total, zs / total + 0.05, vs / total, total


def control(obs: dict, t: float) -> list[float]:
    x, z, v, mass = _com(obs)
    w = math.sqrt(G / max(z, 0.3))
    xi = x + v / w  # capture point

    # Centre of pressure beyond the capture point, limited by the foot length.
    cop = _clip(2.8 * xi + 0.3 * x, -0.14, 0.14)
    tau = mass * G * cop / 2  # per ankle

    # Hip strategy: bend the torso toward the fall once the capture point is far out.
    excess = math.copysign(max(abs(xi) - 0.035, 0.0), xi)
    # Capped well inside the 0.5 rad limit: the torso overshoots the target by ~0.1 rad.
    pitch_des = _clip(5.0 * excess + 0.8 * xi, -0.3, 0.3)

    p, pd = obs["torso_pitch"], obs["torso_pitch_rate"]
    q, qd = obs["q"], obs["qd"]
    knee = 0.08
    out = [0.0] * 6
    for side, i in enumerate((0, 3)):
        hip = -knee / 2 - pitch_des + 0.6 * (p - pitch_des) + 0.1 * pd
        if obs["foot_contact"][side]:
            ankle = q[i + 2] + (tau + KV * qd[i + 2]) / KP
        else:
            # swinging/lifted foot: keep it level so it lands flat
            ankle = -(p + q[i] + q[i + 1])
        out[i] = _clip(hip, -1.2, 1.2)
        out[i + 1] = knee
        out[i + 2] = _clip(ankle, -0.8, 0.8)
    return out
