"""Cart-pole swing-up: energy pumping, then LQR balance about upright."""
import math

import numpy as np

# Nominal physics (TASK.md): cart mass, pole mass, pole inertia about pivot,
# pivot-to-COM distance, gravity, cart damping, joint damping, control step.
M, m, I, l, g = 1.0, 0.1, 0.0124, 0.3, 9.81
b, c, DT = 0.1, 0.001, 0.02
FMAX = 3.0


def _lqr_gain():
    """Discrete LQR gain for state [x, v, theta, omega] linearised at upright."""
    det = (M + m) * I - (m * l) ** 2
    A = np.array([
        [0.0, 1.0, 0.0, 0.0],
        [0.0, -I * b / det, -(m * l) ** 2 * g / det, m * l * c / det],
        [0.0, 0.0, 0.0, 1.0],
        [0.0, m * l * b / det, (M + m) * m * g * l / det, -(M + m) * c / det],
    ])
    B = np.array([[0.0], [I / det], [0.0], [-m * l / det]])
    Ad, term, S = np.eye(4), np.eye(4), np.eye(4) * DT
    for i in range(1, 12):
        term = term @ A * (DT / i)
        Ad = Ad + term
        S = S + term * (DT / (i + 1))
    Bd = S @ B
    Q = np.diag([10.0, 1.0, 10.0, 1.0])
    R = np.array([[0.3]])
    X = Q.copy()
    for _ in range(2000):
        K = np.linalg.solve(R + Bd.T @ X @ Bd, Bd.T @ X @ Ad)
        X = Q + Ad.T @ X @ (Ad - Bd @ K)
    return K[0]


K = _lqr_gain()
_last_force = 0.0
_balancing = False


def reset(seed: int) -> None:
    global _last_force, _balancing
    _last_force = 0.0
    _balancing = False


def _accel(v, th, w, force):
    """Cart and pole accelerations from the nominal model."""
    s, co = math.sin(th), math.cos(th)
    r1 = force - b * v + m * l * w * w * s
    r2 = m * g * l * s - c * w
    k = m * l * co
    det = (M + m) * I - k * k
    return (I * r1 - k * r2) / det, ((M + m) * r2 - k * r1) / det


def control(obs: dict, t: float) -> list[float]:
    global _last_force, _balancing
    x = float(obs["cart_x"])
    v = float(obs["cart_v"])
    th = float(obs["pole_angle"])
    w = float(obs["pole_vel"])

    # Predict half a step ahead to offset the possible actuation delay.
    h = 0.5 * DT
    a, al = _accel(v, th, w, _last_force)
    x, v, th, w = x + h * v, v + h * a, th + h * w, w + h * al
    th = math.atan2(math.sin(th), math.cos(th))

    # Catch only when the pole is near the top and not moving too fast to stop.
    if _balancing and abs(th) > 0.6:
        _balancing = False
    if not _balancing and abs(th) < 0.35 and abs(th + w / 5.0) < 0.22:
        _balancing = True

    if _balancing:
        # Limit the position error so recentring never overpowers balancing.
        xe = max(-0.25, min(0.25, x))
        force = -float(K @ np.array([xe, v, th, w]))
    else:
        # Energy relative to upright at rest; aim very slightly above it.
        energy = 0.5 * I * w * w + m * g * l * (math.cos(th) - 1.0)
        d = w * math.cos(th)
        direction = math.tanh(d / 0.3) if abs(d) > 1e-3 else 1.0
        u = 60.0 * (energy - 0.02 * m * g * l) * direction
        u = max(-2.5, min(2.5, u))
        u -= 6.0 * x + 2.0 * v
        if abs(x) > 0.5:  # soft wall before the rail ends
            u -= 40.0 * (x - math.copysign(0.5, x)) + 4.0 * v
        # Force that gives the cart acceleration u (partial linearisation).
        s, co = math.sin(th), math.cos(th)
        al = (m * g * l * s - c * w - m * l * co * u) / I
        force = (M + m) * u + m * l * co * al - m * l * w * w * s + b * v

    force = max(-FMAX, min(FMAX, force))
    _last_force = force
    return [force]
