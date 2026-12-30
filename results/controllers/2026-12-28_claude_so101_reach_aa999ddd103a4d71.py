"""SO-101 reaching: global IK on a model recovered from the observed Jacobian,
a joint-space move to that solution, then damped-least-squares servoing."""

import numpy as np

LO = np.array([-1.91986, -1.74533, -1.69, -1.658063, -2.743847])
HI = np.array([1.91986, 1.74533, 1.69, 1.658063, 2.841206])
Z = np.array([0.0, 0.0, 1.0])

GAIN = 0.12        # fraction of the remaining error commanded per step
MAX_STEP = 0.018   # servo phase, rad per 20 ms
MOVE_STEP = 0.024  # joint-space move, rad per 20 ms
MAX_LEAD = 0.08    # rad the command may run ahead of the measured joint
DAMPING = 0.03
PATIENCE = 1.3     # s of unsuccessful servoing before trying another solution

_q_cmd = None
_grip = None
_goals = []
_goal_index = 0
_servo_since = None
_move_since = 0.0


def reset(seed: int) -> None:
    global _q_cmd, _grip, _goals, _goal_index, _servo_since, _move_since
    _move_since = 0.0
    _q_cmd = None
    _grip = None
    _goals = []
    _goal_index = 0
    _servo_since = None


def _rz(a):
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def _build_model(q, ee, jac):
    """Recover pan axis and the three pitch links (wrist roll held fixed).

    Returns None if the recovered geometry does not look like an SO-101.
    """
    # Pan axis: vertical, sense and position chosen to match the base.
    options = []
    for s in (1.0, -1.0):
        c = np.array([ee[0] - jac[1, 0] / s, ee[1] + jac[0, 0] / s, 0.0])
        options.append((np.hypot(c[0] - 0.0388, c[1]), s, c))
    pan_error, s, c = min(options, key=lambda o: o[0])

    # Common normal of the three pitch joints.
    n = np.linalg.svd(jac[:, 1:4].T)[2][-1]
    n[2] = 0.0
    n /= np.linalg.norm(n)
    unpan = _rz(-s * q[0])
    ee0 = unpan @ (ee - c)
    n0 = unpan @ n

    best = None
    for bits in range(8):
        sig = [1.0 if bits & (1 << i) else -1.0 for i in range(3)]
        r = [unpan @ np.cross(jac[:, i + 1], sig[i] * n) for i in range(3)]
        p1 = ee0 - r[0]
        links = [r[0] - r[1], r[1] - r[2], r[2]]
        radial = p1 - (p1 @ n0) * n0
        score = (abs(p1[2] - 0.117)
                 + abs(np.hypot(radial[0], radial[1]) - 0.030)
                 + abs(np.linalg.norm(links[0]) - 0.116)
                 + abs(np.linalg.norm(links[1]) - 0.135))
        if best is None or score < best[0]:
            best = (score, sig, p1, links)

    score, sig, p1, links = best
    if score + pan_error > 0.04:
        return None
    return {"s": s, "c": c, "n": n0, "sig": np.array(sig), "p1": p1,
            "links": links, "ref": q[:4].copy()}


def _forward(m, th):
    """Tip position, 3x4 Jacobian and lowest joint height for pan + pitch."""
    d = m["sig"] * (th[1:4] - m["ref"][1:4])
    angles = np.cumsum(d)
    v = [np.cos(a) * link + np.sin(a) * np.cross(m["n"], link)
         for a, link in zip(angles, m["links"])]
    rot = _rz(m["s"] * th[0])
    local = m["p1"] + v[0] + v[1] + v[2]
    world = rot @ local
    tail = [v[0] + v[1] + v[2], v[1] + v[2], v[2]]
    jac = np.empty((3, 4))
    jac[:, 0] = m["s"] * np.cross(Z, world)
    for i in range(3):
        jac[:, i + 1] = rot @ (m["sig"][i] * np.cross(m["n"], tail[i]))
    low = min(m["p1"][2] + v[0][2], m["p1"][2] + v[0][2] + v[1][2], local[2])
    return m["c"] + world, jac, low


def _solve_ik(m, q, target):
    """Multi-start IK. Returns joint goals, most preferable first."""
    rng = np.random.default_rng(0)
    lo, hi = LO[:4] + 0.02, HI[:4] - 0.02
    found = []
    for k in range(50):
        th = q[:4].copy() if k == 0 else rng.uniform(lo, hi)
        for _ in range(60):
            tip, jac, _low = _forward(m, th)
            err = target - tip
            if np.linalg.norm(err) < 0.002:
                break
            step = jac.T @ np.linalg.solve(
                jac @ jac.T + 0.02**2 * np.eye(3), err)
            peak = np.max(np.abs(step))
            if peak > 0.3:
                step *= 0.3 / peak
            th = np.clip(th + step, lo, hi)
        tip, _jac, low = _forward(m, th)
        miss = np.linalg.norm(target - tip)
        move = np.abs(th - q[:4])
        cost = (np.max(move) + 0.2 * np.sum(move)
                + 100.0 * max(0.0, miss - 0.005)          # roll can fix a little
                + 40.0 * max(0.0, 0.05 - low)             # keep off the floor
                + 0.5 * np.sum(np.maximum(0.0, np.abs(th) - 0.85 * HI[:4])))
        found.append((cost, miss, th))
    found.sort(key=lambda f: f[0])

    goals = []
    for _cost, miss, th in found:
        if miss > 0.035:
            continue
        if all(np.max(np.abs(th - g[:4])) > 0.3 for g in goals):
            goals.append(np.append(th, q[4]))
    return goals[:3]


def _servo_step(err, jac):
    # Joints pushing against a limit are dropped from the solve so the
    # others take over their share of the motion.
    active = np.ones(5, dtype=bool)
    for _ in range(5):
        ja = jac * active
        inv = ja.T @ np.linalg.inv(ja @ ja.T + DAMPING**2 * np.eye(3))
        dq = inv @ (GAIN * err)
        blocked = active & (((_q_cmd >= HI - 1e-3) & (dq > 0)) |
                            ((_q_cmd <= LO + 1e-3) & (dq < 0)))
        if not blocked.any():
            break
        active &= ~blocked

    # Weak pull toward mid-range in the null space, to stay clear of limits.
    centre = 0.5 * (LO + HI)
    dq += (np.eye(5) - inv @ ja) @ (0.003 * (centre - _q_cmd) * active)

    # Scale the whole step to preserve its direction.
    peak = np.max(np.abs(dq))
    if peak > MAX_STEP:
        dq *= MAX_STEP / peak
    return dq


def control(obs: dict, t: float) -> list[float]:
    global _q_cmd, _grip, _goals, _goal_index, _servo_since, _move_since
    q = np.array(obs["q_rad"][:5], dtype=float)
    ee = np.array(obs["ee"], dtype=float)
    target = np.array(obs["target"], dtype=float)
    jac = np.array(obs["ee_jac"], dtype=float).reshape(3, 5)

    if _q_cmd is None:
        _q_cmd = q.copy()
        _grip = float(obs["q"][5])
        model = _build_model(q, ee, jac)
        _goals = _solve_ik(model, q, target) if model else []
        _goal_index = 0
        _servo_since = None if _goals else t

    err = target - ee

    if _servo_since is None:
        # Synchronised joint-space move to the IK solution.
        dq = _goals[_goal_index] - _q_cmd
        peak = np.max(np.abs(dq))
        if peak <= MOVE_STEP:
            _servo_since = t
        else:
            dq *= MOVE_STEP / peak
            if t - _move_since > 2.8:  # blocked on the way: servo instead
                _servo_since = t
    elif (t - _servo_since > PATIENCE and np.linalg.norm(err) > 0.02
          and len(_goals) > 1):
        _goal_index = (_goal_index + 1) % len(_goals)
        _servo_since = None
        _move_since = t
        dq = np.zeros(5)
    else:
        dq = _servo_step(err, jac)

    _q_cmd = np.clip(_q_cmd + dq, q - MAX_LEAD, q + MAX_LEAD)
    _q_cmd = np.clip(_q_cmd, LO, HI)

    norm = 200.0 * (_q_cmd - LO) / (HI - LO) - 100.0
    return [float(v) for v in norm] + [_grip]
