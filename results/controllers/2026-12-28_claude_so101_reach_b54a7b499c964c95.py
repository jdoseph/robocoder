"""Global-IK reach controller for the simulated SO-101.

The arm is a vertical pan joint followed by three parallel pitch joints. With
wrist_roll held fixed, its whole geometry follows from one observation of
(q_rad, ee, ee_jac), so every IK branch can be solved in closed form instead of
descending a local gradient. A small damped-least-squares trim then removes the
residual error.
"""
import math

import numpy as np

LO = np.array([-1.91986, -1.74533, -1.69, -1.658063, -2.743847])
HI = np.array([1.91986, 1.74533, 1.69, 1.658063, 2.841206])

VMAX = 0.045  # rad per control step, fastest joint
ACC = 0.004  # rad per step^2

_s = {}


def reset(seed: int) -> None:
    _s.clear()


def _rot(a, v):
    """Rotate a planar (radial, z) vector by angle a about the pitch axis."""
    c, s = math.cos(a), math.sin(a)
    return np.array([c * v[0] + s * v[1], -s * v[0] + c * v[1]])


def _ang(v):
    """Angle of a planar vector, in the same rotation sense as _rot."""
    return math.atan2(-v[1], v[0])


def _wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def _identify(q, ee, J):
    """Recover the kinematic model from one observation."""
    # Pan: column 0 = s * z x (ee - c). Pick the sign that puts c near the base.
    best = None
    for s in (-1.0, 1.0):
        c = np.array([ee[0] - s * J[1, 0], ee[1] + s * J[0, 0]])
        score = abs(c[1]) + abs(c[0] - 0.039)
        if best is None or score < best[0]:
            best = (score, s, c)
    _, s, c = best
    psi = s * q[0]
    er = np.array([math.cos(psi), math.sin(psi), 0.0])
    n0 = np.array([-math.sin(psi), math.cos(psi), 0.0])
    rel = ee - np.array([c[0], c[1], 0.0])
    e_pl = np.array([rel @ er, ee[2]])
    d = float(rel @ n0)

    # Pitch joints: ee - pivot_i (in plane) = J_i x n.
    best = None
    for sig in (1.0, -1.0):
        piv = []
        for i in (1, 2, 3):
            v = np.cross(J[:, i], sig * n0)
            piv.append(e_pl - np.array([v @ er, v[2]]))
        score = float(np.linalg.norm(piv[0] - np.array([0.03, 0.117])))
        if best is None or score < best[0]:
            best = (score, sig, piv)
    _, sig, (p1, p2, p3) = best
    a1 = sig * q[1]
    a2 = a1 + sig * q[2]
    a3 = a2 + sig * q[3]
    return dict(s=s, c=c, d=d, sig=sig, p1=p1,
                l1=_rot(-a1, p2 - p1), l2=_rot(-a2, p3 - p2),
                l3=_rot(-a3, e_pl - p3))


def _points(m, q):
    """Planar positions of the elbow, wrist and tip."""
    a1 = m["sig"] * q[1]
    a2 = a1 + m["sig"] * q[2]
    a3 = a2 + m["sig"] * q[3]
    p2 = m["p1"] + _rot(a1, m["l1"])
    p3 = p2 + _rot(a2, m["l2"])
    return p2, p3, p3 + _rot(a3, m["l3"])


def _fk(m, q):
    tip = _points(m, q)[2]
    psi = m["s"] * q[0]
    cs, sn = math.cos(psi), math.sin(psi)
    return np.array([m["c"][0] + tip[0] * cs - m["d"] * sn,
                     m["c"][1] + tip[0] * sn + m["d"] * cs,
                     tip[1]])


def _collision_cost(m, q):
    p2, p3, tip = _points(m, q)
    cost = 0.0
    for p in (p2, p3, 0.5 * (p3 + tip), tip):
        cost += max(0.0, 0.045 - p[1])  # floor
        if abs(p[0] - 0.01) < 0.07:  # base and shoulder housing
            cost += max(0.0, 0.11 - p[1])
    return cost


def _solve(m, target, q_now):
    """IK solutions, ranked; at most a few well separated ones."""
    sig, l1 = m["sig"], m["l1"]
    rel = target[:2] - m["c"]
    rho_abs = math.sqrt(max(float(rel @ rel) - m["d"] ** 2, 0.0))
    found = []
    for rho in (rho_abs, -rho_abs):
        psi = math.atan2(rel[1], rel[0]) - math.atan2(m["d"], rho)
        q0 = _wrap(psi) / m["s"]
        if not LO[0] <= q0 <= HI[0]:
            continue
        goal = np.array([rho, target[2]]) - m["p1"]
        for q3 in np.linspace(LO[3] + 0.03, HI[3] - 0.03, 121):
            # Two-link problem: l1 and the rigid forearm+hand b.
            b = m["l2"] + _rot(sig * q3, m["l3"])
            n1, n2 = np.linalg.norm(l1), np.linalg.norm(b)
            cos_g = (goal @ goal - n1**2 - n2**2) / (2 * n1 * n2)
            if abs(cos_g) > 1.0:
                continue
            for g in (math.acos(cos_g), -math.acos(cos_g)):
                # g is the angle from l1 to the rotated b.
                a12 = _wrap(g - (_ang(b) - _ang(l1)))  # = sig * q2
                a1 = _wrap(_ang(goal) - _ang(l1 + _rot(a12, b)))
                q = np.array([q0, a1 / sig, a12 / sig, q3, q_now[4]])
                if np.any(q < LO + 0.02) or np.any(q > HI - 0.02):
                    continue
                path = max(_collision_cost(m, q_now + f * (q - q_now))
                           for f in (0.25, 0.5, 0.75))
                frac = np.abs(2 * (q - LO) / (HI - LO) - 1)[1:4]
                cost = (float(np.max(np.abs(q - q_now)))
                        + 100.0 * _collision_cost(m, q) + 30.0 * path
                        + 1.5 * float(np.sum(np.maximum(frac - 0.55, 0.0))))
                found.append((cost, q))
    found.sort(key=lambda x: x[0])
    picked = []
    for _, q in found:
        if all(np.max(np.abs(q - p)) > 0.5 for p in picked):
            picked.append(q)
        if len(picked) == 4:
            break
    return picked


def control(obs: dict, t: float) -> list[float]:
    q = np.array(obs["q_rad"][:5], dtype=float)
    ee = np.array(obs["ee"], dtype=float)
    J = np.array(obs["ee_jac"], dtype=float).reshape(3, 5)
    target = np.array(obs["target"], dtype=float)
    err = target - ee
    dist = float(np.linalg.norm(err))

    if "cmd" not in _s or t == 0.0:
        _s.clear()
        sols = _solve(_identify(q, ee, J), target, q)
        _s.update(cmd=q.copy(), start=q.copy(), grip=float(obs["q"][5]),
                  sols=sols, idx=0, queue=sols[:1], speed=0.0, idle=0)

    cmd = _s["cmd"]
    if _s["queue"]:
        # Straight joint-space move with a trapezoidal speed profile.
        delta = _s["queue"][0] - cmd
        rem = float(np.max(np.abs(delta)))
        _s["speed"] = min(_s["speed"] + ACC, VMAX, math.sqrt(2 * ACC * rem))
        if rem <= max(_s["speed"], 0.004):
            cmd = _s["queue"].pop(0)
            _s["speed"] = 0.0
        else:
            cmd = cmd + delta * (_s["speed"] / rem)
    else:
        # Trim on the measured error.
        e = err * min(1.0, 0.05 / max(dist, 1e-9))
        Ja = J.copy()
        Ja[:, 4] = 0.0
        dq = Ja.T @ np.linalg.solve(Ja @ Ja.T + 0.02**2 * np.eye(3), e)
        step = 0.1 * dq
        peak = float(np.max(np.abs(step)))
        if peak > 0.03:
            step *= 0.03 / peak
        cmd = np.clip(cmd + step, LO, HI)
        cmd = np.clip(cmd, q - 0.15, q + 0.15)

        # Still off after settling: blocked, so try another IK branch.
        _s["idle"] = _s["idle"] + 1 if dist > 0.018 else 0
        if _s["idle"] >= 35 and len(_s["sols"]) > 1:
            _s["idx"] = (_s["idx"] + 1) % len(_s["sols"])
            _s["queue"] = [_s["start"], _s["sols"][_s["idx"]]]
            _s["idle"] = 0

    cmd = np.clip(cmd, LO, HI)
    _s["cmd"] = cmd
    norm = 200.0 * (cmd - LO) / (HI - LO) - 100.0
    return [float(v) for v in np.clip(norm, -100.0, 100.0)] + [_s["grip"]]
