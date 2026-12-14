import math
import numpy as np

_G = 9.81
_B = 0.01          # joint viscous damping
_TAU_MAX = 8.0
_E_DES = 2.0 * _G  # potential energy at upright (kinetic energy zero)
_K_PUMP = 2.0
_Q = np.diag([10.0, 10.0, 1.0, 1.0])
_R = np.array([[1.0]])
_V_THR = 30.0


def _wrap(a):
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def _mass(q2):
    c2 = math.cos(q2)
    return np.array([[5.0 / 3.0 + c2, 1.0 / 3.0 + 0.5 * c2],
                     [1.0 / 3.0 + 0.5 * c2, 1.0 / 3.0]])


def _accel(q1, q2, d1, d2, tau):
    h = -0.5 * math.sin(q2)
    c1 = h * (2.0 * d1 * d2 + d2 * d2)
    c2 = -h * d1 * d1
    a2 = q1 + q2
    g1 = 1.5 * _G * math.sin(q1) + 0.5 * _G * math.sin(a2)
    g2 = 0.5 * _G * math.sin(a2)
    rhs = np.array([-c1 - g1 - _B * d1, tau - c2 - g2 - _B * d2])
    return np.linalg.solve(_mass(q2), rhs)


def _energy(q1, q2, d1, d2):
    dq = np.array([d1, d2])
    ke = 0.5 * dq @ _mass(q2) @ dq
    pe = -_G * (1.5 * math.cos(q1) + 0.5 * math.cos(q1 + q2))
    return ke + pe


def _expm(m):
    res = np.eye(m.shape[0])
    term = np.eye(m.shape[0])
    for k in range(1, 25):
        term = term @ m / k
        res = res + term
    return res


def _design_lqr():
    dt = 0.02

    def f(x, u):
        qdd = _accel(x[0], x[1], x[2], x[3], u)
        return np.array([x[2], x[3], qdd[0], qdd[1]])

    x0 = np.array([math.pi, 0.0, 0.0, 0.0])
    eps = 1e-6
    A = np.zeros((4, 4))
    for i in range(4):
        dx = np.zeros(4)
        dx[i] = eps
        A[:, i] = (f(x0 + dx, 0.0) - f(x0 - dx, 0.0)) / (2 * eps)
    B = ((f(x0, eps) - f(x0, -eps)) / (2 * eps)).reshape(4, 1)
    M = np.zeros((5, 5))
    M[:4, :4] = A * dt
    M[:4, 4:] = B * dt
    E = _expm(M)
    Ad = E[:4, :4]
    Bd = E[:4, 4:]
    P = _Q.copy()
    for _ in range(5000):
        S = _R + Bd.T @ P @ Bd
        K = np.linalg.solve(S, Bd.T @ P @ Ad)
        Pn = _Q + Ad.T @ P @ Ad - Ad.T @ P @ Bd @ K
        if np.max(np.abs(Pn - P)) < 1e-10:
            P = Pn
            break
        P = Pn
    K = np.linalg.solve(_R + Bd.T @ P @ Bd, Bd.T @ P @ Ad)
    return K, P


_K, _P = _design_lqr()


def control(obs, t):
    q1, q2 = obs["q"]
    d1, d2 = obs["qd"]
    e = np.array([_wrap(q1 - math.pi), _wrap(q2), d1, d2])
    V = float(e @ _P @ e)
    if V < _V_THR:
        u = float((-_K @ e)[0])
    else:
        E = _energy(q1, q2, d1, d2)
        u = _K_PUMP * (E - _E_DES) * d1
    u = max(-_TAU_MAX, min(_TAU_MAX, u))
    return [float(u)]
