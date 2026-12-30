"""Acrobot swing-up: energy pumping, then sampling MPC, then LQR balance.

1. Pump: the elbow is servoed to q2_des = amp * tanh(p1 / P_SOFT), where p1 is
   the shoulder momentum, which adds energy to the passive shoulder.
2. Steer: once the arm has enough energy, a cross-entropy-method MPC searches
   torque sequences on the nominal model for one that brings the arm to the top.
3. Catch: the LQR is rolled out on the nominal model and takes over only if
   that rollout really ends balanced.
"""
import math
import time

import numpy as np

G = 9.81
DT = 0.02
DAMP = 0.01
UMAX = 8.0

P_SOFT = 0.4  # shoulder momentum scale at which the elbow swing saturates
KP, KD = 100.0, 18.0  # elbow servo: stiff, so it lags the shoulder only slightly

MPC_ENERGY = 8.0  # [J] hand over from pumping to MPC (upright at rest is 2*G)
H = 0.05          # MPC integration step [s]
STEPS = 30        # MPC horizon: 1.5 s
SAMPLES = 400
ITERS = 2
ELITES = 30
KNOT = 4          # MPC steps between noise knots (0.2 s)
BUDGET = 40.0     # [s] total planning time before the sample count is cut


def _wrap(a):
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def _lqr_gain():
    d11, d12, d22 = 8.0 / 3.0, 5.0 / 6.0, 1.0 / 3.0
    d = np.array([[d11, d12], [d12, d22]])
    kg = -G * np.array([[2.0, 0.5], [0.5, 0.5]])
    di = np.linalg.inv(d)
    a = np.zeros((4, 4))
    a[:2, 2:] = np.eye(2)
    a[2:, :2] = -di @ kg
    a[2:, 2:] = -di * DAMP
    b = np.zeros((4, 1))
    b[2:, 0] = di[:, 1]
    # zero-order-hold discretisation by series expansion
    m = np.zeros((5, 5))
    m[:4, :4] = a * DT
    m[:4, 4:] = b * DT
    exp, term = np.eye(5), np.eye(5)
    for k in range(1, 20):
        term = term @ m / k
        exp = exp + term
    ad, bd = exp[:4, :4], exp[:4, 4:]
    q = np.eye(4)
    r = np.eye(1)
    p = q.copy()
    for _ in range(5000):
        k = np.linalg.solve(r + bd.T @ p @ bd, bd.T @ p @ ad)
        pn = q + ad.T @ p @ (ad - bd @ k)
        converged = np.abs(pn - p).max() < 1e-9 * np.abs(p).max()
        p = pn
        if converged:
            break
    return [float(v) for v in k[0]], p


K, P = _lqr_gain()

# linear interpolation from noise knots to MPC steps
_NKNOTS = (STEPS - 1) // KNOT + 2
_BASIS = np.array([[max(0.0, 1.0 - abs(i / KNOT - j)) for j in range(_NKNOTS)]
                   for i in range(STEPS)])
_GRID = np.arange(STEPS) * H

_balancing = False
_planning = False
_prev_u = 0.0
_plan = np.zeros(STEPS)
_spent = 0.0
_rng = np.random.default_rng(0)


def reset(seed: int) -> None:
    global _balancing, _planning, _prev_u, _plan, _spent, _rng
    _balancing = False
    _planning = False
    _prev_u = 0.0
    _plan = np.zeros(STEPS)
    _spent = 0.0
    _rng = np.random.default_rng(seed)


def _lqr(q1, q2, w1, w2):
    u = -(K[0] * _wrap(q1 - math.pi) + K[1] * _wrap(q2) + K[2] * w1 + K[3] * w2)
    return max(-UMAX, min(UMAX, u))


def _terms(q1, q2, w1, w2):
    """Mass matrix and bias forces (Coriolis + gravity + damping), unit masses."""
    c = math.cos(q2)
    h = -0.5 * math.sin(q2)
    s12 = math.sin(q1 + q2)
    d11 = 5.0 / 3.0 + c
    d12 = 1.0 / 3.0 + 0.5 * c
    d22 = 1.0 / 3.0
    b1 = h * (2.0 * w1 * w2 + w2 * w2) + 1.5 * G * math.sin(q1) + 0.5 * G * s12 + DAMP * w1
    b2 = -h * w1 * w1 + 0.5 * G * s12 + DAMP * w2
    return d11, d12, d22, b1, b2


def _deriv(q1, q2, w1, w2, u):
    d11, d12, d22, b1, b2 = _terms(q1, q2, w1, w2)
    r1, r2 = -b1, u - b2
    det = d11 * d22 - d12 * d12
    return w1, w2, (d22 * r1 - d12 * r2) / det, (d11 * r2 - d12 * r1) / det


def _step(s, u, dt=DT):
    k1 = _deriv(*s, u)
    k2 = _deriv(*[x + 0.5 * dt * k for x, k in zip(s, k1)], u)
    k3 = _deriv(*[x + 0.5 * dt * k for x, k in zip(s, k2)], u)
    k4 = _deriv(*[x + dt * k for x, k in zip(s, k3)], u)
    return [x + dt / 6.0 * (a + 2 * b + 2 * c + d)
            for x, a, b, c, d in zip(s, k1, k2, k3, k4)]


def _catchable(s, prev_u):
    """True if the LQR, started now, balances the nominal model."""
    # cheap rejection far from the top
    if -math.cos(s[0]) - math.cos(s[0] + s[1]) < 1.4:
        return False
    for i in range(125):  # 2.5 s
        u = _lqr(*s)
        s = _step(s, prev_u)
        prev_u = u
        if abs(s[2]) > 15.0 or abs(s[3]) > 25.0:
            return False
        z = -math.cos(s[0]) - math.cos(s[0] + s[1])
        if z < (1.6 if i > 60 else 0.8):
            return False
    return abs(_wrap(s[0] - math.pi)) < 0.15 and abs(_wrap(s[1])) < 0.3


def _accel(q1, q2, w1, w2, u):
    """Vectorised joint accelerations."""
    c = np.cos(q2)
    h = -0.5 * np.sin(q2)
    g12 = 0.5 * G * np.sin(q1 + q2)
    d11 = 5.0 / 3.0 + c
    d12 = 1.0 / 3.0 + 0.5 * c
    r1 = -(h * w2 * (2.0 * w1 + w2) + 1.5 * G * np.sin(q1) + g12 + DAMP * w1)
    r2 = u + h * w1 * w1 - g12 - DAMP * w2
    det = d11 / 3.0 - d12 * d12
    return (r1 / 3.0 - d12 * r2) / det, (d11 * r2 - d12 * r1) / det


def _cost(s, U):
    """Cost of each torque sequence (rows of U) from state s."""
    n = U.shape[0]
    q1, q2, w1, w2 = (np.full(n, v) for v in s)
    total = np.zeros(n)
    best_v = np.full(n, np.inf)
    for i in range(STEPS):
        u = U[:, i]
        a1, a2 = _accel(q1, q2, w1, w2, u)
        m1, m2 = w1 + 0.5 * H * a1, w2 + 0.5 * H * a2
        a1, a2 = _accel(q1 + 0.5 * H * w1, q2 + 0.5 * H * w2, m1, m2, u)
        q1, q2 = q1 + H * m1, q2 + H * m2
        w1, w2 = w1 + H * a1, w2 + H * a2

        c1, c2, c12 = np.cos(q1), np.cos(q2), np.cos(q1 + q2)
        z = -c1 - c12
        energy = (0.5 * ((5.0 / 3.0 + c2) * w1 * w1 + (2.0 / 3.0 + c2) * w1 * w2
                         + w2 * w2 / 3.0) - 1.5 * G * c1 - 0.5 * G * c12)
        near = np.exp(2.0 * (z - 2.0))
        stage = ((2.0 - z) + near * 0.15 * (w1 * w1 + 0.5 * w2 * w2)
                 + 0.02 * (energy - 2.0 * G - 0.5) ** 2)
        total += stage * (0.5 + i / STEPS)

        x = np.stack((np.mod(q1, 2.0 * math.pi) - math.pi,
                      np.mod(q2 + math.pi, 2.0 * math.pi) - math.pi, w1, w2))
        v = np.einsum("in,in->n", x, P @ x)
        best_v = np.minimum(best_v, v)
    # reward passing close to the LQR's region of attraction
    return total + 8.0 * np.log10(1.0 + np.maximum(best_v, 0.0) / 100.0)


def _mpc(s):
    global _plan, _spent
    start = time.perf_counter()
    n = SAMPLES if _spent < BUDGET else SAMPLES // 4
    # warm start: shift the previous plan by one control step
    mean = np.interp(_GRID + DT, _GRID, _plan)
    std = 4.0
    best_u, best_j = mean, np.inf
    for _ in range(ITERS):
        noise = _rng.standard_normal((n, _NKNOTS)) @ _BASIS.T
        U = np.clip(mean + std * noise, -UMAX, UMAX)
        # a share of unbiased samples so that new strategies can be found
        fresh = n // 4
        U[:fresh] = np.clip(5.0 * noise[:fresh], -UMAX, UMAX)
        U[-1] = best_u
        J = _cost(s, U)
        order = np.argsort(J)
        if J[order[0]] < best_j:
            best_j, best_u = J[order[0]], U[order[0]].copy()
        mean = U[order[:ELITES]].mean(axis=0)
        std = 2.0
    _plan = best_u
    _spent += time.perf_counter() - start
    return float(best_u[0])


def _energy(q1, q2, w1, w2):
    d11, d12, d22, _, _ = _terms(q1, q2, w1, w2)
    return (0.5 * (d11 * w1 * w1 + 2 * d12 * w1 * w2 + d22 * w2 * w2)
            - 1.5 * G * math.cos(q1) - 0.5 * G * math.cos(q1 + q2))


def _swing(q1, q2, w1, w2, t):
    d11, d12, d22, b1, b2 = _terms(q1, q2, w1, w2)
    # pump below the target energy, brake above it
    scale = max(-1.0, min(1.0, 0.4 * (2.0 * G + 1.0 - _energy(q1, q2, w1, w2))))
    # Phase from the shoulder momentum, not its speed: elbow motion drives w1
    # directly (which made the servo chatter), but elbow torque only reaches
    # the momentum through gravity.
    p1 = d11 * w1 + d12 * w2
    q2_des = scale * math.tanh(p1 / P_SOFT)
    # small kick to leave the hanging equilibrium
    if t < 0.4:
        q2_des = 0.6
    accel = KP * (q2_des - _wrap(q2)) - KD * w2
    u = (d22 - d12 * d12 / d11) * accel + b2 - d12 / d11 * b1
    return max(-UMAX, min(UMAX, u))


def control(obs: dict, t: float) -> list[float]:
    global _balancing, _planning, _prev_u, _plan
    q1, q2 = obs["q"]
    w1, w2 = obs["qd"]
    s = [q1, q2, w1, w2]

    if _balancing:
        # give up and steer again if the arm has clearly fallen
        if -math.cos(q1) - math.cos(q1 + q2) < 1.0:
            _balancing = False
            _plan = np.zeros(STEPS)
    elif _catchable(s, _prev_u):
        _balancing = True

    if not _planning and _energy(*s) > MPC_ENERGY:
        _planning = True

    if _balancing:
        u = _lqr(*s)
    elif _planning:
        # look half a control step ahead to cover a possible action delay
        u = _mpc(_step(s, _prev_u, 0.5 * DT))
    else:
        u = _swing(q1, q2, w1, w2, t)
    _prev_u = u
    return [float(u)]
