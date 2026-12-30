"""Cart-pole swing-up: energy pumping with rail centring, then LQR balance."""
import math

import numpy as np

M, m, L, I = 1.0, 0.1, 0.3, 0.0124  # L = pivot to pole centre of mass
G, B, C, DT, FMAX = 9.81, 0.1, 0.001, 0.02, 3.0

P = {"ke": 40.0, "kx": 8.0, "kv": 2.5, "xmax": 0.45, "kw": 60.0,
     "e_ref": 0.01, "catch": 0.3, "amax": 2.2}


def _deriv(s, f):
    x, v, th, w = s
    sn, cs = math.sin(th), math.cos(th)
    a11, a12 = M + m, m * L * cs
    r1 = f - B * v + m * L * sn * w * w
    r2 = m * G * L * sn - C * w
    det = a11 * I - a12 * a12
    return np.array([v, (I * r1 - a12 * r2) / det, w, (a11 * r2 - a12 * r1) / det])


def _lqr():
    A = np.zeros((4, 4))
    for i in range(4):
        e = np.zeros(4)
        e[i] = 1e-6
        A[:, i] = (_deriv(e, 0.0) - _deriv(-e, 0.0)) / 2e-6
    b = (_deriv(np.zeros(4), 1e-6) - _deriv(np.zeros(4), -1e-6)) / 2e-6
    Ad = np.eye(4) + A * DT + A @ A * DT**2 / 2
    Bd = (b * DT + A @ b * DT**2 / 2).reshape(4, 1)
    Q = np.diag([4.0, 1.0, 10.0, 1.0])
    R = np.array([[0.5]])
    S = Q.copy()
    for _ in range(3000):
        K = np.linalg.solve(R + Bd.T @ S @ Bd, Bd.T @ S @ Ad)
        S = Q + Ad.T @ S @ (Ad - Bd @ K)
    return K[0]


K = _lqr()
_state = {"balancing": False, "last": 0.0}


def reset(seed: int) -> None:
    _state["balancing"] = False
    _state["last"] = 0.0


def control(obs: dict, t: float) -> list[float]:
    s = np.array([obs["cart_x"], obs["cart_v"], obs["pole_angle"], obs["pole_vel"]], float)
    # Predict half a step ahead to offset a possible actuation delay.
    s = s + 0.5 * DT * _deriv(s, _state["last"])
    x, v, th, w = (float(q) for q in s)
    th = math.atan2(math.sin(th), math.cos(th))

    if _state["balancing"]:
        if abs(th) > 0.6:
            _state["balancing"] = False
    elif abs(th) < P["catch"] and abs(th + w / 5.0) < 0.22:
        # th + w/5 measures the unstable motion (the pole's divergence rate is about 5/s).
        _state["balancing"] = True

    if _state["balancing"]:
        # Limit the position error so recentring never overwhelms balancing.
        f = -float(K @ np.array([max(-0.25, min(0.25, x)), v, th, w]))
    else:
        f = _swing(x, v, th, w)
    f = max(-FMAX, min(FMAX, f))
    _state["last"] = f
    return [f]


def _swing(x, v, th, w):
    # Pole energy relative to resting upright.
    E = 0.5 * I * w * w + m * G * L * (math.cos(th) - 1.0)
    # dE/dt = -m L cos(th) w a, so this cart acceleration drives E to e_ref.
    a = P["ke"] * (E - P["e_ref"]) * math.tanh(P["kw"] * w * math.cos(th) / 10.0)
    # Cap the pumping term so it cannot drown out the rail-centring terms below
    # (the motor only gives about 2.7 m/s^2).
    a = max(-P["amax"], min(P["amax"], a))
    a -= P["kx"] * x + P["kv"] * v
    over = abs(x) - P["xmax"]
    if over > 0:
        a -= math.copysign(40.0 * over, x)
    # Convert the desired cart acceleration into a force.
    sn, cs = math.sin(th), math.cos(th)
    thdd = (m * G * L * sn - C * w - m * L * cs * a) / I
    return (M + m) * a + B * v + m * L * (cs * thdd - sn * w * w)
