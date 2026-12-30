"""Block-through-gap pushing controller.

The block follows: line-up point before the gap -> straight through -> goal.
The pusher either pushes (when behind the block) or drives to the spot behind
the block along an A* path that avoids the walls and the block.
"""
import heapq
import math

RES = 0.025
N = 30  # grid indices run -N..N

_S = {}


def reset(seed: int) -> None:
    _S.clear()


def _rect_dist(px, py, rect):
    cx, cy, hx, hy = rect
    return math.hypot(max(abs(px - cx) - hx, 0.0), max(abs(py - cy) - hy, 0.0))


def _wall_dist(px, py, walls):
    return min(_rect_dist(px, py, w) for w in walls)


def _block_dist(px, py, b, yaw):
    c, s = math.cos(yaw), math.sin(yaw)
    dx, dy = px - b[0], py - b[1]
    return _rect_dist(c * dx + s * dy, -s * dx + c * dy, (0.0, 0.0, 0.04, 0.04))


def _cost(x, y, walls, b, yaw):
    d = _wall_dist(x, y, walls)
    cost = 1.0
    if d < 0.033:
        cost += 200.0
    elif d < 0.05:
        cost += 1.0
    d = _block_dist(x, y, b, yaw)
    if d < 0.04:
        cost += 30.0
    elif d < 0.055:
        cost += 2.0
    return cost


def _path(p, q, walls, b, yaw):
    """A* from p to q over a grid; blocked cells are expensive, not forbidden."""
    def cell(v):
        return max(-N, min(N, int(round(v / RES))))

    start = (cell(p[0]), cell(p[1]))
    end = (cell(q[0]), cell(q[1]))
    best = {start: 0.0}
    parent = {}
    costs = {}
    heap = [(0.0, 0.0, start)]
    moves = [(i, j, math.hypot(i, j))
             for i in (-1, 0, 1) for j in (-1, 0, 1) if i or j]
    while heap:
        _, g, node = heapq.heappop(heap)
        if node == end:
            break
        if g > best[node]:
            continue
        for i, j, length in moves:
            nxt = (node[0] + i, node[1] + j)
            if abs(nxt[0]) > N or abs(nxt[1]) > N:
                continue
            if nxt not in costs:
                costs[nxt] = _cost(nxt[0] * RES, nxt[1] * RES, walls, b, yaw)
            ng = g + length * costs[nxt]
            if ng < best.get(nxt, 1e18):
                best[nxt] = ng
                parent[nxt] = node
                dx, dy = abs(nxt[0] - end[0]), abs(nxt[1] - end[1])
                h = max(dx, dy) + 0.414 * min(dx, dy)
                heapq.heappush(heap, (ng + h, ng, nxt))
    cells = [end]
    while cells[-1] in parent:
        cells.append(parent[cells[-1]])
    cells.reverse()
    return [(c[0] * RES, c[1] * RES) for c in cells[1:-1]] + [(q[0], q[1])]


def _clear(a, c, walls, b, yaw):
    """True if the pusher can drive straight from a to c without touching."""
    n = max(1, int(math.hypot(c[0] - a[0], c[1] - a[1]) / 0.012))
    for k in range(1, n + 1):
        x = a[0] + (c[0] - a[0]) * k / n
        y = a[1] + (c[1] - a[1]) * k / n
        if _wall_dist(x, y, walls) < 0.034 or _block_dist(x, y, b, yaw) < 0.037:
            return False
    return True


def control(obs: dict, t: float) -> list[float]:
    p, b, goal = obs["pusher"], obs["block"], obs["goal"]
    yaw = obs["block_yaw"]
    up, low = obs["wall_upper"], obs["wall_lower"]
    walls = (up, low)
    gap_y = 0.5 * ((up[1] - up[3]) + (low[1] + low[3]))

    if not _S:
        _S.update(side=1.0 if goal[0] > 0 else -1.0, stage=0, push=False,
                  ref=(b[0], b[1]), ref_t=t, kick_until=-1.0, kick=1.0,
                  turn=0.0)
    s = _S["side"]
    along = s * b[0]  # negative before the wall, positive after
    off = abs(b[1] - gap_y)

    # Stage of the block path: 0 line up, 1 go through the gap, 2 go to goal.
    if along > 0.12:
        _S["stage"] = 2
    elif _S["stage"] == 2 and along < 0.08:
        _S["stage"] = 0
    if _S["stage"] == 0 and off < 0.02 and along > -0.22:
        _S["stage"] = 1
    elif _S["stage"] == 1 and off > 0.04 and along < -0.09:
        _S["stage"] = 0

    if _S["stage"] == 0:
        tx, ty = -s * 0.15, gap_y
        speed = min(0.25, 0.08 + 1.2 * math.hypot(tx - b[0], ty - b[1]))
    elif _S["stage"] == 1:
        tx, ty = s * (along + 0.09), gap_y
        speed = 0.16
    else:
        tx, ty = goal[0], goal[1]
        speed = min(0.25, 0.05 + 0.8 * math.hypot(tx - b[0], ty - b[1]))

    base = math.atan2(ty - b[1], tx - b[0])

    # Unstick: if the block has not moved for a while, push at an angle.
    if math.hypot(b[0] - _S["ref"][0], b[1] - _S["ref"][1]) > 0.025:
        _S["ref"], _S["ref_t"] = (b[0], b[1]), t
    elif t - _S["ref_t"] > 2.5:
        _S["kick"] = -_S["kick"]
        _S["kick_until"] = t + 1.2
        _S["ref_t"] = t + 1.2
    if t < _S["kick_until"]:
        base += 0.7 * _S["kick"]

    # Choose the push direction closest to the desired one for which the
    # pusher actually fits behind the block.
    sign = 1.0 if _S["turn"] >= 0 else -1.0
    options = [0.0]
    for k in range(1, 14):
        options += [sign * k * 0.15, -sign * k * 0.15]
    angle = base
    for o in options:
        a = base + o
        if _wall_dist(b[0] - 0.074 * math.cos(a),
                      b[1] - 0.074 * math.sin(a), walls) > 0.032:
            angle = a
            _S["turn"] = o
            break
    ux, uy = math.cos(angle), math.sin(angle)

    rx, ry = b[0] - p[0], b[1] - p[1]
    dist = math.hypot(rx, ry)
    err = abs(math.atan2(ux * ry - uy * rx, ux * rx + uy * ry))
    if _S["push"]:
        _S["push"] = err < 0.8 and dist < 0.14
    else:
        _S["push"] = err < 0.3 and dist < 0.125

    if _S["push"]:
        # Lateral offset of the pusher from the ideal push line.
        lat = -uy * rx + ux * ry
        forward = speed * max(0.2, 1.0 - err / 0.9)
        side = max(-0.25, min(0.25, 5.0 * lat))
        vx = forward * ux - side * uy
        vy = forward * uy + side * ux
    else:
        reach = 0.1
        while (reach > 0.075 and
               _wall_dist(b[0] - reach * ux, b[1] - reach * uy, walls) < 0.036):
            reach -= 0.005
        q = (b[0] - reach * ux, b[1] - reach * uy)
        if _clear(p, q, walls, b, yaw):
            wx, wy = q
            remaining = math.hypot(q[0] - p[0], q[1] - p[1])
        else:
            path = _path(p, q, walls, b, yaw)
            wx, wy = path[0]
            for point in path[1:12]:
                if not _clear(p, point, walls, b, yaw):
                    break
                wx, wy = point
            remaining = 1.0
        ex, ey = wx - p[0], wy - p[1]
        norm = math.hypot(ex, ey) + 1e-9
        v = min(0.4, 0.04 + 5.0 * remaining)
        vx, vy = v * ex / norm, v * ey / norm

    return [max(-0.5, min(0.5, vx)), max(-0.5, min(0.5, vy))]
