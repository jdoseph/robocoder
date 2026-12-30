"""Global-IK controller for so101_reach, with damped-least-squares fine correction.

The arm is a vertical pan joint followed by three parallel pitch joints. With the
wrist roll held fixed, the first observed Jacobian determines this kinematic
chain completely, so inverse kinematics can be solved globally.
"""
import numpy as np

LO = np.array([-1.91986, -1.74533, -1.69, -1.658063, -2.743847, -0.174533])
HI = np.array([1.91986, 1.74533, 1.69, 1.658063, 2.841206, 1.745329])
Z = np.array([0.0, 0.0, 1.0])

GAIN = 0.12        # fraction of the position error corrected per step
DAMPING = 0.03     # DLS damping (m/rad)
MAX_STEP = 0.02    # rad per control step (DLS)
RAMP_STEP = 0.016# rad per control step (joint-space move)
MAX_LEAD = 0.07    # rad the command may run ahead of the measured joint

_state = {}


def reset(seed: int) -> None:
    _state.clear()


def _to_norm(rad):
    norm = 200.0 * (rad - LO) / (HI - LO) - 100.0
    norm[5] = 100.0 * (rad[5] - LO[5]) / (HI[5] - LO[5])
    return norm


def _rot(axis, angle):
    x, y, z = axis
    K = np.array([[0.0, -z, y], [z, 0.0, -x], [-y, x, 0.0]])
    return np.eye(3) + np.sin(angle) * K + (1.0 - np.cos(angle)) * (K @ K)


def _build_model(q, ee, J):
    """Recover the chain (at the current pose) from the position Jacobian."""
    # Pan: pick the axis sign that puts the pan axis near the base.
    best = None
    for s in (1.0, -1.0):
        r = -np.cross(s * Z, J[:, 0])
        c = ee - r
        off = np.hypot(c[0] - 0.039, c[1])
        if best is None or off < best[0]:
            best = (off, s * Z, np.array([c[0], c[1], 0.0]))
    _, a0, c = best
    # Pitch axis: horizontal normal of the plane holding the three columns.
    n = np.linalg.svd(J[:, 1:4])[0][:, 2].copy()
    n[2] = 0.0
    n /= np.linalg.norm(n)
    # Sign: the upper arm points upwards near the start pose.
    if (-np.cross(n, J[:, 1] - J[:, 2]))[2] < 0:
        n = -n
    r1, r2, r3 = [-np.cross(n, J[:, i]) for i in (1, 2, 3)]
    return dict(q0=q[:4].copy(), a0=a0, c=c, n=n, base=ee - r1,
                v1=r1 - r2, v2=r2 - r3, v3=r3)


def _fk(m, q):
    """Positions of elbow, wrist and tip for the four arm joints q."""
    d = q - m["q0"]
    R1 = _rot(m["n"], d[1])
    R2 = R1 @ _rot(m["n"], d[2])
    R3 = R2 @ _rot(m["n"], d[3])
    elbow = m["base"] + R1 @ m["v1"]
    wrist = elbow + R2 @ m["v2"]
    tip = wrist + R3 @ m["v3"]
    R0 = _rot(m["a0"], d[0])
    return [m["c"] + R0 @ (p - m["c"]) for p in (elbow, wrist, tip)]


def _solve_ik(m, target):
    """Return distinct joint solutions, most preferable first."""
    lo, hi = LO[:4] + 0.03, HI[:4] - 0.03
    rng = np.random.default_rng(0)
    found = []
    for k in range(60):
        x = m["q0"].copy() if k == 0 else rng.uniform(0.8 * lo, 0.8 * hi)
        lam = 0.02
        e = target - _fk(m, x)[2]
        for _ in range(40):
            if np.linalg.norm(e) < 0.001:
                break
            tip = target - e
            J = np.array([(_fk(m, x + 1e-5 * u)[2] - tip) / 1e-5
                          for u in np.eye(4)]).T
            dx = J.T @ np.linalg.solve(J @ J.T + lam**2 * np.eye(3), e)
            new = np.clip(x + np.clip(dx, -0.4, 0.4), lo, hi)
            e_new = target - _fk(m, new)[2]
            if np.linalg.norm(e_new) < np.linalg.norm(e):
                x, e, lam = new, e_new, max(lam * 0.5, 0.002)
            else:
                lam *= 4.0
        if np.linalg.norm(e) > 0.006:
            continue
        elbow, wrist, tip = _fk(m, x)
        cost = np.max(np.abs(x - m["q0"])) + 0.2 * np.sum(np.abs(x - m["q0"]))
        # Targets come from poses in the middle half of the ranges.
        cost += 3.0 * np.sum(np.maximum(np.abs(x) - 0.5 * HI[:4], 0.0))
        low = min(elbow[2], wrist[2], (wrist[2] + tip[2]) / 2)
        cost += 100.0 * max(0.06 - low, 0.0)
        # Penalise folding the tip back into the base column.
        for p in (wrist, tip):
            if p[2] < 0.15:
                cost += 40.0 * max(0.09 - np.linalg.norm((p - m["c"])[:2]), 0.0)
        found.append((cost, x))
    found.sort(key=lambda item: item[0])
    distinct = []
    for _, x in found:
        if all(np.max(np.abs(x - y)) > 0.25 for y in distinct):
            distinct.append(x)
    return distinct


def _dls(obs, cmd, err):
    J = np.array(obs["ee_jac"], dtype=float).reshape(3, 5)
    step = GAIN * err
    n = np.linalg.norm(step)
    if n > 0.012:
        step *= 0.012 / n
    active = np.ones(5, dtype=bool)
    for _ in range(5):
        Ja = J * active
        dq = Ja.T @ np.linalg.solve(Ja @ Ja.T + DAMPING**2 * np.eye(3), step)
        # Drop joints that would be pushed past their limits and re-solve.
        blocked = active & (((cmd >= HI[:5] - 1e-3) & (dq > 0)) |
                            ((cmd <= LO[:5] + 1e-3) & (dq < 0)))
        if not blocked.any():
            break
        active &= ~blocked
    peak = np.max(np.abs(dq))
    if peak > MAX_STEP:
        dq *= MAX_STEP / peak
    return dq


def control(obs: dict, t: float) -> list[float]:
    q = np.array(obs["q_rad"], dtype=float)
    ee = np.array(obs["ee"], dtype=float)
    target = np.array(obs["target"], dtype=float)
    err = target - ee
    dist = float(np.linalg.norm(err))

    if "cmd" not in _state or t < _state["t"]:
        _state.clear()
        J = np.array(obs["ee_jac"], dtype=float).reshape(3, 5)
        model = _build_model(q, ee, J)
        _state.update(cmd=q.copy(), grip=q[5], roll=q[4], best=dist, best_t=t,
                      goals=_solve_ik(model, target), index=0)
    _state["t"] = t
    cmd = _state["cmd"]
    goals = _state["goals"]

    # If there is no progress for a while, try the next IK solution.
    if dist < _state["best"] - 0.004:
        _state["best"], _state["best_t"] = dist, t
    if dist > 0.018 and t - _state["best_t"] > 1.0:
        _state["index"] += 1
        _state["best"], _state["best_t"] = dist, t

    # One pass through the IK solutions, then a turn of pure DLS, and repeat.
    i = _state["index"] % (len(goals) + 1)
    if i != _state.get("active"):
        _state.update(active=i, arrived=i == len(goals))

    if not _state["arrived"]:
        # Joint-space move to the solution, keeping the initial wrist roll.
        goal = np.append(goals[i], _state["roll"])
        dq = goal - cmd[:5]
        dq *= min(1.0, RAMP_STEP / max(np.max(np.abs(dq)), 1e-9))
        _state["arrived"] = bool(np.max(np.abs(goal - cmd[:5])) <= RAMP_STEP)
        # Moving time is not a stall, unless the arm is pushing on something.
        pushing = (np.max(np.abs(cmd[:5] - q[:5])) > MAX_LEAD - 0.005
                   and np.max(np.abs(obs["qd"][:5])) < 0.1)
        if not pushing:
            _state["best_t"] = max(_state["best_t"], t - 0.5)
    else:
        # Arrived: refine with feedback on the measured tip error.
        dq = _dls(obs, cmd[:5], err)

    cmd[:5] = np.clip(cmd[:5] + dq, q[:5] - MAX_LEAD, q[:5] + MAX_LEAD)
    cmd[:5] = np.clip(cmd[:5], LO[:5], HI[:5])
    cmd[5] = _state["grip"]
    return [float(v) for v in _to_norm(cmd)]
