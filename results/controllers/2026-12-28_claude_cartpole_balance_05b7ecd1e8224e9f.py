"""Cart-pole balancer: discrete-time LQR on the linearised dynamics."""
import numpy as np

_DT = 0.02
_M, _m, _l, _g = 1.0, 0.1, 0.3, 9.81  # _l is the half-length of the rod


def _gain():
    total = _M + _m
    den = _l * (4.0 / 3.0 * total - _m)
    # state: [x, v, theta, omega]
    a = np.zeros((4, 4))
    b = np.zeros((4, 1))
    a[0, 1] = a[2, 3] = 1.0
    a[3, 2] = total * _g / den
    b[3, 0] = -1.0 / den
    a[1, 2] = -_m * _l * a[3, 2] / total
    b[1, 0] = (1.0 - _m * _l * b[3, 0]) / total
    ad = np.eye(4) + a * _DT + a @ a * _DT**2 / 2
    bd = (np.eye(4) * _DT + a * _DT**2 / 2) @ b
    q = np.diag([2.0, 1.0, 10.0, 1.0])
    r = np.array([[0.1]])
    p = q.copy()
    for _ in range(3000):
        k = np.linalg.solve(r + bd.T @ p @ bd, bd.T @ p @ ad)
        p = q + ad.T @ p @ (ad - bd @ k)
    return k[0]


_K = _gain()


def control(obs: dict, t: float) -> list[float]:
    state = np.array([obs["cart_x"], obs["cart_v"], obs["pole_angle"], obs["pole_vel"]])
    force = float(-_K @ state)
    return [max(-10.0, min(10.0, force))]
