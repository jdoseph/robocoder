"""Cart-pole swing-up: energy pumping with cart centring, then LQR balancing."""

import math

import numpy as np

M, m, D, J = 1.0, 0.1, 0.03, 0.0124  # D = pole mass * COM distance
G, B, C, DT = 9.81, 0.1, 0.001, 0.02
FMAX = 3.0

# swing-up
K_E = 40.0      # energy gain
K_X = 6.0       # cart spring
K_V = 1.5       # cart damper
E_REF = 0.01    # energy target (0 = upright at rest); slightly above for losses
X_LIM = 0.45    # soft rail limit, m
K_LIM = 60.0    # stiffness beyond the soft limit
A_PUMP = 2.5    # cap on pumping acceleration, so the cart terms can override it


def _lqr():
    """Discrete LQR about upright, state (x, v, angle, rate)."""
    det = (M + m) * J - D * D
    A = np.array([
        [0, 1, 0, 0],
        [0, -J * B / det, -D * D * G / det, D * C / det],
        [0, 0, 0, 1],
        [0, D * B / det, (M + m) * D * G / det, -(M + m) * C / det],
    ])
    b = np.array([[0], [J / det], [0], [-D / det]])
    Ad = np.eye(4) + A * DT + A @ A * DT**2 / 2 + A @ A @ A * DT**3 / 6
    Bd = (np.eye(4) * DT + A * DT**2 / 2 + A @ A * DT**3 / 6) @ b
    Q = np.diag([10.0, 1.0, 20.0, 1.0])
    R = np.array([[0.5]])
    S = Q.copy()
    for _ in range(2000):
        K = np.linalg.solve(R + Bd.T @ S @ Bd, Bd.T @ S @ Ad)
        S = Q + Ad.T @ S @ (Ad - Bd @ K)
    return K[0]


K = _lqr()
_balancing = False


def reset(seed: int) -> None:
    global _balancing
    _balancing = False


def control(obs: dict, t: float) -> list[float]:
    global _balancing
    x, v = obs["cart_x"], obs["cart_v"]
    th = math.remainder(obs["pole_angle"], 2 * math.pi)
    w = obs["pole_vel"]

    if _balancing:
        _balancing = abs(th) < 0.6
    else:
        # catch only when near upright and moving so that it can be held
        # (th + w / 5 is roughly the unstable mode of the free pole)
        _balancing = abs(th) < 0.35 and abs(w) < 2.5 and abs(th + w / 5.0) < 0.2

    if _balancing:
        # limit the position error so re-centring never demands a big lean
        x_err = max(-0.25, min(0.25, x))
        force = -float(K @ np.array([x_err, v, th, w]))
    else:
        s, c = math.sin(th), math.cos(th)
        energy = 0.5 * J * w * w + D * G * (c - 1.0)
        drive = w * c
        if abs(w) < 0.3 and c < -0.9:  # kick off from rest at the bottom
            drive = -0.3 if th > 0 else 0.3  # same sign as the natural swing
        pump = max(-A_PUMP, min(A_PUMP, K_E * (energy - E_REF) * drive))
        # desired cart acceleration
        a = pump - K_X * x - K_V * v
        if abs(x) > X_LIM:
            a -= K_LIM * (x - math.copysign(X_LIM, x))
        # force that produces that acceleration (partial feedback linearisation)
        th_acc = (D * G * s - D * c * a - C * w) / J
        force = (M + m) * a + D * c * th_acc - D * s * w * w + B * v

    return [max(-FMAX, min(FMAX, force))]
