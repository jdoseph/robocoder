"""LQR balance controller for the cart-pole."""
import numpy as np

M, m, L, g, dt = 1.0, 0.1, 0.6, 9.81, 0.02
l = L / 2


def _gains():
    # Linearised about upright; state = [x, v, angle, angle_rate].
    H = np.array([[M + m, m * l], [m * l, 4.0 / 3.0 * m * l * l]])
    Hinv = np.linalg.inv(H)
    acc_angle = Hinv @ np.array([0.0, m * g * l])
    acc_force = Hinv @ np.array([1.0, 0.0])
    A = np.zeros((4, 4))
    A[0, 1] = A[2, 3] = 1.0
    A[1, 2], A[3, 2] = acc_angle
    B = np.array([[0.0], [acc_force[0]], [0.0], [acc_force[1]]])
    Ad = np.eye(4) + A * dt + A @ A * dt ** 2 / 2
    Bd = (np.eye(4) * dt + A * dt ** 2 / 2) @ B
    Q = np.diag([1.0, 1.0, 10.0, 1.0])
    R = np.array([[0.1]])
    P = Q.copy()
    for _ in range(2000):
        K = np.linalg.solve(R + Bd.T @ P @ Bd, Bd.T @ P @ Ad)
        P = Q + Ad.T @ P @ (Ad - Bd @ K)
    return K[0]


K = _gains()


def control(obs: dict, t: float) -> list[float]:
    state = np.array([obs["cart_x"], obs["cart_v"], obs["pole_angle"], obs["pole_vel"]])
    force = float(-K @ state)
    return [max(-10.0, min(10.0, force))]
