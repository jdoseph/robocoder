import numpy as np


def _clip_vel(v, lim=0.5):
    n = float(np.linalg.norm(v))
    if n > lim:
        v = v * (lim / n)
    return v


def _unit(v, fallback):
    n = float(np.linalg.norm(v))
    if n < 1e-9:
        return np.array(fallback, dtype=float)
    return v / n


def control(obs, t):
    p = np.array(obs["pusher"], dtype=float)
    b = np.array(obs["block"], dtype=float)
    g = np.array(obs["goal"], dtype=float)
    wu = obs["wall_upper"]
    wl = obs["wall_lower"]
    top = wu[1] - wu[3]          # lower edge of upper segment
    bottom = wl[1] + wl[3]       # upper edge of lower segment
    gap_y = (top + bottom) / 2.0
    width = top - bottom
    wall_top = wu[1] + wu[3]
    wall_bottom = wl[1] - wl[3]

    side_b = 1.0 if b[0] >= 0 else -1.0
    side_g = 1.0 if g[0] >= 0 else -1.0

    # ---- block target ----
    if side_b == side_g and abs(b[0]) < 0.12 and abs(b[1] - gap_y) < width / 2:
        T = np.array([side_g * 0.25, gap_y])      # just through the gap, then aim at goal
    elif side_b == side_g:
        T = g
    elif abs(b[1] - gap_y) > 0.02 and abs(b[0]) > 0.12:
        T = np.array([side_b * 0.15, gap_y])      # line up with gap on own side
    else:
        T = np.array([side_g * 0.25, gap_y])      # push through gap
    u = _unit(T - b, _unit(g - b, [1.0, 0.0]))

    # pusher waypoints: lateral standoff, then behind the block
    rel = p - b
    cross = u[0] * rel[1] - u[1] * rel[0]
    s = 1.0 if cross >= 0 else -1.0
    perp = np.array([-u[1], u[0]]) * s
    W = b + perp * 0.16 - u * 0.02
    D = b - u * 0.07

    behind = float(rel @ u) < -0.03 and abs(cross) < 0.12
    if behind:
        goal_pt = D
    elif np.linalg.norm(p - W) > 0.04:
        goal_pt = W
    else:
        goal_pt = D

    # ---- wall routing for pusher ----
    tgt = goal_pt
    if p[0] * tgt[0] < 0 and abs(p[0]) >= 0.035:
        if abs(p[1] - gap_y) < width / 2 - 0.04:
            tgt = np.array([0.0, gap_y])
        else:
            tgt = np.array([0.0, wall_top + 0.12 if p[1] > gap_y else wall_bottom - 0.12])

    if behind and np.linalg.norm(p - D) < 0.03:
        v = u * 0.5                      # keep pushing
    else:
        v = _clip_vel(6.0 * (tgt - p))
    return [float(v[0]), float(v[1])]
