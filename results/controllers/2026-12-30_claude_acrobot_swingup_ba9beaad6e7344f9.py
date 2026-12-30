"""Acrobot swing-up: online sampling-based MPC (cross-entropy method, batched
numpy rollouts of the nominal model), then an LQR catch and hold at upright.

Only the LQR gain is computed at import; all planning is spread over the control
steps and takes a few milliseconds per step."""
import math

import numpy as np

G = 9.81
DAMP = 0.01
UMAX = 8.0
DT = 0.02

# planner settings
N = 256           # samples per iteration
NELITE = 24
ITERS = 2
HDT = 0.05        # rollout step
H = 32            # rollout steps (1.6 s)
KDT = 0.1         # spacing of torque knots (fixed to absolute time)
NK = 18           # number of knots
SIGMA = 3.5


def _terms(q1, q2, w1, w2):
    """Mass matrix entries and bias forces of the nominal model (scalars)."""
    c2, s2 = math.cos(q2), math.sin(q2)
    a = 0.25 + (1.25 + c2) + 1.0 / 6.0
    b = 0.25 + 0.5 * c2 + 1.0 / 12.0
    d = 1.0 / 3.0
    h = 0.5 * s2
    g2 = 0.5 * G * math.sin(q1 + q2)
    g1 = 1.5 * G * math.sin(q1) + g2
    n1 = -h * (2 * w1 * w2 + w2 * w2) + g1 + DAMP * w1
    n2 = h * w1 * w1 + g2 + DAMP * w2
    return a, b, d, n1, n2


def _dyn(x, u):
    q1, q2, w1, w2 = x
    a, b, d, n1, n2 = _terms(q1, q2, w1, w2)
    r1, r2 = -n1, u - n2
    det = a * d - b * b
    return np.array([w1, w2, (d * r1 - b * r2) / det, (a * r2 - b * r1) / det])


def _step(x, u):
    k1 = _dyn(x, u)
    k2 = _dyn(x + 0.5 * DT * k1, u)
    k3 = _dyn(x + 0.5 * DT * k2, u)
    k4 = _dyn(x + DT * k3, u)
    return x + DT / 6.0 * (k1 + 2 * k2 + 2 * k3 + k4)


def _lqr():
    top = np.array([math.pi, 0.0, 0.0, 0.0])
    eps = 1e-5
    A = np.column_stack([(_step(top + eps * e, 0.0) - _step(top - eps * e, 0.0)) / (2 * eps)
                         for e in np.eye(4)])
    B = ((_step(top, eps) - _step(top, -eps)) / (2 * eps)).reshape(4, 1)
    Q = np.diag([10.0, 10.0, 1.0, 1.0])
    R = np.array([[1.0]])
    P = Q.copy()
    for _ in range(3000):
        K = np.linalg.solve(R + B.T @ P @ B, B.T @ P @ A)
        Pn = Q + A.T @ P @ (A - B @ K)
        Pn = 0.5 * (Pn + Pn.T)
        done = np.max(np.abs(Pn - P)) < 1e-7 * np.max(np.abs(Pn))
        P = Pn
        if done:
            break
    return K.ravel(), P


K, P = _lqr()


def _interp_matrix(phase):
    """(H, NK) matrix giving the torque at the middle of each rollout step by
    linear interpolation of the knots. `phase` is the time since knot 0."""
    W = np.zeros((H, NK))
    for i in range(H):
        s = (phase + (i + 0.5) * HDT) / KDT
        j = min(int(s), NK - 2)
        f = min(s - j, 1.0)
        W[i, j] = 1.0 - f
        W[i, j + 1] = f
    return W


_W = [_interp_matrix(p * DT) for p in range(int(round(KDT / DT)))]

_state = {}


def reset(seed: int) -> None:
    _state.clear()
    _state.update(balancing=False, rng=np.random.default_rng(seed + 12345),
                  mean=np.zeros(NK), best=np.zeros(NK), knot=0)


reset(0)


def _wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def _clip(u):
    return max(-UMAX, min(UMAX, u))


def _bdyn(q1, q2, w1, w2, u):
    """Batched joint accelerations."""
    c2 = np.cos(q2)
    h = 0.5 * np.sin(q2)
    a = c2 + (1.5 + 1.0 / 6.0)
    b = 0.5 * c2 + (1.0 / 3.0)
    g2 = (0.5 * G) * np.sin(q1 + q2)
    r1 = h * w2 * (2 * w1 + w2) - (1.5 * G) * np.sin(q1) - g2 - DAMP * w1
    r2 = u - h * w1 * w1 - g2 - DAMP * w2
    det = a * (1.0 / 3.0) - b * b
    return ((1.0 / 3.0) * r1 - b * r2) / det, (a * r2 - b * r1) / det


def _cost(x0, U):
    """Cost of each torque sequence. U has shape (H, samples)."""
    n = U.shape[1]
    S = np.empty((H, 4, n))
    q1, q2, w1, w2 = (np.full(n, v) for v in x0)
    for i in range(H):
        u = U[i]
        a1, a2 = _bdyn(q1, q2, w1, w2, u)
        m1 = w1 + 0.5 * HDT * a1
        m2 = w2 + 0.5 * HDT * a2
        a1, a2 = _bdyn(q1 + 0.5 * HDT * w1, q2 + 0.5 * HDT * w2, m1, m2, u)
        q1 = q1 + HDT * m1
        q2 = q2 + HDT * m2
        w1 = np.clip(w1 + HDT * a1, -30.0, 30.0)
        w2 = np.clip(w2 + HDT * a2, -30.0, 30.0)
        S[i, 0], S[i, 1], S[i, 2], S[i, 3] = q1, q2, w1, w2

    q1, q2, w1, w2 = S[:, 0], S[:, 1], S[:, 2], S[:, 3]
    c1, c2, c12 = np.cos(q1), np.cos(q2), np.cos(q1 + q2)
    kinetic = (0.5 * (c2 + (1.5 + 1.0 / 6.0)) * w1 * w1
               + (0.5 * c2 + 1.0 / 3.0) * w1 * w2 + w2 * w2 / 6.0)
    energy = kinetic - (1.5 * G) * c1 - (0.5 * G) * c12
    height = -c1 - c12

    running = (((energy - 2.0 * G) / (2.0 * G)) ** 2
               + 0.5 * (2.0 - height) / 4.0
               + 0.1 * (1.0 - c2)
               + 0.001 * w2 * w2)

    # LQR cost-to-go: rewards trajectories that pass close to a catchable state
    e0 = np.mod(q1, 2 * math.pi) - math.pi
    e1 = np.mod(q2 + math.pi, 2 * math.pi) - math.pi
    E = np.stack((e0, e1, w1, w2))
    V = np.sum(E * np.tensordot(P, E, axes=1), axis=0)
    near = np.log10(1.0 + np.maximum(V, 0.0) / 10.0)

    return running.mean(axis=0) + 0.4 * near.min(axis=0)


def _plan(x0, step):
    st = _state
    rng = st["rng"]
    per_knot = int(round(KDT / DT))
    knot, phase = divmod(step, per_knot)
    # drop knots that are now in the past
    while st["knot"] < knot:
        st["mean"] = np.append(st["mean"][1:], st["mean"][-1])
        st["best"] = np.append(st["best"][1:], st["best"][-1])
        st["knot"] += 1
    W = _W[phase]

    mean, best = st["mean"], st["best"]
    std = np.full(NK, SIGMA)
    for _ in range(ITERS):
        Z = mean[:, None] + std[:, None] * rng.standard_normal((NK, N))
        # a share of local refinements of the incumbent plan
        Z[:, :48] = best[:, None] + 0.6 * rng.standard_normal((NK, 48))
        Z[:, 0] = best
        Z[:, 1] = mean
        np.clip(Z, -UMAX, UMAX, out=Z)
        J = _cost(x0, W @ Z)
        J = np.where(np.isfinite(J), J, 1e9)
        order = np.argsort(J)[:NELITE]
        elite = Z[:, order]
        best = elite[:, 0].copy()
        mean = elite.mean(axis=1)
        std = np.maximum(elite.std(axis=1), 0.8)
    st["mean"], st["best"] = mean, best

    f = (phase * DT + 0.5 * DT) / KDT
    return _clip(float((1.0 - f) * best[0] + f * best[1]))


def _catchable(err):
    """Roll the nominal model forward under saturated LQR for up to 2.5 s and
    report whether it settles upright."""
    if abs(err[0]) > 0.9 or abs(err[1]) > 1.5:
        return False
    top = np.array([math.pi, 0.0, 0.0, 0.0])
    x = top + err
    for _ in range(125):
        e = x - top
        if abs(e[0]) > 1.0 or abs(e[1]) > 2.0:
            return False
        if np.max(np.abs(e)) < 0.08:
            return True
        x = _step(x, _clip(float(-K @ e)))
    return False


def control(obs: dict, t: float) -> list[float]:
    q1, q2 = obs["q"]
    w1, w2 = obs["qd"]
    err = np.array([_wrap(q1 - math.pi), _wrap(q2), w1, w2])

    if _state["balancing"]:
        if abs(err[0]) > 1.1 or abs(err[1]) > 2.1:
            _state["balancing"] = False
            _state["mean"] = np.zeros(NK)
            _state["best"] = np.zeros(NK)
    elif _catchable(err):
        _state["balancing"] = True

    step = int(round(t / DT))
    if _state["balancing"]:
        u = _clip(float(-K @ err))
        _state["knot"] = step // int(round(KDT / DT))
    else:
        u = _plan((q1, q2, w1, w2), step)

    return [u]
