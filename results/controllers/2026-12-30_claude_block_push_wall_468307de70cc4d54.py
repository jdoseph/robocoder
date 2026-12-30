"""Pusher controller: steer the block along gap-aligned waypoints, then to the goal."""
import math

import numpy as np

PUSHER_R = 0.03
BEHIND = 0.085   # pusher-to-block distance used when lining up a push
ORBIT = 0.115    # radius for circling around the block

_state = {}


def reset(seed: int) -> None:
    _state.clear()


def _wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def _unit(v):
    return v / (np.linalg.norm(v) + 1e-9)


def _free(p, walls, margin=PUSHER_R + 0.004):
    """True if a pusher centred at p does not touch a wall."""
    for cx, cy, hx, hy in walls:
        dx = max(abs(p[0] - cx) - hx, 0.0)
        dy = max(abs(p[1] - cy) - hy, 0.0)
        if math.hypot(dx, dy) < margin:
            return False
    return True


def _path_free(a, b, walls):
    n = int(np.linalg.norm(b - a) / 0.01) + 2
    return all(_free(a + (b - a) * s, walls) for s in np.linspace(0, 1, n))


def _block_target(block, goal, gap_y, gap_w):
    """Next point the block should head for."""
    s = 1.0 if goal[0] > 0 else -1.0
    x = s * block[0]
    dy = block[1] - gap_y
    if x > 0.11 or (x > 0.085 and abs(dy) < 0.04):
        return goal.copy()
    if abs(x) <= 0.09 and abs(dy) < gap_w / 2:
        tx = x + 0.07                      # inside the gap: go through
    elif x > 0.09:
        return goal.copy()
    elif abs(dy) < 0.03:
        tx = x + 0.12                      # lined up with the gap
    elif x > -0.18:
        tx = min(x, -0.16)                 # too close to the wall: line up first
    else:
        tx = min(x + max(0.02, 0.14 - abs(dy)), -0.16)
    return np.array([s * tx, gap_y])


def _navigate(p, wp, block, walls, gap_y):
    """Intermediate point for the pusher, avoiding the wall and the block."""
    if not _path_free(p, wp, walls):
        side_p = 1.0 if p[0] >= 0 else -1.0
        side_w = 1.0 if wp[0] >= 0 else -1.0
        if abs(p[1] - gap_y) < 0.025:
            return np.array([side_w * 0.12, gap_y])
        if side_p != side_w or abs(p[0]) < 0.1:
            return np.array([side_p * 0.11, gap_y])
    # step around the block if it lies on the way
    seg = wp - p
    s = float(np.clip(np.dot(block - p, seg) / (np.dot(seg, seg) + 1e-9), 0, 1))
    near = p + s * seg
    if 0.02 < s < 0.98 and np.linalg.norm(near - block) < 0.09:
        n = _unit(np.array([-seg[1], seg[0]]))
        if np.dot(near - block, n) < 0:
            n = -n
        for sign in (1.0, -1.0):
            q = block + sign * n * 0.13
            if _free(q, walls):
                return q
    return wp


def control(obs: dict, t: float) -> list[float]:
    p = np.array(obs["pusher"], float)
    block = np.array(obs["block"], float)
    bvel = np.array(obs["block_vel"], float)
    goal = np.array(obs["goal"], float)
    walls = [obs["wall_upper"], obs["wall_lower"]]
    top = walls[0][1] - walls[0][3]
    bottom = walls[1][1] + walls[1][3]
    gap_y = (top + bottom) / 2
    gap_w = top - bottom

    target = _block_target(block, goal, gap_y, gap_w)
    to_t = target - block
    dist_t = float(np.linalg.norm(to_t))
    base = math.atan2(to_t[1], to_t[0])
    # counteract sideways drift of the block
    perp = np.array([-math.sin(base), math.cos(base)])
    base -= float(np.clip(1.5 * np.dot(bvel, perp), -0.25, 0.25))

    # closest push direction for which the pusher fits behind the block
    ang = base
    for k in range(0, 16):
        found = False
        for sign in (1, -1):
            a = base + sign * k * 0.1
            q = block - BEHIND * np.array([math.cos(a), math.sin(a)])
            if _free(q, walls):
                ang, found = a, True
                break
        if found:
            break
    d = np.array([math.cos(ang), math.sin(ang)])

    rel = p - block
    r = float(np.linalg.norm(rel))
    phi = math.atan2(rel[1], rel[0])
    diff = _wrap(ang + math.pi - phi)
    along = float(np.dot(rel, d))
    lateral = rel - along * d

    pushing = _state.get("pushing", False)
    limit = 0.55 if pushing else 0.25
    pushing = abs(diff) < limit and r < 0.14
    _state["pushing"] = pushing

    if pushing:
        goal_dist = float(np.linalg.norm(goal - block))
        speed = min(0.22, 0.05 + 0.8 * goal_dist)
        if abs(block[0]) < 0.14:
            speed = min(speed, 0.15)
        speed *= max(0.3, 1.0 - float(np.linalg.norm(lateral)) / 0.05)
        cmd = speed * d - 4.0 * lateral
    else:
        if r > 0.17:
            wp = block - BEHIND * d
        elif abs(diff) < 0.3:
            wp = block - 0.078 * d
        else:
            direction = 1.0 if diff > 0 else -1.0
            # go the other way round if the short arc runs into the wall
            def clear(dr, sweep):
                return all(
                    _free(block + ORBIT * np.array([math.cos(phi + dr * a), math.sin(phi + dr * a)]), walls)
                    for a in np.linspace(0.2, max(sweep, 0.2), 10))
            if not clear(direction, abs(diff)) and clear(-direction, 2 * math.pi - abs(diff)):
                direction = -direction
            nxt = phi + direction * 0.6
            wp = block + ORBIT * np.array([math.cos(nxt), math.sin(nxt)])
        wp = _navigate(p, wp, block, walls, gap_y)
        cmd = 6.0 * (wp - p)
        n = float(np.linalg.norm(cmd))
        if n > 0.45:
            cmd *= 0.45 / n

    # unstick: if the block has not moved for a while, back off and re-approach
    ref = _state.get("ref")
    if ref is None or np.linalg.norm(block - ref[0]) > 0.02:
        _state["ref"] = (block.copy(), t)
    elif t - ref[1] > 2.5:
        _state["ref"] = (block.copy(), t)
        _state["back_until"] = t + 0.3
    if t < _state.get("back_until", -1.0):
        cmd = 0.25 * _unit(rel) + 0.1 * _unit(np.array([-rel[1], rel[0]]))
        if not _free(p + 0.15 * cmd, walls):
            cmd = 0.25 * _unit(np.array([math.copysign(0.1, p[0]), gap_y]) - p)
        _state["pushing"] = False

    if dist_t < 1e-3:
        cmd = np.zeros(2)
    return [float(np.clip(cmd[0], -0.5, 0.5)), float(np.clip(cmd[1], -0.5, 0.5))]
