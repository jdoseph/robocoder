"""Balance controller: ankle (centre of pressure) + hip (torso lean) strategy.

Internally every joint uses the right-hand +y convention. The sign of the hip and
ankle joints in the observation is identified by a tiny probe at the start.
"""
import math

KP, KV = 200.0, 10.0
P = dict(kx=3.0, kv=1.1, pmax=0.142, lean=3.2, leanv=0.0, hkp=260.0, hkd=7.0,
         dmax=0.45, xoff=0.0, cancel=1.0)

_s = {}


def reset(seed: int) -> None:
    _s.clear()
    _s.update(n=0, sh=1.0, sa=1.0, ch=0.0, ca=0.0)


reset(0)


def _com(pitch, rate, legs, legrates):
    """CoM position and x velocity relative to the ankles, averaged over legs."""
    x = z = vx = 0.0
    for (h, k, a), (dh, dk, da) in zip(legs, legrates):
        a1, w1 = pitch + h, rate + dh
        a2, w2 = a1 + k, w1 + dk
        # ankle relative to hip
        ax = -0.3 * math.sin(a1) - 0.3 * math.sin(a2)
        az = -0.3 * math.cos(a1) - 0.3 * math.cos(a2)
        avx = -0.3 * math.cos(a1) * w1 - 0.3 * math.cos(a2) * w2
        # (mass, x, z, vx) relative to hip
        parts = [
            (2.75, 0.2 * math.sin(pitch), 0.2 * math.cos(pitch), 0.2 * math.cos(pitch) * rate),
            (1.3, -0.15 * math.sin(a1), -0.15 * math.cos(a1), -0.15 * math.cos(a1) * w1),
            (1.0, -0.3 * math.sin(a1) - 0.15 * math.sin(a2),
             -0.3 * math.cos(a1) - 0.15 * math.cos(a2),
             -0.3 * math.cos(a1) * w1 - 0.15 * math.cos(a2) * w2),
            (0.6, ax, az, avx),
        ]
        for m, px, pz, pvx in parts:
            x += m * (px - ax)
            z += m * (pz - az)
            vx += m * (pvx - avx)
    total = 2 * (2.75 + 1.3 + 1.0 + 0.6)
    return x / total, z / total, vx / total


def control(obs: dict, t: float) -> list[float]:
    n = _s["n"]
    _s["n"] = n + 1
    q, qd = obs["q"], obs["qd"]
    pitch, rate = obs["torso_pitch"], obs["torso_pitch_rate"]

    # Probe the joint sign conventions.
    if n < 18:
        if 1 <= n <= 6:
            _s["ca"] += 0.5 * (qd[2] + qd[5]) * obs["torso_vel"][0]
        elif 11 <= n <= 16:
            _s["ch"] += 0.5 * (qd[0] + qd[3]) * rate
        if n == 7:
            _s["sa"] = -1.0 if _s["ca"] > 0 else 1.0
        if n == 17:
            _s["sh"] = -1.0 if _s["ch"] > 0 else 1.0
        if n < 4:
            return [0.0, 0.0, 0.02, 0.0, 0.0, 0.02]
        if 10 <= n < 14:
            return [0.03, 0.0, 0.0, 0.03, 0.0, 0.0]
        if n < 17:
            return [0.0] * 6

    sh, sa = _s["sh"], _s["sa"]
    sign = (sh, 1.0, sa)
    legs = [[sign[j] * q[i + j] for j in range(3)] for i in (0, 3)]
    rates = [[sign[j] * qd[i + j] for j in range(3)] for i in (0, 3)]

    x, z, vx = _com(pitch, rate, legs, rates)
    z = max(z, 0.3)
    xi = x - P["xoff"] + P["kv"] * vx * math.sqrt(z / 9.81)

    # Ankle: place the centre of pressure beyond the capture point.
    cop = max(-P["pmax"], min(P["pmax"], P["kx"] * xi))
    tau_a = 0.5 * 10.6 * 9.81 * cop

    # Hip: bend the torso toward the fall to push the CoM back.
    des = max(-P["dmax"], min(P["dmax"], P["lean"] * xi + P["leanv"] * vx))
    tau_h = 0.5 * (P["hkp"] * (pitch - des) + P["hkd"] * rate)

    out = []
    for leg, legrate in zip(legs, rates):
        h, k, a = leg
        da = legrate[2]
        th = h + tau_h / KP  # servo damping is deliberately kept at the hip
        ta = a + (tau_a + P["cancel"] * KV * da) / KP
        out += [sh * th, 0.0, sa * ta]
    return out
