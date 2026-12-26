import numpy as np

M, m, L, g = 1.0, 0.1, 0.6, 9.81
l = L / 2
Ip = m * L * L / 3
ml = m * l
dt = 0.02


def _lqr():
    A2 = np.array([[M + m, ml], [ml, Ip]])
    Bf = np.linalg.solve(A2, [1.0, 0.0])
    Bt = np.linalg.solve(A2, [0.0, m * g * l])
    A = np.zeros((4, 4))
    A[0, 1] = 1
    A[2, 3] = 1
    A[1, 2] = Bt[0]
    A[3, 2] = Bt[1]
    B = np.array([0, Bf[0], 0, Bf[1]])
    Ad = np.eye(4) + A * dt + A @ A * dt * dt / 2
    Bd = (B * dt + A @ B * dt * dt / 2).reshape(4, 1)
    Q = np.diag([1.0, 1.0, 20.0, 1.0])
    R = 0.1
    P = Q.copy()
    K = np.zeros((1, 4))
    for _ in range(5000):
        K = np.linalg.solve(R + Bd.T @ P @ Bd, Bd.T @ P @ Ad)
        P = Q + Ad.T @ P @ (Ad - Bd @ K)
    return K.flatten()


_K = _lqr()


def control(obs: dict, t: float) -> list[float]:
    s = np.array([obs["cart_x"], obs["cart_v"], obs["pole_angle"], obs["pole_vel"]])
    u = -float(_K @ s)
    return [max(-10.0, min(10.0, u))]
