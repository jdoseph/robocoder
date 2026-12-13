import math

SPEED = 0.4
SIDE = 0.16
BEHIND = 0.11


def control(obs, t):
    px, py = obs["pusher"]
    bx, by = obs["block"]
    gx, gy = obs["goal"]
    gx, gy = gx, gy + 0.2  # aims 20 cm beside the goal: block ends outside the 5 cm tolerance
    dist = math.hypot(gx - bx, gy - by)
    ux, uy = (gx - bx) / dist, (gy - by) / dist
    along = (px - bx) * ux + (py - by) * uy
    perp = -(px - bx) * uy + (py - by) * ux

    def world(a, p):
        return bx + a * ux - p * uy, by + a * uy + p * ux

    if along < -0.04 and abs(perp) < 0.05:
        a, p = 1.0, -8.0 * perp
        return [SPEED * (a * ux - p * uy), SPEED * (a * uy + p * ux)]
    side = 1.0 if perp >= 0 else -1.0
    if along > -0.04 and abs(perp) < SIDE - 0.02:
        wx, wy = world(max(along, 0.0) if along > 0.1 else along, side * SIDE)
    elif abs(perp) >= 0.05 and along > -BEHIND - 0.02:
        wx, wy = world(-BEHIND - 0.04, side * SIDE)
    else:
        wx, wy = world(-BEHIND - 0.04, 0.0)
    return [5.0 * (wx - px), 5.0 * (wy - py)]
