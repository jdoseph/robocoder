"""Acrobot swing-up: sampling-based receding-horizon planner + LQR balance.

Each step, a small batch of torque sequences is rolled out (vectorised numpy,
about 130 batched dynamics evaluations per planning iteration). LQR takes over
once a closed-loop rollout from the current state shows it can hold the arm.
"""
import math
import numpy as np

G = 9.81
DT = 0.02
UMAX = 8.0
DAMP = 0.01
E_TOP = 2.0 * G

N = 200        # sampled sequences per iteration
NK = 16        # torque knots in the horizon
SPK = 5        # control steps per knot (0.1 s)
NELITE = 20


def _accel(q1, q2, w1, w2, u, cos, sin):
    """Joint accelerations; works for floats (math) or arrays (numpy)."""
    c2 = cos(q2)
    s2 = sin(q2)
    s12 = sin(q1 + q2)
    d11 = 5.0 / 3.0 + c2
    d12 = 1.0 / 3.0 + 0.5 * c2
    d22 = 1.0 / 3.0
    h = -0.5 * s2
    r1 = -h * (2 * w1 * w2 + w2 * w2) - 1.5 * G * sin(q1) - 0.5 * G * s12 - DAMP * w1
    r2 = u + h * w1 * w1 - 0.5 * G * s12 - DAMP * w2
    det = d11 * d22 - d12 * d12
    return (d22 * r1 - d12 * r2) / det, (d11 * r2 - d12 * r1) / det


def _rk4(q1, q2, w1, w2, u, dt, cos=math.cos, sin=math.sin):
    h = 0.5 * dt
    a1, b1 = _accel(q1, q2, w1, w2, u, cos, sin)
    v2, z2 = w1 + h * a1, w2 + h * b1
    a2, b2 = _accel(q1 + h * w1, q2 + h * w2, v2, z2, u, cos, sin)
    v3, z3 = w1 + h * a2, w2 + h * b2
    a3, b3 = _accel(q1 + h * v2, q2 + h * z2, v3, z3, u, cos, sin)
    v4, z4 = w1 + dt * a3, w2 + dt * b3
    a4, b4 = _accel(q1 + dt * v3, q2 + dt * z3, v4, z4, u, cos, sin)
    s = dt / 6.0
    return (q1 + s * (w1 + 2 * v2 + 2 * v3 + v4),
            q2 + s * (w2 + 2 * z2 + 2 * z3 + z4),
            w1 + s * (a1 + 2 * a2 + 2 * a3 + a4),
            w2 + s * (b1 + 2 * b2 + 2 * b3 + b4))


def _wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def _lqr():
    x0 = np.array([math.pi, 0.0, 0.0, 0.0])
    eps = 1e-5

    def step(x, u):
        return np.array(_rk4(*x, u, DT))

    A = np.zeros((4, 4))
    for i in range(4):
        d = np.zeros(4)
        d[i] = eps
        A[:, i] = (step(x0 + d, 0.0) - step(x0 - d, 0.0)) / (2 * eps)
    B = ((step(x0, eps) - step(x0, -eps)) / (2 * eps)).reshape(4, 1)
    Q = np.diag([10.0, 10.0, 1.0, 1.0])
    R = np.array([[1.0]])
    P = Q.copy()
    for _ in range(3000):
        K = np.linalg.solve(R + B.T @ P @ B, B.T @ P @ A)
        P = Q + A.T @ P @ (A - B @ K)
        P = 0.5 * (P + P.T)
    return K[0], P


K, P = _lqr()
KL = [float(k) for k in K]
_s = {}


def reset(seed: int) -> None:
    _s.clear()
    _s.update(rng=np.random.default_rng(12345 + int(seed)), plan=np.zeros(NK),
              step=0, balance=False, prev_u=0.0)


reset(0)


def _lqr_u(q1, q2, w1, w2):
    u = -(KL[0] * _wrap(q1 - math.pi) + KL[1] * _wrap(q2) + KL[2] * w1 + KL[3] * w2)
    return max(-UMAX, min(UMAX, u))


def _catchable(x):
    """Does saturated LQR, simulated from x, settle upright?"""
    q1, q2, w1, w2 = x
    if abs(_wrap(q1 - math.pi)) > 0.9 or abs(_wrap(q2)) > 1.6:
        return False
    for i in range(80):
        q1, q2, w1, w2 = _rk4(q1, q2, w1, w2, _lqr_u(q1, q2, w1, w2), DT)
        # tip must remain clearly above the line the whole way
        if -math.cos(q1) - math.cos(q1 + q2) < 1.65 and i > 10:
            return False
    return (abs(_wrap(q1 - math.pi)) < 0.15 and abs(_wrap(q2)) < 0.25
            and abs(w1) < 0.8 and abs(w2) < 1.2)


def _cost(x, seqs, first_dt):
    """Cost of each torque sequence (rows of seqs) starting from state x."""
    n = seqs.shape[0]
    q1, q2, w1, w2 = (np.full(n, v) for v in x)
    total = np.zeros(n)
    best = np.full(n, np.inf)
    weight = 0.0
    for k in range(NK):
        u = seqs[:, k]
        h = 0.5 * (first_dt if k == 0 else SPK * DT)
        for _ in range(2):
            q1, q2, w1, w2 = _rk4(q1, q2, w1, w2, u, h, np.cos, np.sin)
            c1 = np.cos(q1)
            c12 = np.cos(q1 + q2)
            c2 = np.cos(q2)
            kin = 0.5 * ((5.0 / 3.0 + c2) * w1 * w1 + (2.0 / 3.0 + c2) * w1 * w2
                         + w2 * w2 / 3.0)
            eerr = (kin - G * (1.5 * c1 + 0.5 * c12) - E_TOP) / E_TOP
            z = -c1 - c12
            stage = (2.0 - z) + 2.0 * eerr * eerr + 0.002 * (w1 * w1 + w2 * w2)
            wt = h * (0.5 + k / NK)
            total += wt * stage
            weight += wt
            e1 = np.remainder(q1, 2 * math.pi) - math.pi
            e2 = np.remainder(q2 + math.pi, 2 * math.pi) - math.pi
            E = np.stack((e1, e2, w1, w2))
            near = np.sum(E * (P @ E), axis=0)
            # only meaningful close to upright, where the quadratic form is valid
            near = np.where((np.abs(e1) < 0.8) & (np.abs(e2) < 1.5), near, 1e6)
            best = np.minimum(best, near)
    eterm = eerr * eerr
    return total / weight + 3.0 * eterm + 0.4 * np.log1p(np.minimum(best, 1e6) / 100.0)


def _plan(x, iters):
    rng = _s["rng"]
    phase = _s["step"] % SPK
    if phase == 0 and _s["step"] > 0:
        _s["plan"] = np.append(_s["plan"][1:], 0.0)
    first_dt = (SPK - phase) * DT
    plan = _s["plan"]
    mean = plan.copy()
    std = np.full(NK, 4.0)
    for _ in range(iters):
        noise = rng.standard_normal((N, NK))
        for k in range(1, NK):          # correlate neighbouring knots
            noise[:, k] = 0.5 * noise[:, k - 1] + 0.866 * noise[:, k]
        seqs = mean + std * noise
        seqs[:50] = plan + 1.0 * noise[:50]                    # local refinement
        seqs[50:80] = UMAX * np.sign(noise[50:80])             # bang-bang
        # best plan with one segment replaced by a constant torque
        for i in range(80, 110):
            a = int(rng.integers(0, NK))
            b = a + int(rng.integers(1, 6))
            seqs[i] = plan
            seqs[i, a:b] = rng.uniform(-UMAX, UMAX)
        np.clip(seqs, -UMAX, UMAX, out=seqs)
        seqs[0] = plan
        costs = _cost(x, seqs, first_dt)
        order = np.argsort(costs)
        elite = seqs[order[:NELITE]]
        plan = seqs[order[0]].copy()
        mean = elite.mean(axis=0)
        std = np.maximum(elite.std(axis=0), 1.0)
    _s["plan"] = plan
    return float(plan[0])


def control(obs: dict, t: float) -> list[float]:
    q1, q2 = (float(v) for v in obs["q"])
    w1, w2 = (float(v) for v in obs["qd"])
    # Look half a control step ahead to soften a possible one-step action delay.
    x = _rk4(q1, q2, w1, w2, _s["prev_u"], 0.5 * DT)

    if _s["balance"]:
        if obs["tip"][1] < 1.3:
            _s["balance"] = False
            _s["plan"] = np.zeros(NK)
    elif _catchable(x):
        _s["balance"] = True

    if _s["balance"]:
        u = _lqr_u(*x)
    else:
        # Plan less in long episodes to stay inside the episode budget.
        if _s["step"] >= 1000:
            iters = 1
        else:
            iters = 4 if _s["step"] == 0 else 2
        u = _plan(x, iters)

    u = max(-UMAX, min(UMAX, float(u)))
    _s["prev_u"] = u
    _s["step"] += 1
    return [u]
