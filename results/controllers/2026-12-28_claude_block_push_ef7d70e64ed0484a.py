import math

import numpy as np

ORBIT_RADIUS = 0.12
_pushing = False


def reset(seed: int) -> None:
    global _pushing
    _pushing = False


def control(obs: dict, t: float) -> list[float]:
    """Get behind the block (opposite the goal), then push while steering."""
    global _pushing
    p = np.array(obs["pusher"], dtype=float)
    b = np.array(obs["block"], dtype=float)
    g = np.array(obs["goal"], dtype=float)

    to_goal = g - b
    dist = float(np.linalg.norm(to_goal))
    if dist < 0.03:
        return [0.0, 0.0]
    d = to_goal / dist
    n = np.array([-d[1], d[0]])

    rel = p - b
    r = float(np.linalg.norm(rel))
    along = float(rel @ d)  # negative when behind the block
    side = float(rel @ n)   # lateral offset from the push line

    # Hysteresis between positioning and pushing.
    if _pushing:
        if along > -0.04 or abs(side) > 0.06 or r > 0.17:
            _pushing = False
    elif along < -0.06 and abs(side) < 0.025 and r < 0.16:
        _pushing = True

    if _pushing:
        speed = min(0.2, 0.05 + 0.8 * dist)
        v = speed * d - 2.0 * side * n
    else:
        ang = math.atan2(rel[1], rel[0])
        behind = math.atan2(-d[1], -d[0])
        # Signed shortest rotation from the current angle to "directly behind".
        delta = (behind - ang + math.pi) % (2 * math.pi) - math.pi
        if abs(delta) < 0.5 and r < 0.18:
            # Nearly behind: close in along the push line.
            target = b - 0.085 * d
        else:
            if r < 0.2:
                a = ang + max(-0.6, min(0.6, delta))  # circle around
            else:
                a = ang + max(-1.2, min(1.2, delta))  # approach the orbit
            target = b + ORBIT_RADIUS * np.array([math.cos(a), math.sin(a)])
        v = 5.0 * (target - p)
        # Never cut into the block while circling.
        if r < 0.095 and abs(delta) > 0.5:
            v = v + 6.0 * (0.095 - r) * rel / max(r, 1e-6)

    # Scale rather than clip, to keep the direction.
    m = float(np.max(np.abs(v)))
    if m > 0.5:
        v = v * (0.5 / m)
    return [float(v[0]), float(v[1])]
