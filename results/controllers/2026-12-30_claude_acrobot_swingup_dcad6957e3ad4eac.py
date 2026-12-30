"""Acrobot swing-up: self-tuned partial-feedback-linearisation swing-up + LQR.

The swing-up parameters are optimised (cross-entropy method) on an internal
model with randomised masses, damping, gain, noise and action delay. The
optimisation is cut into small fixed-size slices, one per control step, while
the arm hangs with zero torque. After that the controller is a plain
state-feedback law, refined by a short model-based lookahead.
"""
import numpy as np

G = 9.81
U_MAX = 8.0
DT = 0.02
E_TOP = 2.0 * G
SLICE = 100          # model steps of one generation simulated per control call
MAX_GENERATIONS = 60  # at most about 500 control calls (10 s of sim time)


def wrap(a):
    return (a + np.pi) % (2.0 * np.pi) - np.pi


def accel(q1, q2, w1, w2, u, m1, m2, b):
    """Joint accelerations of two uniform 1 m rods, torque u at the elbow."""
    c2, s2 = np.cos(q2), np.sin(q2)
    s1, s12 = np.sin(q1), np.sin(q1 + q2)
    d11 = m1 / 3.0 + m2 * (4.0 / 3.0 + c2)
    d12 = m2 * (1.0 / 3.0 + 0.5 * c2)
    d22 = m2 / 3.0
    f1 = (0.5 * m2 * s2 * (2.0 * w1 * w2 + w2 * w2)
          - (0.5 * m1 + m2) * G * s1 - 0.5 * m2 * G * s12 - b * w1)
    f2 = u - 0.5 * m2 * s2 * w1 * w1 - 0.5 * m2 * G * s12 - b * w2
    det = d11 * d22 - d12 * d12
    return (d22 * f1 - d12 * f2) / det, (d11 * f2 - d12 * f1) / det


def rk4(x, u, m1, m2, b):
    q1, q2, w1, w2 = x
    h = DT
    a1, a2 = accel(q1, q2, w1, w2, u, m1, m2, b)
    v1, v2 = w1 + 0.5 * h * a1, w2 + 0.5 * h * a2
    b1, b2 = accel(q1 + 0.5 * h * w1, q2 + 0.5 * h * w2, v1, v2, u, m1, m2, b)
    y1, y2 = w1 + 0.5 * h * b1, w2 + 0.5 * h * b2
    c1, c2 = accel(q1 + 0.5 * h * v1, q2 + 0.5 * h * v2, y1, y2, u, m1, m2, b)
    z1, z2 = w1 + h * c1, w2 + h * c2
    d1, d2 = accel(q1 + h * y1, q2 + h * y2, z1, z2, u, m1, m2, b)
    return (q1 + h / 6.0 * (w1 + 2 * v1 + 2 * y1 + z1),
            q2 + h / 6.0 * (w2 + 2 * v2 + 2 * y2 + z2),
            w1 + h / 6.0 * (a1 + 2 * b1 + 2 * c1 + d1),
            w2 + h / 6.0 * (a2 + 2 * b2 + 2 * c2 + d2))


def make_lqr():
    """Discrete LQR about the upright pose."""
    def f(s, u):
        a1, a2 = accel(s[0], s[1], s[2], s[3], u, 1.0, 1.0, 0.01)
        return np.array([s[2], s[3], a1, a2])

    x0 = np.array([np.pi, 0.0, 0.0, 0.0])
    eps = 1e-5
    M = np.zeros((5, 5))
    for i in range(4):
        d = np.zeros(4)
        d[i] = eps
        M[:4, i] = (f(x0 + d, 0.0) - f(x0 - d, 0.0)) / (2 * eps)
    M[:4, 4] = (f(x0, eps) - f(x0, -eps)) / (2 * eps)

    # zero-order-hold discretisation through the matrix exponential series
    Md, term = np.eye(5), np.eye(5)
    for n in range(1, 14):
        term = term @ (M * DT) / n
        Md = Md + term
    A, B = Md[:4, :4], Md[:4, 4:]

    Q = np.diag([10.0, 10.0, 1.0, 1.0]) * DT
    R = np.array([[1.0]]) * DT
    # Riccati equation by the doubling algorithm (converges quadratically)
    Ak, Gk, P = A, B @ np.linalg.solve(R, B.T), Q
    for _ in range(30):
        W = np.eye(4) + Gk @ P
        WA = np.linalg.solve(W, Ak)
        WG = np.linalg.solve(W, Gk)
        Ak, Gk, Pn = Ak @ WA, Gk + Ak @ WG @ Ak.T, P + Ak.T @ P @ WA
        Pn = 0.5 * (Pn + Pn.T)
        done = np.max(np.abs(Pn - P)) < 1e-10 * np.max(np.abs(Pn))
        P = Pn
        if done:
            break
    K = np.linalg.solve(R + B.T @ P @ B, B.T @ P @ A)
    return K[0], P


K_LQR, P_LQR = make_lqr()

# parameters: a0, a1, log k, kp, kd, log10 rho, w_q1d, w_q2d, w_s1, w_s12, w_eq1d
MEAN0 = np.array([0.3, 0.9, 0.0, 20.0, 7.0, 3.0, 0.0, 0.0, 0.0, 0.0, 0.0])
STD0 = np.array([0.7, 0.8, 1.0, 8.0, 3.0, 0.8, 0.8, 0.5, 3.0, 3.0, 0.8])


def policy(x, p, catching):
    """Vectorised control law. p has shape (11, N); x is four (N,) arrays."""
    q1, q2, w1, w2 = x
    e1 = wrap(q1 - np.pi)
    r2 = wrap(q2)
    err = (e1, r2, w1, w2)

    V = 0.0
    for i in range(4):
        for j in range(4):
            V = V + P_LQR[i, j] * err[i] * err[j]
    rho = 10.0 ** p[5]
    catching = (V < rho) | (catching & (V < 3.0 * rho))
    u_lqr = -(K_LQR[0] * e1 + K_LQR[1] * r2 + K_LQR[2] * w1 + K_LQR[3] * w2)

    c2, s2 = np.cos(q2), np.sin(q2)
    s1, s12 = np.sin(q1), np.sin(q1 + q2)
    d11 = 5.0 / 3.0 + c2
    d12 = 1.0 / 3.0 + 0.5 * c2
    d22 = 1.0 / 3.0
    energy = (0.5 * d11 * w1 * w1 + d12 * w1 * w2 + 0.5 * d22 * w2 * w2
              - 1.5 * G * np.cos(q1) - 0.5 * G * np.cos(q1 + q2))
    e = np.clip((E_TOP - energy) / (2.0 * E_TOP), -1.0, 1.0)

    amp = np.clip(p[0] + p[1] * e, -2.8, 2.8)
    target = amp * (2.0 / np.pi) * np.arctan(np.exp(p[2]) * w1)
    v = p[3] * (target - r2) - p[4] * w2

    phi1 = -0.5 * s2 * (2.0 * w1 * w2 + w2 * w2) + 1.5 * G * s1 + 0.5 * G * s12 + 0.01 * w1
    phi2 = 0.5 * s2 * w1 * w1 + 0.5 * G * s12 + 0.01 * w2
    u_swing = (d22 - d12 * d12 / d11) * v + phi2 - d12 / d11 * phi1
    u_swing = u_swing + p[6] * w1 + p[7] * w2 + p[8] * s1 + p[9] * s12 + p[10] * e * w1

    u = np.where(catching, u_lqr, u_swing)
    return np.clip(u, -U_MAX, U_MAX), catching


def scenarios(rng, n):
    u = lambda s: 1.0 + rng.uniform(-s, s, n)
    q0 = rng.uniform(-0.1, 0.1, (2, n))
    return {
        "q0": q0,
        "m1": u(0.05),
        "m2": u(0.05),
        "b": 0.01 * u(0.2),
        "gain": u(0.05),
        "delay": rng.integers(0, 2, n).astype(bool),
        "noise": rng.normal(0.0, 1.0, (4, 16, n))
        * np.array([0.0007, 0.0007, 0.007, 0.007])[:, None, None],
    }


def evaluate(params, sc, horizon, slice_steps):
    """params (P, 11) against S scenarios. Returns (score, success rate) per row.

    Generator: yields after every `slice_steps` model steps.
    """
    P, S = len(params), sc["m1"].size
    N = P * S
    p = np.repeat(params, S, axis=0).T
    tile = lambda a: np.tile(a, P)
    m1, m2, b = tile(sc["m1"]), tile(sc["m2"]), tile(sc["b"])
    gain, delay = tile(sc["gain"]), tile(sc["delay"])
    noise = np.tile(sc["noise"], (1, 1, P))

    x = (tile(sc["q0"][0]), tile(sc["q0"][1]), np.zeros(N), np.zeros(N))
    catching = np.zeros(N, dtype=bool)
    prev = np.zeros(N)
    run = np.zeros(N)
    best_run = np.zeros(N)
    closeness = np.zeros(N)
    solved_at = np.full(N, -1.0)

    steps = int(horizon / DT)
    for k in range(steps):
        obs = tuple(x[i] + noise[i, k % 16] for i in range(4))
        u, catching = policy(obs, p, catching)
        applied = np.where(delay, prev, u)
        prev = u
        x = rk4(x, applied * gain, m1, m2, b)
        x = (x[0], x[1], np.clip(x[2], -40.0, 40.0), np.clip(x[3], -40.0, 40.0))

        z = -np.cos(x[0]) - np.cos(x[0] + x[1])
        run = np.where(z >= 1.6, run + 1.0, 0.0)
        best_run = np.maximum(best_run, run)
        h = 0.25 * (z + 2.0)
        closeness = np.maximum(closeness, h * h / (1.0 + 0.08 * (x[2] ** 2 + x[3] ** 2)))
        # ask for slightly more than the required 51 samples, as a margin
        newly = (solved_at < 0) & (run >= 60)
        solved_at = np.where(newly, k * DT, solved_at)

        if k % slice_steps == slice_steps - 1:
            yield

    ok = solved_at >= 0
    score = (closeness + 2.0 * np.minimum(best_run, 60.0) / 60.0
             + np.where(ok, 2.0 + (horizon - solved_at) / horizon, 0.0))
    return score.reshape(P, S).mean(axis=1), ok.reshape(P, S).mean(axis=1)


def search():
    """Cross-entropy search; returns candidate parameter vectors, best first.

    Generator: each `next` does one slice of work.
    """
    rng = np.random.default_rng(12345)

    mean, std = MEAN0.copy(), STD0.copy()
    archive = []
    stall = 0
    best_seen = -1.0
    for gen in range(1, MAX_GENERATIONS + 1):
        pop = mean + std * rng.standard_normal((96, mean.size))
        pop[0] = mean
        pop[:, 3] = np.clip(pop[:, 3], 3.0, 60.0)
        pop[:, 4] = np.clip(pop[:, 4], 0.5, 20.0)
        pop[:, 5] = np.clip(pop[:, 5], 1.0, 5.0)
        score, rate = yield from evaluate(pop, scenarios(rng, 6), 16.0, SLICE)
        order = np.argsort(score)[::-1]
        elite = pop[order[:12]]
        mean = 0.3 * mean + 0.7 * elite.mean(axis=0)
        std = 0.3 * std + 0.7 * elite.std(axis=0) + 0.02 * STD0
        archive.extend(pop[order[:2]])

        top = score[order[0]]
        if top > best_seen + 0.05:
            best_seen, stall = top, 0
        else:
            stall += 1
        # restart if the search is stuck without any success
        if stall >= 12 and rate[order[0]] == 0.0:
            mean = MEAN0 + 0.5 * STD0 * rng.standard_normal(MEAN0.size)
            std = STD0.copy()
            stall, best_seen = 0, -1.0
        if gen >= 20 and rate[order[:12]].mean() > 0.97:
            break

    finalists = np.array([mean] + archive[-30:])
    # up to 31 finalists x 32 scenarios, so use shorter slices
    score, _ = yield from evaluate(finalists, scenarios(rng, 32), 20.0, SLICE // 2)
    return finalists[np.argsort(score)[::-1][:4]]


# ---------------------------------------------------------------------------
# Receding-horizon lookahead on top of the searched policies. Every REPLAN
# control steps, many variants of the current plan (other parameters, plus a
# short torque offset) are rolled out on the nominal model from the predicted
# state. A variant replaces the plan only if it is clearly better at holding
# the tip up; otherwise the behaviour is that of the searched policy.

REPLAN = 15         # control steps per planning cycle
HORIZON = 180       # lookahead, model steps (3.6 s)
VARIANTS = 192
HOLD = 55           # samples; 51 are required
MAX_PLANS = 100     # lookahead cycles per episode (bounds the computation)


def step_plan(x, p, du, left, catching):
    """One control step of (policy + temporary torque offset), vectorised."""
    u, catching = policy(x, p, catching)
    u = np.where((left > 0) & ~catching, np.clip(u + du, -U_MAX, U_MAX), u)
    return u, catching


def lookahead(x0, run0, catching0, plan, rng):
    """Generator doing the rollouts in slices.

    Returns (better plan or None, whether the plan to follow finishes the job).
    """
    p0, du0, left0 = plan
    N = VARIANTS
    p = np.repeat(p0[:, None], N, axis=1)
    # 1..31: offsets only; 32..95: jittered parameters; rest: other candidates
    p[:, 32:96] += 0.2 * STD0[:, None] * rng.standard_normal((STD0.size, 64))
    p[:, 96:] = _candidates[rng.integers(0, len(_candidates), N - 96)].T
    p[3] = np.clip(p[3], 3.0, 60.0)
    p[4] = np.clip(p[4], 0.5, 20.0)
    p[5] = np.clip(p[5], 1.0, 5.0)
    du = rng.uniform(-6.0, 6.0, N)
    left = rng.integers(1, 25, N).astype(float)
    p[:, 0], du[0], left[0] = p0, du0, left0  # variant 0: keep the plan

    x = tuple(np.full(N, v) for v in x0)
    catching = np.full(N, catching0)
    run = np.full(N, float(run0))
    best = run.copy()
    solved = np.full(N, float(HORIZON))
    remaining = left.copy()
    per_call = HORIZON // (REPLAN - 2) + 1

    for k in range(HORIZON):
        u, catching = step_plan(x, p, du, remaining, catching)
        remaining = remaining - 1.0
        x = rk4(x, u, 1.0, 1.0, 0.01)
        x = (x[0], x[1], np.clip(x[2], -40.0, 40.0), np.clip(x[3], -40.0, 40.0))
        z = -np.cos(x[0]) - np.cos(x[0] + x[1])
        run = np.where(z >= 1.62, run + 1.0, 0.0)
        best = np.maximum(best, run)
        solved = np.where((run >= HOLD) & (solved == HORIZON), k, solved)
        if k % per_call == per_call - 1:
            yield

    ok = solved < HORIZON
    if ok[0]:
        return None, True  # the current plan already finishes the job
    score = np.where(ok, 2.0 + (HORIZON - solved) / HORIZON,
                     np.minimum(best, HOLD) / HOLD)
    i = int(np.argmax(score))
    if ok[i] or (best[i] >= 35 and best[i] >= best[0] + 12):
        return (p[:, i].copy(), du[i], left[i]), bool(ok[i])
    return None, False


def predict(x, run, catching, plan):
    """State REPLAN control steps ahead if the current plan is kept."""
    p, du, left = plan
    x = tuple(np.array([v]) for v in x)
    c = np.array([catching])
    for k in range(REPLAN):
        u, c = step_plan(x, p[:, None], du, np.array([left - k]), c)
        x = rk4(x, u, 1.0, 1.0, 0.01)
        z = -np.cos(x[0][0]) - np.cos(x[0][0] + x[1][0])
        run = run + 1 if z >= 1.62 else 0
    return tuple(float(v[0]) for v in x), run, bool(c[0])


_search = None
_candidates = None
_catching = np.zeros(1, dtype=bool)
_steps = 0        # control steps since the search finished
_run = 0          # consecutive samples with the tip high
_plan = None      # (parameters, torque offset, control steps left of the offset)
_planner = None   # lookahead generator still working
_result = None    # its outcome, applied REPLAN steps after it was started
_age = REPLAN     # control steps since the current planning cycle started
_solving = False  # the plan being followed is predicted to finish the job
_plans = 0        # lookahead cycles started
_rng = np.random.default_rng(7)


def reset(seed: int) -> None:
    global _search, _candidates, _catching, _steps, _run, _plan
    global _planner, _result, _age, _solving, _plans, _rng
    _search = None
    _candidates = None
    _catching = np.zeros(1, dtype=bool)
    _steps = 0
    _run = 0
    _plan = None
    _planner = None
    _result = None
    _age = REPLAN
    _solving = False
    _plans = 0
    _rng = np.random.default_rng(7)


def advance_planner():
    global _planner, _result
    try:
        next(_planner)
    except StopIteration as finished:
        _result = finished.value
        _planner = None


def control(obs: dict, t: float) -> list[float]:
    global _search, _candidates, _catching, _steps, _run, _plan
    global _planner, _result, _age, _solving, _plans
    if _candidates is None:
        if _search is None:
            _search = search()
        try:
            next(_search)
        except StopIteration as finished:
            _candidates = finished.value
        return [0.0]

    x = tuple(float(v) for v in (*obs["q"], *obs["qd"]))
    _run = _run + 1 if obs["tip"][1] >= 1.62 else 0

    _age += 1
    if _planner is not None:
        advance_planner()
    if _age >= REPLAN:
        while _planner is not None:
            advance_planner()
        if _result is not None:
            better, _solving = _result
            if better is not None:
                _plan = better
            _result = None

    # if one parameter set has not finished the job after 14 s, try the next
    if _plan is None or (_steps % 700 == 0 and not _solving):
        _plan = (_candidates[(_steps // 700) % len(_candidates)], 0.0, 0.0)
    _steps += 1

    if _age >= REPLAN and _plans < MAX_PLANS:
        state, run, catching = predict(x, _run, bool(_catching[0]), _plan)
        _planner = lookahead(state, run, catching, _plan, _rng)
        _age = 0
        _plans += 1

    p, du, left = _plan
    u, _catching = step_plan(tuple(np.array([v]) for v in x), p[:, None], du,
                             np.array([left]), _catching)
    _plan = (p, du, max(left - 1.0, 0.0))
    return [float(u[0])]
