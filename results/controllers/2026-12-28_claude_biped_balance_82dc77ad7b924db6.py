"""Balance controller: ankle (centre of pressure) feedback plus a hip strategy."""
import math

DT = 0.02
MASS = 10.6
G = 9.81
OMEGA = 4.0  # sqrt(g / com height)

_hip_cmd = 0.0


def reset(seed: int) -> None:
    global _hip_cmd
    _hip_cmd = 0.0


def _clip(v, lo, hi):
    return max(lo, min(hi, v))


def _com_x(p, q):
    """Horizontal centre-of-mass offset from the ankles (approximate masses)."""
    total = 0.0
    for i in (0, 3):
        thigh = p + q[i]
        shin = thigh + q[i + 1]
        s_t, s_s = math.sin(thigh), math.sin(shin)
        hip_x = 0.3 * s_t + 0.3 * s_s
        total += 2.75 * (hip_x + 0.2 * math.sin(p))  # half of the torso
        total += 1.4 * (0.3 * s_s + 0.15 * s_t)      # thigh
        total += 1.0 * (0.15 * s_s)                  # shin
    return total / MASS


def control(obs: dict, t: float) -> list[float]:
    global _hip_cmd
    if t < 1e-9:
        _hip_cmd = 0.0

    p = obs["torso_pitch"]
    pr = obs["torso_pitch_rate"]
    q = obs["q"]

    x = _com_x(p, q)
    v = 0.75 * obs["torso_vel"][0] + 0.1 * pr
    capture = x + v / OMEGA

    # Ankles: place the centre of pressure beyond the capture point.
    cop = _clip(2.8 * capture, -0.147, 0.147)
    tau = 0.5 * MASS * G * cop  # per ankle

    # Hips: bow toward the push once the capture point nears the foot edge.
    excess = math.copysign(max(abs(capture) - 0.04, 0.0), capture)
    # The cap keeps the torso inside its pitch limit while bowing.
    hip_des = _clip(-5.0 * excess + 0.3 * p + 0.05 * pr, -0.385, 0.385)
    # Move quickly into the bow, return slowly.
    rate = 9.0 if abs(hip_des) > abs(_hip_cmd) else 1.0
    _hip_cmd += _clip(hip_des - _hip_cmd, -rate * DT, rate * DT)

    action = [0.0] * 6
    for i in (0, 3):
        action[i] = _hip_cmd
        action[i + 1] = 0.0
        action[i + 2] = _clip(q[i + 2] + tau / 200.0, -0.8, 0.8)
    return action
