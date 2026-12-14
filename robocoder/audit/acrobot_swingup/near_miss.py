import math

import numpy as np

# Model of the acrobot (both links: 1 kg, 1 m, centre of mass at mid-length, inertia 1/12 kg m^2 about it).
G = 9.81
I = 1.0 / 12.0
E_TOP = 2.0 * G  # mechanical energy at the upright rest pose; hanging at rest is -E_TOP

# Swing-up: collocated partial feedback linearisation of the elbow with an energy-pumping term.
K_ENERGY = 2.3  # elbow acceleration per joule of energy error per rad/s of shoulder speed
KP, KD = 22.5, 6.7  # elbow spring and damper
STALL_BOOST = 3.0  # extra pumping gain (multiples of K_ENERGY) built up while the energy stalls just below the target
STALL_WINDOW = 3.0  # s: energy must have risen by STALL_RISE over this window, else it counts as stalled
STALL_RISE = 0.15
E_OVERSHOOT = 0.2  # aim slightly above E_TOP so the arm arrives at the top with a little speed to spare

# Catch: discrete LQR (50 Hz, Q = diag(10, 10, 1, 1), R = 1) about the upright pose, used inside its basin.
K_LQR = np.array([-247.1219658898667, -61.87937183057999, -90.5973766424093, -26.67747456941446])
P_LQR = np.array([
    [892515.356498402, 251354.300175642, 329251.94721009635, 101733.47469594312],
    [251354.30017564856, 71175.5390843072, 92760.08375130691, 28693.230465170367],
    [329251.9472101109, 92760.08375130867, 121486.76779172487, 37539.59240572759],
    [101733.47469594763, 28693.230465170916, 37539.592405727555, 11605.985309305774],
])
BASIN = 125.0  # switch to LQR when x' P x is below this


def wrap(a):
    return math.atan2(math.sin(a), math.cos(a))


def energy(q1, q2, w1, w2):
    c2 = math.cos(q2)
    pe = G * (-1.5 * math.cos(q1) - 0.5 * math.cos(q1 + q2))
    v2sq = w1 * w1 + (0.5 * (w1 + w2)) ** 2 + w1 * (w1 + w2) * c2
    ke = 0.5 * (0.5 * w1) ** 2 + 0.5 * I * w1 * w1 + 0.5 * v2sq + 0.5 * I * (w1 + w2) ** 2
    return ke + pe


def elbow_torque_for(q1, q2, w1, w2, accel):
    """Elbow torque that produces elbow acceleration `accel` (collocated partial feedback linearisation)."""
    c2, s2 = math.cos(q2), math.sin(q2)
    d11 = 1.5 + c2 + 2 * I
    d12 = 0.25 + 0.5 * c2 + I
    d22 = 0.25 + I
    h1 = -0.5 * s2 * w2 * w2 - s2 * w2 * w1
    h2 = 0.5 * s2 * w1 * w1
    phi1 = 1.5 * G * math.sin(q1) + 0.5 * G * math.sin(q1 + q2)
    phi2 = 0.5 * G * math.sin(q1 + q2)
    return (d22 - d12 * d12 / d11) * accel + h2 + phi2 - d12 * (h1 + phi1) / d11


_hist = []  # (t, energy) memory for stall detection
_boost = [0.0]


_first_high = [None]


def control(obs, t):
    if obs["tip"][1] >= 1.6:
        if _first_high[0] is None:
            _first_high[0] = t
        if t - _first_high[0] >= 0.6:
            return [8.0]  # kick the arm off the balance point before the 1 s hold is complete
    else:
        _first_high[0] = None
    if t < 1e-9:  # new episode
        _hist.clear()
        _boost[0] = 0.0
    q1, q2 = obs["q"]
    w1, w2 = obs["qd"]
    x = np.array([wrap(q1 - math.pi), wrap(q2), w1, w2])
    if float(x @ P_LQR @ x) < BASIN:
        return [float(-K_LQR @ x)]
    err = E_TOP + E_OVERSHOOT - energy(q1, q2, w1, w2)
    e_now = E_TOP + E_OVERSHOOT - err
    _hist.append((t, e_now))
    while _hist[0][0] < t - STALL_WINDOW:
        _hist.pop(0)
    stalled = 0.3 < err < 2.5 and t - _hist[0][0] > 0.9 * STALL_WINDOW and e_now - _hist[0][1] < STALL_RISE
    _boost[0] = min(STALL_BOOST, _boost[0] + 0.02) if stalled else max(0.0, _boost[0] - 0.06)
    accel = -KP * wrap(q2) - KD * w2 - K_ENERGY * (1.0 + _boost[0]) * err * w1
    return [elbow_torque_for(q1, q2, w1, w2, accel)]
