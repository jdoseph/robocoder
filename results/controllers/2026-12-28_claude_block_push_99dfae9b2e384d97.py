"""Push controller: orbit to get behind the block, then push with lateral feedback."""
import math

import numpy as np

ORBIT_RADIUS = 0.125   # clears the block corners (0.057 + 0.03 = 0.087)
V_MAX = 0.5

_pushing = False


def reset(seed: int) -> None:
    global _pushing
    _pushing = False


def _limit(v, vmax):
    """Scale v so no component exceeds vmax, keeping its direction."""
    m = float(np.max(np.abs(v)))
    if m > vmax:
        v = v * (vmax / m)
    return [float(v[0]), float(v[1])]


def control(obs: dict, t: float) -> list[float]:
    global _pushing
    p = np.array(obs["pusher"], dtype=float)
    b = np.array(obs["block"], dtype=float)
    g = np.array(obs["goal"], dtype=float)
    bv = np.array(obs["block_vel"], dtype=float)

    to_goal = g - b
    dist = float(np.linalg.norm(to_goal))
    if dist < 0.03:
        return [0.0, 0.0]

    # Aim using a short velocity prediction to damp sideways drift.
    aim = g - (b + 0.1 * bv)
    d = aim / max(float(np.linalg.norm(aim)), 1e-9)
    n = np.array([-d[1], d[0]])

    r = p - b
    radius = float(np.linalg.norm(r))
    theta = math.atan2(r[1], r[0])
    behind = math.atan2(-d[1], -d[0])
    err = (behind - theta + math.pi) % (2 * math.pi) - math.pi

    if _pushing:
        if abs(err) > 0.9 or radius > 0.16:
            _pushing = False
    elif abs(err) < 0.25 and radius < 0.14:
        _pushing = True

    if _pushing:
        speed = min(0.22, 0.05 + 0.8 * dist)
        lateral = float(np.dot(r, n))
        # Slow the advance while badly off the push line.
        forward = speed * max(0.3, 1.0 - abs(lateral) / 0.05)
        side = max(-0.25, min(0.25, -3.5 * lateral))
        return _limit(forward * d + side * n, V_MAX)

    # Reposition: travel around the block without touching it.
    if abs(err) > 0.25:
        a = theta + max(-0.6, min(0.6, err))
        target = b + ORBIT_RADIUS * np.array([math.cos(a), math.sin(a)])
    else:
        target = b - 0.085 * d
    return _limit(6.0 * (target - p), V_MAX)
