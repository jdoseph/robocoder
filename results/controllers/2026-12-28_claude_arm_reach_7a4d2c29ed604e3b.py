"""Inverse kinematics + smooth joint trajectory + computed-torque PID for the planar 2-link arm."""
import math

L1, L2 = 0.5, 0.4
M1, M2 = 1.0, 0.8
LC1, LC2 = L1 / 2, L2 / 2
I1, I2 = M1 * L1 ** 2 / 12, M2 * L2 ** 2 / 12
G, DAMP = 9.81, 0.5
KP, KD, KI = 100.0, 20.0, 200.0
I_MAX = 40.0       # limit on the integral term's contribution (rad/s^2)
TAU_MAX = 15.0
Q2_MAX = 2.58      # keep the elbow reference just inside its hard stop

_state = {}


def reset(seed: int) -> None:
    _state.clear()


def _ik(x, z):
    """Joint angles for the target, using the positive-elbow branch (matches start pose)."""
    c2 = (x * x + z * z - L1 ** 2 - L2 ** 2) / (2 * L1 * L2)
    q2 = min(Q2_MAX, math.acos(max(-1.0, min(1.0, c2))))
    q1 = math.atan2(z, x) - math.atan2(L2 * math.sin(q2), L1 + L2 * math.cos(q2))
    return q1, q2


def _wrap(a):
    return math.atan2(math.sin(a), math.cos(a))


def control(obs: dict, t: float) -> list[float]:
    q = obs["q"]
    w = obs["qd"]
    target = obs["target"]
    goal = _ik(*target)

    # Plan from the current pose at the start, or again if the target jumps.
    if (not _state or t < _state["t"]
            or math.dist(target, _state["target"]) > 0.05):
        dist = max(abs(_wrap(goal[0] - q[0])), abs(goal[1] - q[1]))
        _state.update(t0=t, t=t, q0=list(q), z=[0.0, 0.0],
                      T=max(0.6, min(1.5, 0.6 * dist + 0.3)),
                      target=list(target))
    dt = max(0.0, min(0.05, t - _state["t"]))
    _state["t"] = t

    # Minimum-jerk blend from the starting pose to the goal.
    T = _state["T"]
    x = max(0.0, min(1.0, (t - _state["t0"]) / T))
    s = x ** 3 * (10 - 15 * x + 6 * x * x)
    ds = 30 * x * x * (1 - x) ** 2 / T
    dds = 60 * x * (1 - x) * (1 - 2 * x) / T ** 2

    z = _state["z"]
    acc, err = [], []
    for i in range(2):
        q0 = _state["q0"][i]
        delta = goal[i] - q0
        if i == 0:
            delta = _wrap(delta)
        e = q0 + s * delta - q[i]
        if i == 0:
            e = _wrap(e)
        err.append(e)
        acc.append(dds * delta + KP * e + KD * (ds * delta - w[i]) + KI * z[i])

    q1, q2 = q
    w1, w2 = w
    c2, s2 = math.cos(q2), math.sin(q2)
    m11 = I1 + I2 + M1 * LC1 ** 2 + M2 * (L1 ** 2 + LC2 ** 2 + 2 * L1 * LC2 * c2)
    m12 = I2 + M2 * (LC2 ** 2 + L1 * LC2 * c2)
    m22 = I2 + M2 * LC2 ** 2
    h = -M2 * L1 * LC2 * s2
    g2 = M2 * LC2 * G * math.cos(q1 + q2)
    g1 = (M1 * LC1 + M2 * L1) * G * math.cos(q1) + g2

    tau = [m11 * acc[0] + m12 * acc[1] + h * (2 * w1 * w2 + w2 * w2) + g1 + DAMP * w1,
           m12 * acc[0] + m22 * acc[1] - h * w1 * w1 + g2 + DAMP * w2]

    # Integrate the tracking error, except while a torque is saturated (anti-windup).
    if all(abs(u) < TAU_MAX for u in tau):
        limit = I_MAX / KI
        for i in range(2):
            z[i] = max(-limit, min(limit, z[i] + err[i] * dt))

    return [max(-TAU_MAX, min(TAU_MAX, u)) for u in tau]
