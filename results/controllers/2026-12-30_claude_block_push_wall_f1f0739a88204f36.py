"""Push the block through the wall gap onto the goal.

Block route: line up in front of the gap, go straight through, then head to the
goal. Pusher: if it is behind the block (relative to the wanted direction) it
pushes; otherwise it takes the shortest collision-free path (visibility graph
around the walls and the block) to a point behind the block.
"""
import heapq
import math

PR = 0.034      # pusher radius plus margin, used against walls
KEEP = 0.082    # distance to keep from the block centre while repositioning
ORBIT = 0.095   # radius of the path nodes around the block
BEHIND = 0.088  # where to start a push, measured from the block centre
EXIT = 0.14     # |x| of the gap entry and exit points

_state = {}


def reset(seed: int) -> None:
    _state.clear()


def _norm(x, y):
    n = math.hypot(x, y)
    return (x / n, y / n) if n > 1e-9 else (0.0, 0.0)


def _rects(walls, r):
    return [(cx - hx - r, cx + hx + r, cy - hy - r, cy + hy + r)
            for cx, cy, hx, hy in walls]


def _seg_rect(a, b, rect):
    """True if segment a-b passes through the open rectangle."""
    t0, t1 = 0.0, 1.0
    for i, lo, hi in ((0, rect[0], rect[1]), (1, rect[2], rect[3])):
        d = b[i] - a[i]
        if abs(d) < 1e-12:
            if not lo < a[i] < hi:
                return False
            continue
        u, v = (lo - a[i]) / d, (hi - a[i]) / d
        if u > v:
            u, v = v, u
        t0, t1 = max(t0, u), min(t1, v)
        if t0 >= t1:
            return False
    return True


def _seg_dist(a, b, c):
    dx, dy = b[0] - a[0], b[1] - a[1]
    k = ((c[0] - a[0]) * dx + (c[1] - a[1]) * dy) / max(dx * dx + dy * dy, 1e-12)
    k = min(max(k, 0.0), 1.0)
    return math.hypot(a[0] + k * dx - c[0], a[1] + k * dy - c[1])


def _free(q, rects):
    return not any(r[0] < q[0] < r[1] and r[2] < q[1] < r[3] for r in rects)


def _route(start, end, block, walls):
    """Next waypoint and length of the shortest pusher path from start to end."""
    rects = _rects(walls, PR)
    cores = _rects(walls, 0.02)   # never crossed, even when grazing a wall
    nodes = [start, end]
    for r in _rects(walls, PR + 0.006):
        nodes += [(x, y) for x in r[:2] for y in r[2:]]
    for k in range(16):
        a = 2 * math.pi * k / 16
        q = (block[0] + ORBIT * math.cos(a), block[1] + ORBIT * math.sin(a))
        if _free(q, rects):
            nodes.append(q)

    def visible(a, b):
        # A pusher already inside a margin is allowed to move out of it.
        for r, core in zip(rects, cores):
            inside = not (_free(a, [r]) and _free(b, [r]))
            if _seg_rect(a, b, core if inside else r):
                return False
        keep = KEEP
        for q in (a, b):
            if q is start or q is end:
                keep = min(keep, math.dist(q, block) - 0.003)
        return _seg_dist(a, b, block) >= keep

    best = {0: 0.0}
    first = {}
    heap = [(0.0, 0)]
    while heap:
        cost, i = heapq.heappop(heap)
        if i == 1:
            return nodes[first[1]], cost
        if cost > best[i]:
            continue
        for j in range(1, len(nodes)):
            c = cost + math.dist(nodes[i], nodes[j])
            if c < best.get(j, 1e9) and visible(nodes[i], nodes[j]):
                best[j] = c
                first[j] = j if i == 0 else first[i]
                heapq.heappush(heap, (c, j))
    return None, 1e9


def _block_target(b, goal, gap_y):
    """Point the block should head toward now."""
    s = -1.0 if goal[0] > 0 else 1.0   # sign of x on the starting side
    u = s * b[0]
    off = abs(b[1] - gap_y)
    if u < -EXIT + 0.025 or abs(b[1]) > 0.54:
        return goal, True
    in_gap = u < 0.095 and off < 0.062
    if in_gap or (u < EXIT + 0.08 and off < (0.035 if _state.get("lined") else 0.018)):
        _state["lined"] = True
        return (s * (u - 0.09), gap_y), False
    _state["lined"] = False
    return (s * EXIT, gap_y), False


def control(obs: dict, t: float) -> list[float]:
    p = (float(obs["pusher"][0]), float(obs["pusher"][1]))
    b = (float(obs["block"][0]), float(obs["block"][1]))
    bv = obs["block_vel"]
    goal = (float(obs["goal"][0]), float(obs["goal"][1]))
    up, lo = obs["wall_upper"], obs["wall_lower"]
    walls = [tuple(up), tuple(lo)]
    gap_y = ((up[1] - up[3]) + (lo[1] + lo[3])) / 2

    target, final = _block_target(b, goal, gap_y)
    bp = (b[0] + 0.08 * bv[0], b[1] + 0.08 * bv[1])
    d = _norm(target[0] - bp[0], target[1] - bp[1])

    rx, ry = p[0] - b[0], p[1] - b[1]
    dist = math.hypot(rx, ry)
    along = rx * d[0] + ry * d[1]
    lx, ly = rx - along * d[0], ry - along * d[1]
    lat = math.hypot(lx, ly)

    # Hysteresis on whether the pusher is well placed behind the block.
    if _state.get("pushing", False):
        pushing = along < -0.04 and lat < 0.045 and dist < 0.125
    else:
        pushing = along < -0.055 and lat < 0.018 and dist < 0.11
    _state["pushing"] = pushing

    if pushing:
        speed = 0.25
        if final:
            speed = min(speed, 0.05 + 1.2 * math.dist(goal, b))
        speed *= max(0.4, 1.0 - lat / 0.06)
        # Offsetting against the error steers the block back onto the line.
        v = [d[0] * speed - 3.0 * lx, d[1] * speed - 3.0 * ly]
    else:
        behind = (b[0] - BEHIND * d[0], b[1] - BEHIND * d[1])
        rects = _rects(walls, PR)
        # If the spot behind the block is inside a wall, use a nearby free one.
        if not _free(behind, rects):
            base = math.atan2(-d[1], -d[0])
            for k in range(1, 30):
                a = base + (k + 1) // 2 * (0.1 if k % 2 else -0.1)
                q = (b[0] + BEHIND * math.cos(a), b[1] + BEHIND * math.sin(a))
                if _free(q, rects):
                    behind = q
                    break
        wp, length = _route(p, behind, b, walls)
        if wp is None:
            wp, length = behind, math.dist(p, behind)
        gain = 7.0 if wp == behind else 12.0
        ex, ey = wp[0] - p[0], wp[1] - p[1]
        n = math.hypot(ex, ey)
        speed = min(gain * n, 0.45, 0.05 + 6.0 * length)
        ux, uy = _norm(ex, ey)
        v = [ux * speed, uy * speed]

    # If nothing moves for a while, back off and approach again.
    # Time spent travelling to a distant block does not count as being stuck.
    if "ref" not in _state or math.dist(b, _state["ref"]) > 0.02 or dist > 0.2:
        _state["ref"] = b
        _state["ref_t"] = t
    if t - _state["ref_t"] > 2.5:
        _state["ref_t"] = t
        _state["until"] = t + 0.4
        _state["count"] = _state.get("count", 0) + 1
    if t < _state.get("until", -1.0):
        side = 1.0 if _state["count"] % 2 else -1.0
        ax, ay = _norm(rx, ry)
        v = [0.15 * ax - side * 0.15 * ay, 0.15 * ay + side * 0.15 * ax]
        _state["pushing"] = False

    m = max(abs(v[0]), abs(v[1]))
    if m > 0.5:
        v = [v[0] * 0.5 / m, v[1] * 0.5 / m]
    return [float(v[0]), float(v[1])]
