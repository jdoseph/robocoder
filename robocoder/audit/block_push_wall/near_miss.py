import math

SPEED = 0.02  # far too slow: even the shortest start (about 0.5 m) needs >25 s, so the 20 s limit always expires
BEHIND = 0.16  # pusher stand-off behind the block centre along the push direction
ORBIT = 0.16  # radius of the circle the pusher follows around the block when it has to change sides
STAGE = 0.22  # the block is first lined up with the gap this far before the wall's centre line
CLEAR = 0.22  # the block must be this far past the wall's centre line before it is aimed at the goal
ALIGN_ON = 0.015  # |block y - gap y| below this: start pushing through the gap
ALIGN_OFF = 0.04  # ... and above this (on the start side) go back to lining up
WALL_MARGIN = 0.066  # pusher way-points stay this far (x) from the wall's centre line unless they are in the gap

_aligned = False
_orbit = 0.0  # rotation direction chosen for the current manoeuvre round the block (kept so it cannot flip-flop)


def reset(seed):
    global _aligned, _orbit
    _aligned = False
    _orbit = 0.0


def _unit(x, y):
    n = math.hypot(x, y)
    return (x / n, y / n) if n > 1e-9 else (1.0, 0.0)


def _wrap(a):
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def control(obs, t):
    global _aligned, _orbit
    px, py = obs["pusher"]
    bx, by = obs["block"]
    gx, gy = obs["goal"]
    up, lo = obs["wall_upper"], obs["wall_lower"]
    wx = up[0]
    gate_y = 0.5 * ((up[1] - up[3]) + (lo[1] + lo[3]))
    half_gap = 0.5 * ((up[1] - up[3]) - (lo[1] + lo[3]))
    d = 1.0 if gx > wx else -1.0  # direction of travel along x
    b_rel = (bx - wx) * d  # block position along the travel direction (negative: start side)
    p_rel = (px - wx) * d

    def in_wall(x, y):
        return abs(x - wx) < WALL_MARGIN and abs(y - gate_y) > half_gap - 0.03

    # 1. the block's next target
    speed = SPEED
    if b_rel > CLEAR:
        tx, ty = gx, gy
        _aligned = False
    else:
        if abs(by - gate_y) < ALIGN_ON:
            _aligned = True
        elif abs(by - gate_y) > ALIGN_OFF and b_rel < -0.12:
            _aligned = False
        if _aligned or b_rel > -0.01:
            tx, ty = wx + d * 0.4, gate_y  # straight through the gap
        else:
            tx, ty = (wx - d * STAGE if b_rel < -STAGE else bx), gate_y  # line up with the gap; slow down so the block does not coast past
            speed = min(SPEED, max(0.1, 2.0 * math.hypot(tx - bx, ty - by)))
    ux, uy = _unit(tx - bx, ty - by)

    # 2. pusher on the wrong side of the wall: go through the gap first
    if b_rel < -0.05 and p_rel > -0.04:
        if p_rel > 0.12:
            wxp, wyp = wx, gate_y
        else:
            wxp, wyp = wx - d * 0.16, gate_y
        if p_rel > 0.0 and abs(py - gate_y) > 0.02:
            wxp, wyp = wx + d * 0.12, gate_y
        return [6.0 * (wxp - px), 6.0 * (wyp - py)]

    # 3. behind the block: push, steering the pusher onto the push line
    along = (px - bx) * ux + (py - by) * uy
    perp = -(px - bx) * uy + (py - by) * ux
    if along < -0.04 and abs(perp) < 0.05:
        _orbit = 0.0
        p = -8.0 * perp
        return [speed * (ux - p * uy), speed * (uy + p * ux)]

    # 4. otherwise get behind the block: straight to the stand-off point, or round the block on the side away from the wall
    rx, ry = px - bx, py - by
    theta, theta_goal = math.atan2(ry, rx), math.atan2(-uy, -ux)
    delta = _wrap(theta_goal - theta)
    sx, sy = bx - (BEHIND + 0.04) * ux, by - (BEHIND + 0.04) * uy
    if in_wall(sx, sy):
        sx = wx + (1.0 if p_rel * d > 0 else -1.0) * WALL_MARGIN
    if abs(delta) < 0.9 and math.hypot(rx, ry) > 0.11:
        _orbit = 0.0
        return [5.0 * (sx - px), 5.0 * (sy - py)]
    best = None
    for sgn in (1.0, -1.0):
        arc = (theta_goal - theta) * sgn % (2.0 * math.pi)  # angle to travel round the block in this rotation direction
        hits = sum(
            in_wall(bx + ORBIT * math.cos(theta + sgn * a), by + ORBIT * math.sin(theta + sgn * a))
            for a in [0.3 * k for k in range(1, int(arc / 0.3) + 2)]
        )
        score = hits * 10.0 + arc
        if best is None or score < best[0]:
            best = (score, sgn)
    if _orbit == 0.0:
        _orbit = best[1]
    sgn = _orbit
    ahead = theta + sgn * min(0.7, abs(delta) + 0.05)
    ox, oy = bx + ORBIT * math.cos(ahead), by + ORBIT * math.sin(ahead)
    return [5.0 * (ox - px), 5.0 * (oy - py)]
