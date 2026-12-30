"""Waypoint pushing: line the block up with the gap, push it through, then to the goal."""
import math

_S = {}


def reset(seed: int) -> None:
    _S.clear()


def _wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def _clip(a, lo, hi):
    return max(lo, min(hi, a))


def control(obs: dict, t: float) -> list[float]:
    px, py = obs["pusher"]
    bx, by = obs["block"]
    gx, gy = obs["goal"]
    up, lo = obs["wall_upper"], obs["wall_lower"]
    top = up[1] - up[3]        # upper edge of the gap
    bot = lo[1] + lo[3]        # lower edge of the gap
    gap_y = 0.5 * (top + bot)
    half_gap = 0.5 * (top - bot)
    y_hi = up[1] + up[3]       # outer wall ends
    y_lo = lo[1] - lo[3]

    if "side" not in _S:
        _S.update(side=1.0 if gx < 0 else -1.0, through=False, pushing=False, sliding=False,
                  ref=(bx, by), ref_t=t, escape_until=-1.0, escapes=0)
    s = _S["side"]             # sign of x on the block's starting side
    rel = s * bx               # > 0 while the block is still on the starting side
    dy = by - gap_y
    # Behind schedule: push and reposition faster, and give up on a stall sooner.
    # Episodes that finish before this time are not affected.
    late = t > 11.0

    # ---- where should the block go next ----
    final = False
    if rel < -0.13 or by > y_hi + 0.03 or by < y_lo - 0.03:
        tx, ty = gx, gy
        final = True
    else:
        # close to the wall a small offset is fine: go on rather than retreat
        if (rel < 0.19 and abs(dy) < 0.018) or (rel <= 0.1 and abs(dy) <= 0.032):
            _S["through"] = True
        if (rel > 0.1 and abs(dy) > 0.035) or rel > 0.22:
            _S["through"] = False

        # Block at the mouth of the gap but off centre (typically hooked on a
        # wall corner). Retreating is impossible here, because the pusher would
        # have to get between the block and the wall. Instead push mostly
        # sideways, sliding the block along the wall face into the opening.
        if 0.03 < rel <= 0.1 and abs(dy) > (0.022 if _S["sliding"] else 0.032):
            _S["sliding"] = True
        else:
            _S["sliding"] = False

        if _S["sliding"]:
            tx, ty = bx - s * 0.25 * abs(dy), gap_y
        elif _S["through"]:
            # follow the gap centre line with a short lookahead
            tx, ty = bx - s * 0.07, gap_y
        else:
            tx, ty = s * 0.16, gap_y
    ex, ey = tx - bx, ty - by
    dist_t = math.hypot(ex, ey) + 1e-9
    ux, uy = ex / dist_t, ey / dist_t      # desired push direction
    d_ang = math.atan2(uy, ux)

    # ---- stuck detection ----
    # A pusher that is still travelling towards the block (for example around a
    # wall end) is not stuck, even though the block has not moved for a while.
    travelling = (math.hypot(px - bx, py - by) > 0.15
                  and math.hypot(*obs["pusher_vel"]) > 0.08)
    if travelling or math.hypot(bx - _S["ref"][0], by - _S["ref"][1]) > 0.025:
        _S["ref"] = (bx, by)
        _S["ref_t"] = t
    elif t - _S["ref_t"] > (1.4 if late else 2.0):
        _S["ref_t"] = t
        _S["escape_until"] = t + 0.45
        _S["escapes"] += 1
        _S["pushing"] = False

    rx, ry = px - bx, py - by              # pusher relative to block
    dist = math.hypot(rx, ry) + 1e-9
    if t < _S["escape_until"]:
        # back off and slightly sideways, then re-approach
        k = 1.0 if _S["escapes"] % 2 else -1.0
        vx = 0.25 * (rx - k * 0.7 * ry) / dist
        vy = 0.25 * (ry + k * 0.7 * rx) / dist
        if abs(px) < 0.09 and abs(py - gap_y) > half_gap - 0.04:
            vx = 0.2 * (1.0 if px > 0 else -1.0)
        return [_clip(vx, -0.5, 0.5), _clip(vy, -0.5, 0.5)]

    # ---- push if the pusher is behind the block ----
    err = _wrap(math.atan2(-ry, -rx) - d_ang)
    limit_e = 0.9 if _S["pushing"] else 0.4
    limit_d = 0.13 if _S["pushing"] else 0.12
    _S["pushing"] = dist < limit_d and abs(err) < limit_e
    if _S["pushing"]:
        if final:
            speed = _clip(0.9 * dist_t + 0.04, 0.06, 0.25)
        elif _S["through"]:
            speed = 0.175
        else:
            speed = _clip(1.0 * dist_t + 0.05, 0.07, 0.22)
        if late and not (final and dist_t < 0.12):
            speed *= 1.3
        fwd = speed * max(0.3, math.cos(err))
        # move sideways to rotate the pusher-block line onto the desired direction
        lat = _clip((0.06 + 1.3 * speed) * err * 1.4, -0.25, 0.25)
        vx = fwd * ux - lat * uy
        vy = fwd * uy + lat * ux
        return [_clip(vx, -0.5, 0.5), _clip(vy, -0.5, 0.5)]

    # ---- otherwise move to the point behind the block ----
    wx, wy = bx - 0.105 * ux, by - 0.105 * uy

    def in_wall(x, y):
        return (abs(x) < 0.064 and y_lo - 0.03 < y < y_hi + 0.03
                and not (bot + 0.033 < y < top - 0.033))

    if in_wall(wx, wy):
        wx = 0.066 if bx > 0 else -0.066

    # does the straight path cross the solid wall?
    blocked = False
    if px * wx < 0:
        yc = py + px / (px - wx) * (wy - py)
        blocked = (not (bot + 0.035 < yc < top - 0.035)
                   and y_lo - 0.04 < yc < y_hi + 0.04)

    if blocked:
        ps = 1.0 if px > 0 else -1.0
        if abs(bx) > 0.12 or abs(by - gap_y) > 0.13:
            # use the gap
            if abs(py - gap_y) > 0.03 and abs(px) > 0.07:
                wx, wy = ps * 0.11, gap_y
            else:
                wx, wy = -ps * 0.12, gap_y
        else:
            # block occupies the gap: go around a wall end
            end = y_hi + 0.09 if py + by > 0 else y_lo - 0.09
            if abs(py - gap_y) < abs(end - gap_y) - 0.03 or (py - gap_y) * (end - gap_y) < 0:
                wx, wy = ps * 0.12, end
            else:
                wx, wy = -ps * 0.12, end

    # steer around the block
    sx, sy = wx - px, wy - py
    f = _clip((-rx * sx - ry * sy) / (sx * sx + sy * sy + 1e-12), 0.0, 1.0)
    detour = math.hypot(rx + f * sx, ry + f * sy) < 0.092
    if detour:
        a = math.atan2(ry, rx)
        diff = _wrap(math.atan2(wy - by, wx - bx) - a)
        sgn = 1.0 if diff >= 0 else -1.0

        def arc_hits(k):
            total = abs(diff) if k == sgn else 2 * math.pi - abs(diff)
            n = int(total / 0.25) + 1
            return any(in_wall(bx + 0.105 * math.cos(a + k * total * i / n),
                               by + 0.105 * math.sin(a + k * total * i / n))
                       for i in range(1, n + 1))

        k, step = sgn, min(abs(diff), 0.6)
        # go the other way round if the short way runs into the wall
        if arc_hits(sgn) and not arc_hits(-sgn):
            k, step = -sgn, 0.6
        wx = bx + 0.112 * math.cos(a + k * step)
        wy = by + 0.112 * math.sin(a + k * step)
        if in_wall(wx, wy):
            wx = 0.066 if px > 0 else -0.066

    vx, vy = 6.0 * (wx - px), 6.0 * (wy - py)
    n = math.hypot(vx, vy)
    if (blocked or detour) and 1e-6 < n < 0.25:
        # intermediate waypoints: keep moving briskly
        vx, vy, n = vx * 0.25 / n, vy * 0.25 / n, 0.25
    cap = 0.5 if late else 0.44
    if n > cap:
        vx, vy = vx * cap / n, vy * cap / n
    return [vx, vy]
