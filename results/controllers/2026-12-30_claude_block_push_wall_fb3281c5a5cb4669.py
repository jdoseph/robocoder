import math
import numpy as np

_S = {}


def reset(seed: int) -> None:
    _S.update(push=False, lane=False, ref=None, ref_t=0.0,
              kick_until=0.0, kick_sign=-1.0)


reset(0)


def _unit(v):
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-9 else np.zeros(2)


def _near_wall(p, walls, margin):
    return any(abs(p[0] - w[0]) < w[2] + margin and abs(p[1] - w[1]) < w[3] + margin
               for w in walls)


def _block_goal(b, goal, gap_y, half_gap):
    """Current sub-target for the block, and whether it is the final goal."""
    gs = 1.0 if goal[0] > 0 else -1.0
    u = b[0] * gs  # negative on the start side
    if u > 0.11:
        return goal, True
    off = abs(b[1] - gap_y)
    if -0.13 < u < -0.05 and off > half_gap - 0.035:
        # in front of the wall face: slide along it (slightly away), not into it
        _S["lane"] = False
        return np.array([b[0] - gs * 0.02, gap_y]), False
    if _S["lane"]:
        if off > 0.04 and u < -0.12:
            _S["lane"] = False
    elif (off < 0.018 and u > -0.23) or u > -0.11:
        _S["lane"] = True
    if _S["lane"]:
        return np.array([b[0] + gs * 0.08, gap_y]), False
    return np.array([-gs * 0.18, gap_y]), False


def _navigate(p, target, b, walls, gap_y):
    """Next point for the free pusher on the way to target, avoiding wall and block."""
    ps = 1.0 if p[0] > 0 else -1.0
    ts = 1.0 if target[0] > 0 else -1.0
    if ps != ts and abs(p[1]) < 0.55:
        # go through the gap
        if abs(p[1] - gap_y) > 0.025 and abs(p[0]) > 0.07:
            target = np.array([ps * 0.1, gap_y])
        else:
            target = np.array([ts * 0.12, gap_y])

    radius = 0.11
    seg = target - p
    len2 = float(seg @ seg)
    s = min(1.0, max(0.0, float((b - p) @ seg) / len2)) if len2 > 1e-9 else 0.0
    if np.linalg.norm(p + s * seg - b) >= 0.095:
        return target

    a0 = math.atan2(p[1] - b[1], p[0] - b[0])
    a1 = math.atan2(target[1] - b[1], target[0] - b[0])
    diff = (a1 - a0 + math.pi) % (2 * math.pi) - math.pi

    def blocked(d):
        for k in range(1, 9):
            a = a0 + d * k / 8
            if _near_wall(b + radius * np.array([math.cos(a), math.sin(a)]), walls, 0.033):
                return True
        return False

    if blocked(diff):
        other = diff - math.copysign(2 * math.pi, diff)
        if not blocked(other):
            diff = other
    a = a0 + max(-0.6, min(0.6, diff))
    return b + radius * np.array([math.cos(a), math.sin(a)])


def control(obs: dict, t: float) -> list[float]:
    p = np.array(obs["pusher"], float)
    b = np.array(obs["block"], float)
    bv = np.array(obs["block_vel"], float)
    goal = np.array(obs["goal"], float)
    wu, wl = obs["wall_upper"], obs["wall_lower"]
    walls = (wu, wl)
    gap_y = 0.5 * ((wu[1] - wu[3]) + (wl[1] + wl[3]))

    half_gap = 0.5 * ((wu[1] - wu[3]) - (wl[1] + wl[3]))
    target, final = _block_goal(b, goal, gap_y, half_gap)
    d = _unit(target - b)

    # stall recovery: if the block has not moved for a while, try another angle
    if _S["ref"] is None or float(np.linalg.norm(b - _S["ref"])) > 0.025:
        _S["ref"], _S["ref_t"] = b.copy(), t
    elif t - _S["ref_t"] > 4.0:
        _S["ref_t"] = t
        _S["kick_until"] = t + 1.8
        _S["kick_sign"] = -_S["kick_sign"]
        _S["push"] = False
    if t < _S["kick_until"]:
        a = 0.6 * _S["kick_sign"]
        d = np.array([math.cos(a) * d[0] - math.sin(a) * d[1],
                      math.sin(a) * d[0] + math.cos(a) * d[1]])

    rel = b - p
    dist = float(np.linalg.norm(rel))
    align = float(_unit(rel) @ d)
    if _S["push"]:
        if align < 0.5 or dist > 0.13:
            _S["push"] = False
    elif align > 0.92 and dist < 0.125:
        _S["push"] = True

    if _S["push"]:
        # steer: rotate push direction against the block's heading error
        speed = float(np.linalg.norm(bv))
        dp = d
        if speed > 0.025:
            dp = _unit(d + 0.9 * (d - bv / speed))
        q = b - 0.068 * dp
        if final:
            v = min(0.25, 0.055 + 0.9 * float(np.linalg.norm(goal - b)))
        else:
            v = 0.13 if abs(b[0]) < 0.14 else 0.21
        err = q - p
        lateral = err - (err @ dp) * dp
        # slow the forward motion while the pusher is still sliding into place
        fwd = v * max(0.25, 1.0 - float(np.linalg.norm(lateral)) / 0.05)
        cmd = fwd * dp + 3.5 * lateral + 1.0 * float(err @ dp) * dp
    else:
        stage = b - 0.105 * d
        if _near_wall(stage, walls, 0.033):
            stage = b - 0.08 * d
        wp = _navigate(p, stage, b, walls, gap_y)
        cmd = 5.0 * (wp - p)
        n = float(np.linalg.norm(cmd))
        if n > 0.42:
            cmd *= 0.42 / n

    m = float(np.max(np.abs(cmd)))
    if m > 0.5:
        cmd *= 0.5 / m
    return [float(cmd[0]), float(cmd[1])]
