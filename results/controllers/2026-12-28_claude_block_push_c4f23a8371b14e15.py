import math

import numpy as np

ORBIT_RADIUS = 0.12   # clears the block corners (0.057 + 0.03)
pushing = False


def reset(seed: int) -> None:
    global pushing
    pushing = False


def wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def control(obs: dict, t: float) -> list[float]:
    global pushing
    p = np.array(obs["pusher"], dtype=float)
    b = np.array(obs["block"], dtype=float)
    bv = np.array(obs["block_vel"], dtype=float)
    g = np.array(obs["goal"], dtype=float)

    to_goal = g - b
    dist = float(np.linalg.norm(to_goal))
    if dist < 0.025:
        return [0.0, 0.0]

    rel = p - b
    r = max(float(np.linalg.norm(rel)), 1e-6)
    radial = rel / r
    tangent = np.array([-radial[1], radial[0]])

    behind = math.atan2(-to_goal[1], -to_goal[0])
    err = wrap(behind - math.atan2(rel[1], rel[0]))

    # hysteresis between lining up and pushing
    if pushing:
        pushing = abs(err) < 0.8 and r < 0.16
    else:
        pushing = abs(err) < 0.3 and r < 0.15

    if pushing:
        # Block moves roughly along pusher->centre, so over-rotate to steer it.
        steer = err + 0.8 * max(-0.5, min(0.5, err))
        speed = max(0.08, min(0.3, 1.2 * dist))
        v = -radial * speed * max(0.3, math.cos(steer)) + tangent * max(-0.3, min(0.3, 2.5 * steer * r))
    else:
        swing = max(-0.4, min(0.4, 4.0 * err * ORBIT_RADIUS))
        # if well inside the orbit, back out before swinging round
        if r < 0.095:
            swing *= 0.3
        inward = max(-0.4, min(0.4, 5.0 * (ORBIT_RADIUS - r)))
        v = tangent * swing + radial * inward + bv

    # scale to the actuator limit without changing direction
    peak = float(np.max(np.abs(v)))
    if peak > 0.5:
        v = v * (0.5 / peak)
    return [float(v[0]), float(v[1])]
