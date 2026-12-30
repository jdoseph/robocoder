"""Energy-pumping swing-up with rail protection, then LQR balance."""
import math

import numpy as np

M, m, l, I, g = 1.0, 0.1, 0.3, 0.0124, 9.81
b, c, DT, FMAX = 0.1, 0.001, 0.02, 3.0


def _lqr_gain():
    D = np.array([[M + m, m * l], [m * l, I]])
    Di = np.linalg.inv(D)
    Ac = np.zeros((4, 4))
    Ac[0, 1] = Ac[2, 3] = 1.0
    # accelerations as linear functions of [x, v, theta, omega]
    acc = Di @ np.array([[0, -b, 0, 0], [0, 0, m * g * l, -c]])
    Ac[1], Ac[3] = acc[0], acc[1]
    Bc = np.array([0.0, Di[0, 0], 0.0, Di[1, 0]]).reshape(4, 1)
    # zero-order hold via series expansion
    A, B, term = np.eye(4), np.zeros((4, 1)), np.eye(4)
    for k in range(1, 12):
        B = B + term @ Bc * DT / k
        term = term @ Ac * DT / k
        A = A + term
    Q = np.diag([3.0, 1.5, 10.0, 1.0])
    R = np.array([[0.2]])
    P = Q.copy()
    for _ in range(3000):
        K = np.linalg.solve(R + B.T @ P @ B, B.T @ P @ A)
        P = Q + A.T @ P @ (A - B @ K)
    return K[0]


K = _lqr_gain()
balancing = False


def reset(seed: int) -> None:
    global balancing
    balancing = False


def control(obs: dict, t: float) -> list[float]:
    global balancing
    x, v = obs["cart_x"], obs["cart_v"]
    th = math.atan2(math.sin(obs["pole_angle"]), math.cos(obs["pole_angle"]))
    w = obs["pole_vel"]
    s, co = math.sin(th), math.cos(th)

    if balancing:
        balancing = abs(th) < 0.6
    else:
        balancing = abs(th) < 0.35 and abs(w) < 2.8

    if balancing:
        # limit the position error so recentring never tips the pole hard
        xe = max(-0.25, min(0.25, x))
        u = -float(K @ np.array([xe, v, th, w]))
    else:
        # pump energy towards that of the upright pole (zero)
        E = 0.5 * I * w * w + m * g * l * (co - 1.0)
        drive = max(-1.0, min(1.0, 25.0 * (0.01 - E)))
        a = -2.6 * drive * math.tanh(8.0 * w * co) - 5.0 * x - 1.2 * v
        # brake if the stopping point approaches the end of the rail
        stop = x + v * abs(v) / (2 * 2.3)
        if abs(stop) > 0.6:
            a = -math.copysign(2.8, stop)
        # cart force that produces acceleration a
        alpha = (m * g * l * s - m * l * co * a - c * w) / I
        u = (M + m) * a + m * l * co * alpha - m * l * s * w * w + b * v

    return [max(-FMAX, min(FMAX, u))]
