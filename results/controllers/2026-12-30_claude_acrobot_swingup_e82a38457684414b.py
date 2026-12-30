"""Acrobot swing-up.

1. Quieten the arm at the bottom (LQR) while planning, and identify the
   action delay with a small torque dither.
2. Plan a swing-up trajectory from rest with control-limited iLQR, and check it
   with time-varying LQR tracking on perturbed models.
3. Track the trajectory, then balance with LQR at the top. If the arm falls,
   quieten it and try again.

Planning is a generator doing a few small slices of work per control step.
"""
import math

import numpy as np

G = 9.81
DT = 0.02
UMAX = 8.0
PLAN_UMAX = 6.5                 # leaves torque in reserve for feedback
NOMINAL = (1.0, 1.0, 0.01, 0.01)
SLICES_PER_STEP = 3             # planner work done per control step
MAX_SLICES = 3000               # total planner work allowed per episode
LATEST_START = 1500             # control step

_S = {}


# ---------------------------------------------------------------- dynamics
def _f(q1, q2, w1, w2, tau, p):
    m1, m2, d1, d2 = p
    c = math.cos(q2)
    h = 0.5 * m2 * math.sin(q2)
    m22 = m2 / 3.0
    m12 = m22 + 0.5 * m2 * c
    m11 = m1 / 3.0 + m22 + m2 * (1.0 + c)
    g2 = 0.5 * m2 * G * math.sin(q1 + q2)
    r1 = h * w2 * (2.0 * w1 + w2) - (0.5 * m1 + m2) * G * math.sin(q1) - g2 - d1 * w1
    r2 = tau - h * w1 * w1 - g2 - d2 * w2
    det = m11 * m22 - m12 * m12
    return (m22 * r1 - m12 * r2) / det, (m11 * r2 - m12 * r1) / det


def _step(x, u, p=NOMINAL, sub=1):
    """One control period with RK4 on plain floats."""
    q1, q2, w1, w2 = x
    h = DT / sub
    hh = 0.5 * h
    for _ in range(sub):
        a1, b1 = _f(q1, q2, w1, w2, u, p)
        v1, z1 = w1 + hh * a1, w2 + hh * b1
        a2, b2 = _f(q1 + hh * w1, q2 + hh * w2, v1, z1, u, p)
        v2, z2 = w1 + hh * a2, w2 + hh * b2
        a3, b3 = _f(q1 + hh * v1, q2 + hh * z1, v2, z2, u, p)
        v3, z3 = w1 + h * a3, w2 + h * b3
        a4, b4 = _f(q1 + h * v2, q2 + h * z2, v3, z3, u, p)
        q1 += h / 6.0 * (w1 + 2 * v1 + 2 * v2 + v3)
        q2 += h / 6.0 * (w2 + 2 * z1 + 2 * z2 + z3)
        w1 += h / 6.0 * (a1 + 2 * a2 + 2 * a3 + a4)
        w2 += h / 6.0 * (b1 + 2 * b2 + 2 * b3 + b4)
    return (q1, q2, w1, w2)


def _deriv_batch(x, tau):
    q1, q2, w1, w2 = x[:, 0], x[:, 1], x[:, 2], x[:, 3]
    c = np.cos(q2)
    h = 0.5 * np.sin(q2)
    m22 = 1.0 / 3.0
    m12 = m22 + 0.5 * c
    m11 = 5.0 / 3.0 + c
    g2 = 0.5 * G * np.sin(q1 + q2)
    r1 = h * w2 * (2.0 * w1 + w2) - 1.5 * G * np.sin(q1) - g2 - 0.01 * w1
    r2 = tau - h * w1 * w1 - g2 - 0.01 * w2
    det = m11 * m22 - m12 * m12
    return np.stack([w1, w2, (m22 * r1 - m12 * r2) / det,
                     (m11 * r2 - m12 * r1) / det], axis=1)


def _step_batch(x, u):
    k1 = _deriv_batch(x, u)
    k2 = _deriv_batch(x + 0.5 * DT * k1, u)
    k3 = _deriv_batch(x + 0.5 * DT * k2, u)
    k4 = _deriv_batch(x + DT * k3, u)
    return x + DT / 6.0 * (k1 + 2 * k2 + 2 * k3 + k4)


def _jacobians(X, U):
    """A (n,4,4), B (n,4) along a trajectory, by central differences."""
    n = len(U)
    eps = 1e-5
    z = np.empty((n, 5))
    z[:, :4] = X[:n]
    z[:, 4] = U
    d = np.eye(5) * eps
    pts = np.concatenate([z[None] + d[:, None], z[None] - d[:, None]]).reshape(-1, 5)
    out = _step_batch(pts[:, :4], pts[:, 4]).reshape(10, n, 4)
    J = ((out[:5] - out[5:]) / (2 * eps)).transpose(1, 2, 0)
    return J[:, :, :4], J[:, :, 4]


def _riccati(A, B, Q, r, P, n):
    K = np.empty((n, 4))
    for i in range(n - 1, -1, -1):
        a, b = A[i], B[i]
        Pb = P @ b
        K[i] = (Pb @ a) / (r + b @ Pb)
        P = Q + a.T @ P @ (a - np.outer(b, K[i]))
        P = 0.5 * (P + P.T)
    return K


def _lqr(top, Q, r):
    eq = np.array([[top, 0.0, 0.0, 0.0]])
    A, B = _jacobians(eq, np.zeros(1))
    a, b = A[0], B[0]
    Ak, Gk, P = a.copy(), np.outer(b, b) / r, Q.copy()
    for _ in range(40):
        W = np.eye(4) + Gk @ P
        WiA = np.linalg.solve(W, Ak)
        WiG = np.linalg.solve(W, Gk)
        Pn = P + Ak.T @ P @ WiA
        Pn = 0.5 * (Pn + Pn.T)
        Gk = Gk + Ak @ WiG @ Ak.T
        Gk = 0.5 * (Gk + Gk.T)
        Ak = Ak @ WiA
        done = np.max(np.abs(Pn - P)) < 1e-9 * np.max(np.abs(Pn))
        P = Pn
        if done:
            break
    K = (b @ P @ a) / (r + b @ P @ b)
    return K, P


def _wrap(a):
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def _feedback(x, ref, K):
    e0 = _wrap(x[0] - ref[0])
    e1 = _wrap(x[1] - ref[1])
    return -(K[0] * e0 + K[1] * e1 + K[2] * (x[2] - ref[2]) + K[3] * (x[3] - ref[3]))


def _clip(u, lim=UMAX):
    return lim if u > lim else (-lim if u < -lim else u)


# ---------------------------------------------------------------- iLQR
RU = 0.02
RW = 0.002                      # running velocity cost
WF = (1000.0, 1000.0, 100.0, 100.0)


def _cost(X, U, goal):
    c = 0.0
    for x, u in zip(X, U):
        c += 0.5 * RU * u * u + 0.5 * RW * (x[2] * x[2] + x[3] * x[3])
    x = X[-1]
    for i in range(4):
        d = x[i] - goal[i]
        c += 0.5 * WF[i] * d * d
    return c


def _backward(X, U, A, B, goal, mu):
    n = len(U)
    x = X[n]
    v0, v1, v2, v3 = [WF[i] * (x[i] - goal[i]) for i in range(4)]
    s00, s11, s22, s33 = WF
    s01 = s02 = s03 = s12 = s13 = s23 = 0.0
    ks = [0.0] * n
    Ks = [None] * n
    for t in range(n - 1, -1, -1):
        (a00, a01, a02, a03), (a10, a11, a12, a13), \
            (a20, a21, a22, a23), (a30, a31, a32, a33) = A[t]
        b0, b1, b2, b3 = B[t]
        u = U[t]
        w1, w2 = X[t][2], X[t][3]
        # M = V_xx A
        m00 = s00 * a00 + s01 * a10 + s02 * a20 + s03 * a30
        m01 = s00 * a01 + s01 * a11 + s02 * a21 + s03 * a31
        m02 = s00 * a02 + s01 * a12 + s02 * a22 + s03 * a32
        m03 = s00 * a03 + s01 * a13 + s02 * a23 + s03 * a33
        m10 = s01 * a00 + s11 * a10 + s12 * a20 + s13 * a30
        m11 = s01 * a01 + s11 * a11 + s12 * a21 + s13 * a31
        m12 = s01 * a02 + s11 * a12 + s12 * a22 + s13 * a32
        m13 = s01 * a03 + s11 * a13 + s12 * a23 + s13 * a33
        m20 = s02 * a00 + s12 * a10 + s22 * a20 + s23 * a30
        m21 = s02 * a01 + s12 * a11 + s22 * a21 + s23 * a31
        m22 = s02 * a02 + s12 * a12 + s22 * a22 + s23 * a32
        m23 = s02 * a03 + s12 * a13 + s22 * a23 + s23 * a33
        m30 = s03 * a00 + s13 * a10 + s23 * a20 + s33 * a30
        m31 = s03 * a01 + s13 * a11 + s23 * a21 + s33 * a31
        m32 = s03 * a02 + s13 * a12 + s23 * a22 + s33 * a32
        m33 = s03 * a03 + s13 * a13 + s23 * a23 + s33 * a33
        h0 = b0 * s00 + b1 * s01 + b2 * s02 + b3 * s03
        h1 = b0 * s01 + b1 * s11 + b2 * s12 + b3 * s13
        h2 = b0 * s02 + b1 * s12 + b2 * s22 + b3 * s23
        h3 = b0 * s03 + b1 * s13 + b2 * s23 + b3 * s33

        quu = RU + h0 * b0 + h1 * b1 + h2 * b2 + h3 * b3
        qu = RU * u + b0 * v0 + b1 * v1 + b2 * v2 + b3 * v3
        g0 = h0 * a00 + h1 * a10 + h2 * a20 + h3 * a30
        g1 = h0 * a01 + h1 * a11 + h2 * a21 + h3 * a31
        g2 = h0 * a02 + h1 * a12 + h2 * a22 + h3 * a32
        g3 = h0 * a03 + h1 * a13 + h2 * a23 + h3 * a33

        den = quu + mu
        k = -qu / den
        lo, hi = -PLAN_UMAX - u, PLAN_UMAX - u
        if k < lo or k > hi:
            k = lo if k < lo else hi
            K0 = K1 = K2 = K3 = 0.0
        else:
            K0, K1, K2, K3 = -g0 / den, -g1 / den, -g2 / den, -g3 / den
        ks[t] = k
        Ks[t] = (K0, K1, K2, K3)

        e = quu * k + qu
        n0 = a00 * v0 + a10 * v1 + a20 * v2 + a30 * v3 + K0 * e + g0 * k
        n1 = a01 * v0 + a11 * v1 + a21 * v2 + a31 * v3 + K1 * e + g1 * k
        n2 = a02 * v0 + a12 * v1 + a22 * v2 + a32 * v3 + RW * w1 + K2 * e + g2 * k
        n3 = a03 * v0 + a13 * v1 + a23 * v2 + a33 * v3 + RW * w2 + K3 * e + g3 * k
        v0, v1, v2, v3 = n0, n1, n2, n3

        f0 = quu * K0 + g0
        f1 = quu * K1 + g1
        f2 = quu * K2 + g2
        f3 = quu * K3 + g3
        s00 = a00 * m00 + a10 * m10 + a20 * m20 + a30 * m30 + K0 * f0 + g0 * K0
        s01 = a00 * m01 + a10 * m11 + a20 * m21 + a30 * m31 + K0 * f1 + g0 * K1
        s02 = a00 * m02 + a10 * m12 + a20 * m22 + a30 * m32 + K0 * f2 + g0 * K2
        s03 = a00 * m03 + a10 * m13 + a20 * m23 + a30 * m33 + K0 * f3 + g0 * K3
        s11 = a01 * m01 + a11 * m11 + a21 * m21 + a31 * m31 + K1 * f1 + g1 * K1
        s12 = a01 * m02 + a11 * m12 + a21 * m22 + a31 * m32 + K1 * f2 + g1 * K2
        s13 = a01 * m03 + a11 * m13 + a21 * m23 + a31 * m33 + K1 * f3 + g1 * K3
        s22 = a02 * m02 + a12 * m12 + a22 * m22 + a32 * m32 + RW + K2 * f2 + g2 * K2
        s23 = a02 * m03 + a12 * m13 + a22 * m23 + a32 * m33 + K2 * f3 + g2 * K3
        s33 = a03 * m03 + a13 * m13 + a23 * m23 + a33 * m33 + RW + K3 * f3 + g3 * K3
    return ks, Ks


def _forward(X, U, ks, Ks, alpha):
    x = X[0]
    Xn, Un = [x], []
    for t in range(len(U)):
        K, r = Ks[t], X[t]
        u = (U[t] + alpha * ks[t] + K[0] * (x[0] - r[0]) + K[1] * (x[1] - r[1])
             + K[2] * (x[2] - r[2]) + K[3] * (x[3] - r[3]))
        u = _clip(u, PLAN_UMAX)
        x = _step(x, u)
        if abs(x[2]) > 40.0 or abs(x[3]) > 60.0:
            return None
        Xn.append(x)
        Un.append(u)
    return Xn, Un


def _candidates():
    for amp, freq in ((2.0, 0.55), (-3.0, 0.65), (4.0, 0.75), (1.0, 0.45)):
        for n in (300, 250, 350, 200):
            for sign in (1.0, -1.0):
                yield n, (sign * math.pi, 0.0, 0.0, 0.0), amp, freq


SCENARIOS = (
    # parameters, motor gain, delay
    ((1.0, 1.0, 0.01, 0.01), 1.0, None),
    ((1.05, 1.05, 0.012, 0.012), 0.95, None),
    ((0.95, 0.95, 0.008, 0.008), 1.05, None),
    ((1.05, 0.95, 0.012, 0.008), 1.0, None),
    ((0.95, 1.05, 0.008, 0.012), 0.97, None),
)


def _simulate(plan, p, gain, delay, Kup):
    X, U, K = plan
    x = (0.0, 0.0, 0.0, 0.0)
    prev = 0.0
    run = best = 0
    for i in range(len(U) + 150):
        xc = _step(x, prev) if delay else x
        j = i + delay
        if j < len(U):
            u = _clip(U[j] + _feedback(xc, X[j], K[j]))
        else:
            u = _clip(_feedback(xc, (math.pi, 0.0, 0.0, 0.0), Kup))
        x = _step(x, gain * (prev if delay else u), p, 2)
        prev = u
        z = -math.cos(x[0]) - math.cos(x[0] + x[1])
        run = run + 1 if z >= 1.65 else 0
        best = max(best, run)
        if best >= 55:
            return 1.0
    return best / 100.0


def _planner(Kup, Pup):
    """Generator. Sets _S['plan'] to the best trajectory found so far, and
    _S['final'] once no further improvement will be sought."""
    best_score = -1.0
    Qt = np.diag([10.0, 10.0, 1.0, 1.0])
    for n, goal, amp, freq in _candidates():
        U = [amp * math.sin(2.0 * math.pi * freq * i * DT) for i in range(n)]
        X = [(0.0, 0.0, 0.0, 0.0)]
        for u in U:
            X.append(_step(X[-1], u))
        J = _cost(X, U, goal)
        mu = 1e-2
        small = 0
        for _ in range(150):
            A, B = _jacobians(np.array(X), np.array(U))
            A = A.tolist()
            B = B.tolist()
            ks, Ks = _backward(X, U, A, B, goal, mu)
            yield
            accepted = False
            for alpha in (1.0, 0.5, 0.25, 0.1, 0.03):
                res = _forward(X, U, ks, Ks, alpha)
                if res is not None:
                    Jn = _cost(res[0], res[1], goal)
                    if Jn < J:
                        small = small + 1 if J - Jn < 1e-3 * J else 0
                        X, U, J = res[0], res[1], Jn
                        accepted = True
                        break
            yield
            if accepted:
                mu = max(mu * 0.5, 1e-5)
            else:
                mu *= 6.0
            if mu > 1e4 or small >= 5:
                break

        err = sum((X[-1][i] - goal[i]) ** 2 for i in range(4))
        if err > 1.0:
            continue
        A, B = _jacobians(np.array(X), np.array(U))
        K = _riccati(A, B, Qt, 1.0, Pup, n)
        plan = (X, U, K.tolist())
        yield
        score = 0.0
        for p, gain, _ in SCENARIOS:
            delay = _S["delay"]
            score += _simulate(plan, p, gain, delay, Kup)
            yield
        if score > best_score:
            best_score = score
            _S["plan"] = plan
        if score >= len(SCENARIOS) - 1e-9:
            break
    _S["final"] = True


# ---------------------------------------------------------------- control
def reset(seed: int) -> None:
    _S.clear()


def _init():
    Kup, Pup = _lqr(math.pi, np.diag([10.0, 10.0, 1.0, 1.0]), 1.0)
    Kdn, Pdn = _lqr(0.0, np.diag([1.0, 1.0, 0.3, 0.3]), 1.0)
    _S.update(Kup=Kup.tolist(), Kdn=Kdn.tolist(), plan=None, final=False,
              delay=0, errs=[0.0, 0.0], cmds=[0.0, 0.0], prev_x=None,
              mode="wait", i=0, k=0, slices=0)
    _S["planner"] = _planner(_S["Kup"], Pup)


def control(obs: dict, t: float) -> list[float]:
    if "planner" not in _S:
        _init()
    x = (float(obs["q"][0]), float(obs["q"][1]),
         float(obs["qd"][0]), float(obs["qd"][1]))
    k = _S["k"]
    cmds = _S["cmds"]

    # identify the action delay from the response to the early dither
    if 2 <= k <= 60:
        for d in (0, 1):
            y = _step(_S["prev_x"], cmds[-1 - d])
            _S["errs"][d] += (y[2] - x[2]) ** 2 + (y[3] - x[3]) ** 2
        _S["delay"] = 1 if _S["errs"][1] < _S["errs"][0] else 0
    _S["prev_x"] = x
    delay = _S["delay"]
    xc = _step(x, cmds[-1]) if delay else x

    # a fixed amount of planner work per step, so runs are reproducible
    for _ in range(SLICES_PER_STEP):
        if _S["final"] or _S["slices"] >= MAX_SLICES:
            break
        if next(_S["planner"], "end") == "end":
            _S["final"] = True
        _S["slices"] += 1
    done_planning = _S["final"] or _S["slices"] >= MAX_SLICES

    if _S["mode"] == "wait":
        quiet = (abs(_wrap(x[0])) < 0.025 and abs(_wrap(x[1])) < 0.03
                 and abs(x[2]) < 0.1 and abs(x[3]) < 0.12)
        ready = done_planning or k >= LATEST_START
        if _S["plan"] is not None and k > 60 and ready and (quiet or k >= LATEST_START):
            _S["mode"] = "swing"
            _S["i"] = 0

    if _S["mode"] == "swing":
        X, U, K = _S["plan"]
        j = _S["i"] + delay
        if j < len(U):
            u = U[j] + _feedback(xc, X[j], K[j])
            _S["i"] += 1
        else:
            _S["mode"] = "top"
            _S["i"] = 0

    if _S["mode"] == "top":
        u = _feedback(xc, (math.pi, 0.0, 0.0, 0.0), _S["Kup"])
        _S["i"] += 1
        z = -math.cos(x[0]) - math.cos(x[0] + x[1])
        if _S["i"] > 50 and z < 1.0:
            _S["mode"] = "wait"

    if _S["mode"] == "wait":
        near = (abs(_wrap(x[0])) < 0.3 and abs(_wrap(x[1])) < 0.4
                and abs(x[2]) < 1.5 and abs(x[3]) < 2.0)
        if near:
            u = _feedback(xc, (0.0, 0.0, 0.0, 0.0), _S["Kdn"])
        else:
            # any torque opposing the elbow velocity removes energy
            u = -2.0 * xc[3] - 3.0 * math.sin(xc[1])
        if k < 40:
            u += 0.6 if (k * 7919 % 13) < 6 else -0.6

    u = float(_clip(u))
    _S["k"] = k + 1
    cmds.append(u)
    del cmds[:-2]
    return [u]
