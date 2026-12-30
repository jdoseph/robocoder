"""Damped-least-squares reach controller for the simulated SO-101."""
import math

import numpy as np

LO = np.array([-1.91986, -1.74533, -1.69, -1.658063, -2.743847])
HI = np.array([1.91986, 1.74533, 1.69, 1.658063, 2.841206])

DT = 0.02
GAIN = 0.12        # fraction of the Cartesian error corrected per step
MAX_STEP = 0.04    # rad per control step (2 rad/s)
MAX_LEAD = 0.15    # rad, commanded minus measured (anti-windup)
DAMPING = 0.025

_state = {}


def _wrap(a: float) -> float:
    return math.atan2(math.sin(a), math.cos(a))


def _ik_goals(obs: dict, q: np.ndarray) -> list:
    """Joint postures that put the tip on the target, best first.

    The arm is a pan joint followed by three parallel pitch joints, so the
    current Jacobian and tip position give the whole geometry. Closed form and
    cheap enough to run inside one control step.
    """
    J = np.array(obs["ee_jac"], dtype=float).reshape(3, 5)
    ee = np.array(obs["ee"], dtype=float)
    target = np.array(obs["target"], dtype=float)

    # Pan axis: choose the rotation sign that puts it near the base.
    options = [(s, np.array([ee[0] - s * J[1, 0], ee[1] + s * J[0, 0]]))
               for s in (1.0, -1.0)]
    s, p0 = min(options, key=lambda o: math.hypot(o[1][0] - 0.039, o[1][1]))
    heading = s * q[0]
    h = np.array([math.cos(heading), math.sin(heading)])
    n = np.array([-h[1], h[0]])
    tip_r, lat = float((ee[:2] - p0) @ h), float((ee[:2] - p0) @ n)

    # Vectors from each pitch joint to the tip, as (radial, height).
    def vectors(sig):
        return [np.array([-sig * J[2, i], sig * float(J[:2, i] @ h)])
                for i in (1, 2, 3)]

    def shoulder_error(sig):
        v = vectors(sig)[0]
        return math.hypot(tip_r - v[0] - 0.03, ee[2] - v[1] - 0.12)

    sig = min((1.0, -1.0), key=shoulder_error)
    v1, v2, v3 = vectors(sig)
    r1, z1 = tip_r - v1[0], ee[2] - v1[1]
    links = [v1 - v2, v2 - v3, v3]
    L1, L2, L3 = (float(np.linalg.norm(v)) for v in links)
    a1, a2, a3 = (math.atan2(v[1], v[0]) for v in links)
    if min(L1, L2, L3) < 0.02:
        return []

    mid = 0.5 * (LO + HI)
    half = 0.5 * (HI - LO)
    rel = target[:2] - p0
    r_abs = math.sqrt(max(float(rel @ rel) - lat * lat, 0.0))
    found = []
    for r in (r_abs, -r_abs):  # reaching forward, or back over the base
        pan = s * _wrap(math.atan2(rel[1], rel[0]) - math.atan2(lat, r))
        if not LO[0] + 0.02 <= pan <= HI[0] - 0.02:
            continue
        R, Z = r - r1, target[2] - z1
        for k in range(120):  # sweep the angle of the last link
            f3 = -math.pi + k * math.pi / 60
            wr, wz = R - L3 * math.cos(f3), Z - L3 * math.sin(f3)
            c = (wr * wr + wz * wz - L1 * L1 - L2 * L2) / (2 * L1 * L2)
            if abs(c) > 1.0:
                continue
            for beta in (math.acos(c), -math.acos(c)):
                f1 = math.atan2(wz, wr) - math.atan2(L2 * math.sin(beta),
                                                     L1 + L2 * math.cos(beta))
                f2 = f1 + beta
                goal = np.array([
                    pan,
                    q[1] - sig * _wrap(f1 - a1),
                    q[2] - sig * _wrap((f2 - f1) - (a2 - a1)),
                    q[3] - sig * _wrap((f3 - f2) - (a3 - a2)),
                    q[4],
                ])
                if np.any(goal < LO + 0.03) or np.any(goal > HI - 0.03):
                    continue
                elbow_z = z1 + L1 * math.sin(f1)
                wrist_z = elbow_z + L2 * math.sin(f2)
                low = max(0.0, 0.06 - min(elbow_z, wrist_z))  # floor
                # Targets come from postures in the middle half of the ranges.
                extreme = np.maximum(
                    np.abs(goal[:4] - mid[:4]) / half[:4] - 0.5, 0.0)
                cost = (float(np.linalg.norm(goal - q))
                        + 4.0 * float(extreme.sum()) + 100.0 * low)
                found.append((cost, goal))
    found.sort(key=lambda item: item[0])
    return [goal for _, goal in found]


def reset(seed: int) -> None:
    _state.clear()
    _state["rng"] = np.random.default_rng(seed)


def control(obs: dict, t: float) -> list[float]:
    if "rng" not in _state:
        reset(0)
    q = np.array(obs["q_rad"][:5], dtype=float)
    err = np.array(obs["target"], dtype=float) - np.array(obs["ee"], dtype=float)
    dist = float(np.linalg.norm(err))

    if "cmd" not in _state:
        _state.update(cmd=q.copy(), gripper=float(obs["q"][5]),
                      best=dist, best_t=t, goal=None, until=0.0, tried=[])
    cmd = _state["cmd"]

    # Stall detection: if stuck far from the target, move to another posture.
    if dist < _state["best"] - 0.005:
        _state["best"], _state["best_t"] = dist, t
    if _state["goal"] is None and dist > 0.018 and t - _state["best_t"] > 0.6:
        # Pick an IK solution unlike the ones already tried.
        tried = _state["tried"]
        goal = next((g for g in _ik_goals(obs, q)
                     if all(np.max(np.abs(g - old)) > 0.35 for old in tried)), None)
        if goal is None:
            mid = 0.5 * (LO + HI)
            half = 0.5 * (HI - LO)
            goal = mid + half * _state["rng"].uniform(-0.4, 0.4, 5)
            # Point the base toward the same place it was already heading.
            goal[0] = q[0]
            tried.clear()
        else:
            tried.append(goal)
        travel = float(np.max(np.abs(goal - cmd))) / MAX_STEP * DT
        _state["goal"], _state["until"] = goal, t + travel + 0.4

    if _state["goal"] is not None:
        step = np.clip(_state["goal"] - cmd, -MAX_STEP, MAX_STEP)
        arrived = np.max(np.abs(_state["goal"] - q)) < 0.02
        if t >= _state["until"] or arrived:
            _state.update(goal=None, best=dist, best_t=t)
    else:
        J = np.array(obs["ee_jac"], dtype=float).reshape(3, 5)
        e = err * min(1.0, 0.12 / max(dist, 1e-9))
        free = np.ones(5, dtype=bool)
        # Drop joints that sit at a limit and would be pushed further into it.
        for _ in range(3):
            Jf = J * free
            step = Jf.T @ np.linalg.solve(Jf @ Jf.T + DAMPING**2 * np.eye(3), e)
            step *= GAIN
            blocked = ((cmd >= HI - 1e-3) & (step > 0)) | ((cmd <= LO + 1e-3) & (step < 0))
            if not np.any(blocked & free):
                break
            free &= ~blocked
        biggest = float(np.max(np.abs(step)))
        if biggest > MAX_STEP:
            step *= MAX_STEP / biggest

    cmd = np.clip(cmd + step, q - MAX_LEAD, q + MAX_LEAD)
    cmd = np.clip(cmd, LO, HI)
    _state["cmd"] = cmd

    norm = 200.0 * (cmd - LO) / (HI - LO) - 100.0
    return [float(v) for v in norm] + [_state["gripper"]]
