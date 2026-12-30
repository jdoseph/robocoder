import math

import numpy as np

ORBIT_RADIUS = 0.115  # clears the block corner (0.057) plus pusher radius (0.03)

_pushing = False


def reset(seed: int) -> None:
    global _pushing
    _pushing = False


def _wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def control(obs: dict, t: float) -> list[float]:
    global _pushing
    pusher = np.array(obs["pusher"], dtype=float)
    block = np.array(obs["block"], dtype=float)
    vel = np.array(obs["block_vel"], dtype=float)
    goal = np.array(obs["goal"], dtype=float)

    # Aim from where the block is about to be, which damps sideways drift.
    to_goal = goal - (block + 0.15 * vel)
    dist = float(np.linalg.norm(goal - block))
    d = to_goal / (np.linalg.norm(to_goal) + 1e-9)

    rel = pusher - block
    radius = float(np.linalg.norm(rel))
    phi = math.atan2(rel[1], rel[0])
    err = _wrap(math.atan2(-d[1], -d[0]) - phi)

    along = float(rel @ d)
    lateral = rel - along * d
    offset = float(np.linalg.norm(lateral))

    if _pushing:
        if abs(err) > 0.8 or radius > 0.18:
            _pushing = False
    elif abs(err) < 0.25 and radius < 0.15:
        _pushing = True

    if _pushing:
        speed = min(0.25, 0.06 + 1.0 * dist)
        # Slow the advance while the pusher is still far off the push line.
        forward = speed * max(0.2, 1.0 - offset / 0.05)
        v = forward * d - 4.0 * lateral
    else:
        # Circle around the block without touching it until behind it.
        step = max(-0.6, min(0.6, err))
        angle = phi + step
        r = ORBIT_RADIUS
        if radius > 0.2:
            # Far away: head for the circle; go around if the block is in the way.
            step = max(-1.2, min(1.2, err))
            angle = phi + step
        target = block + r * np.array([math.cos(angle), math.sin(angle)])
        v = 6.0 * (target - pusher)
        if radius < 0.095:
            v += 6.0 * (0.095 - radius) * rel / (radius + 1e-9)

    peak = float(np.max(np.abs(v)))
    if peak > 0.5:
        v = v * (0.5 / peak)
    return [float(v[0]), float(v[1])]
