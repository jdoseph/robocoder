"""Cart-pole swing-up: energy pumping with cart centring, then LQR balance."""
import math

import numpy as np

M, m, l = 1.0, 0.1, 0.3          # cart mass, pole mass, pivot-to-COM distance
I = 0.0124                       # pole inertia about the pivot
g, b, c = 9.81, 0.1, 0.001       # gravity, cart damping, joint damping
DT, FMAX = 0.02, 3.0

# Swing-up and catch parameters
P = dict(ke=40.0, e_ref=0.015, kx=6.0, kv=2.0, x_lim=0.55, k_wall=40.0,
         catch_angle=0.3, catch_margin=0.2, delay=0.6)
W0 = 5.0                         # unstable pole rate about upright, rad/s


def _lqr_gain():
    """Discrete LQR about upright; state is (x, v, angle, angular velocity)."""
    inv = np.linalg.inv(np.array([[M + m, m * l], [m * l, I]]))
    A = np.zeros((4, 4))
    B = np.zeros((4, 1))
    A[0, 1] = A[2, 3] = 1.0
    acc = inv @ np.array([[-b, 0.0, 0.0], [0.0, m * g * l, -c]])
    A[1, 1:], A[3, 1:] = acc[0], acc[1]
    B[[1, 3], 0] = inv[:, 0]
    Ad = np.eye(4) + A * DT + A @ A * DT**2 / 2
    Bd = B * DT + A @ B * DT**2 / 2
    Q = np.diag([8.0, 1.0, 10.0, 1.0])
    R = np.array([[0.5]])
    S = Q.copy()
    for _ in range(2000):
        K = np.linalg.solve(R + Bd.T @ S @ Bd, Bd.T @ S @ Ad)
        S = Q + Ad.T @ S @ (Ad - Bd @ K)
    return K[0]


K = _lqr_gain()
_state = {"last_u": 0.0, "balancing": False}


def reset(seed: int) -> None:
    _state["last_u"] = 0.0
    _state["balancing"] = False


def _wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def _accels(v, th, w, force):
    s, co = math.sin(th), math.cos(th)
    a11, a12 = M + m, m * l * co
    r1 = force - b * v + m * l * w * w * s
    r2 = m * g * l * s - c * w
    det = a11 * I - a12 * a12
    return (I * r1 - a12 * r2) / det, (a11 * r2 - a12 * r1) / det


def control(obs: dict, t: float) -> list[float]:
    if t <= 0.0:
        reset(0)
    x, v = obs["cart_x"], obs["cart_v"]
    th, w = obs["pole_angle"], obs["pole_vel"]

    # Predict ahead to offset the possible actuation delay.
    h = P["delay"] * DT
    ax, aw = _accels(v, th, w, _state["last_u"])
    x, v = x + h * v, v + h * ax
    th, w = _wrap(th + h * w), w + h * aw

    if _state["balancing"]:
        if abs(th) > 0.6:
            _state["balancing"] = False
    elif abs(th) < P["catch_angle"] and abs(th + w / W0) < P["catch_margin"]:
        # th + w/W0 is the unstable mode; 3 N can hold it only below ~0.27 rad.
        _state["balancing"] = True

    if _state["balancing"]:
        u = -float(K @ np.array([x, v, th, w]))
    else:
        s, co = math.sin(th), math.cos(th)
        energy = 0.5 * I * w * w + m * g * l * (co - 1.0)
        # Desired cart acceleration: pump energy while pulling to the centre.
        drive = w * co
        if abs(w) < 0.2 and energy < -0.55:
            drive = -0.2          # kick off from the hanging rest position
        acc = P["ke"] * (energy - P["e_ref"]) * drive
        acc = max(-2.6, min(2.6, acc))
        acc -= P["kx"] * x + P["kv"] * v
        # Brake hard if the cart is projected to leave the safe zone.
        x_stop = x + v * abs(v) / (2 * 2.3)
        if abs(x_stop) > P["x_lim"]:
            acc -= P["k_wall"] * (x_stop - math.copysign(P["x_lim"], x_stop))
        # Force that yields this cart acceleration.
        thdd = (m * g * l * s - c * w - m * l * co * acc) / I
        u = (M + m) * acc + m * l * (co * thdd - w * w * s) + b * v

    u = max(-FMAX, min(FMAX, u))
    _state["last_u"] = u
    return [u]
