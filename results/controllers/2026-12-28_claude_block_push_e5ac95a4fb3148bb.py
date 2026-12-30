import math

import numpy as np

_pushing = False


def reset(seed: int) -> None:
    global _pushing
    _pushing = False


def control(obs: dict, t: float) -> list[float]:
    """Get behind the block (orbiting around it), then push toward the goal."""
    global _pushing
    p = np.array(obs["pusher"], dtype=float)
    b = np.array(obs["block"], dtype=float)
    g = np.array(obs["goal"], dtype=float)

    to_goal = g - b
    dist = float(np.linalg.norm(to_goal))
    if dist < 0.02:
        return [0.0, 0.0]
    d = to_goal / dist

    r = p - b
    along = float(r @ d)          # negative when the pusher is behind the block
    lat = r - along * d           # sideways offset from the push line
    off = float(np.linalg.norm(lat))

    if _pushing:
        if along > -0.035 or off > 0.055 or np.linalg.norm(r) > 0.13:
            _pushing = False
    elif along < -0.06 and off < 0.018 and np.linalg.norm(r) < 0.12:
        _pushing = True

    if _pushing:
        speed = min(0.25, 0.06 + 1.0 * dist)
        # Moving further to the side of the offset steers the block back.
        v = speed * d - 3.0 * lat
    else:
        theta = math.atan2(r[1], r[0])
        want = math.atan2(-d[1], -d[0])
        diff = (want - theta + math.pi) % (2 * math.pi) - math.pi
        if abs(diff) > 0.45:
            # Circle around the block without touching it.
            a = theta + max(-0.6, min(0.6, diff))
            target = b + 0.125 * np.array([math.cos(a), math.sin(a)])
            v = 6.0 * (target - p)
        else:
            target = b - 0.09 * d
            if off < 0.018:
                target = b - 0.065 * d
            v = 5.0 * (target - p)

    # Scale rather than clip, so the direction is preserved.
    peak = float(np.max(np.abs(v)))
    if peak > 0.5:
        v = v * (0.5 / peak)
    return [float(v[0]), float(v[1])]
